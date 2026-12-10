"""Own the process tree for a single seed build and collect safe diagnostics."""
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from uuid import uuid4

STOP_GRACE = 3
STOP_RETRY_NOTICE = 5
POLL_INTERVAL = 0.1
ROM_ERRORS = {
    "rom_error": "Die Basis-ROMs konnten nicht bereitgestellt werden.",
    "rom_missing_error": "Eine kompatible Basis-ROM fehlt.",
    "rom_review_error": "Die ROM-Anforderungen dieser APWorld-Version müssen geprüft werden.",
    "rom_invalid_setting_error": "Die AP-Einstellung für die Basis-ROM ist ungültig.",
    "rom_incompatible_error": "Die vorhandene Basis-ROM hat die Validierung nicht bestanden.",
    "rom_access_error": "Die Basis-ROM konnte nicht gelesen oder kopiert werden.",
    "rom_conflict_error": "Dieselbe AP-Einstellung verlangt unterschiedliche Basis-ROMs.",
}
EVENTS = {
    "prepare": "Archipelago wird vorbereitet.",
    "rom": "Basis-ROMs werden geprüft und bereitgestellt.",
    "settings": "Spieleinstellungen werden geprüft.",
    "generate": "Archipelago erstellt die Multiworld.",
    "output": "Archipelago erstellt die Ausgabedateien.",
    "verify": "Der Seed wird geprüft.",
    **ROM_ERRORS,
    "world_error": "Eine benötigte APWorld fehlt oder ist inkompatibel.",
    "settings_error": "Archipelago hat Spieleinstellungen zurückgewiesen.",
    "fill_error": "Archipelago konnte keine gültige Itemverteilung erstellen.",
    "ap_error": "Archipelago hat einen Fehler gemeldet.",
}


class GenerationError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _publish_owner(root, owner):
    pending = root / "process.tmp"
    pending.write_text(str(owner), encoding="ascii")
    pending.replace(root / "process")


def _group_active(group):
    # killpg(..., 0) reports unreaped zombies as live in some CI containers.
    processes = subprocess.check_output(["ps", "-ax", "-o", "pgid=,stat="], text=True, timeout=5)
    return any(pgid == str(group) and not state.startswith(("Z", "X"))
               for pgid, state in (line.split(None, 1) for line in processes.splitlines() if line.strip()))


class PosixGeneration:
    def __init__(self, cmd, cwd, env, log, root):
        self.result = root / "exit-code"
        self.process = subprocess.Popen(
            [sys.executable, __file__, str(self.result), *cmd], cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            # The supervisor waits for this acknowledgement before launching AP.
            _publish_owner(root, self.process.pid)
            self.process.stdin.write(b"1")
            self.process.stdin.flush()
        except BaseException:
            self.close()
            raise

    def poll(self):
        try:
            return int(self.result.read_text(encoding="ascii"))
        except FileNotFoundError:
            return None if self.process.poll() is None else -1

    def active(self):
        return _group_active(self.process.pid)

    def stop(self):
        try:
            self.process.stdin.write(b"t")
            self.process.stdin.flush()
        except BrokenPipeError:
            pass

    def kill(self):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass

    def close(self):
        self.kill()
        self.process.wait()


def _supervise(result, cmd):
    """Keep the group alive and kill it if the hub's control pipe closes."""
    import threading

    def on_hub_exit():
        while sys.stdin.buffer.read(1) == b"t":
            os.killpg(os.getpgrp(), signal.SIGTERM)
        os.killpg(os.getpgrp(), signal.SIGKILL)

    if sys.stdin.buffer.read(1) != b"1":
        return
    signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        try:
            # Never pass the hub's control pipe to AP or its descendants.
            worker = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)
        except OSError:
            import traceback
            traceback.print_exc()
            worker = None
        threading.Thread(target=on_hub_exit, daemon=True).start()
        code = worker.wait() if worker else 127
        path = Path(result)
        pending = path.with_suffix(".tmp")
        pending.write_text(str(code), encoding="ascii")
        pending.replace(path)
        threading.Event().wait()
    finally:
        os.killpg(os.getpgrp(), signal.SIGKILL)


def process_still_active(root):
    try:
        owner = (root / "process").read_text(encoding="ascii")
    except FileNotFoundError:
        return False
    if os.name == "nt":
        from .generation_windows import still_active
        return still_active(owner)
    return _group_active(int(owner))


def run(cmd, cwd, env, root, timeout, cancelled, stopping_failed):
    if cancelled.is_set():
        raise GenerationError("cancelled")
    root.mkdir(exist_ok=False)
    env = dict(env, PYTHONUNBUFFERED="1", TEMP=str(root), TMP=str(root), TMPDIR=str(root))
    try:
        with (root.parent / "generator.log").open("xb") as log:
            if os.name == "nt":
                from .generation_windows import WindowsGeneration
                token = uuid4().hex
                _publish_owner(root, token)
                process = WindowsGeneration(cmd, cwd, env, log, token)
            else:
                process = PosixGeneration(cmd, cwd, env, log, root)
    except OSError as exc:
        raise GenerationError("start") from exc

    reason = None
    code = None
    try:
        deadline = time.monotonic() + timeout
        while code is None:
            if cancelled.is_set():
                reason = "cancelled"
                break
            if time.monotonic() >= deadline:
                reason = "timeout"
                break
            code = process.poll()
            if code is None:
                cancelled.wait(POLL_INTERVAL)
    finally:
        try:
            if reason:
                try:
                    if os.name == "nt":
                        # Cooperative interrupt also works in a headless Windows service.
                        (root / "stop").touch()
                    else:
                        process.stop()
                except OSError:
                    pass
                grace = time.monotonic() + STOP_GRACE
                while time.monotonic() < grace:
                    try:
                        if not process.active():
                            break
                    except (OSError, subprocess.SubprocessError):
                        break
                    time.sleep(POLL_INTERVAL)
            # Output is only publishable after the entire job has exited.
            next_notice = time.monotonic() + STOP_RETRY_NOTICE
            while True:
                try:
                    if not process.active():
                        break
                    process.kill()
                except (OSError, subprocess.SubprocessError):
                    pass
                if time.monotonic() >= next_notice:
                    stopping_failed()
                    next_notice = time.monotonic() + STOP_RETRY_NOTICE
                time.sleep(POLL_INTERVAL)
        finally:
            process.close()
    if reason:
        raise GenerationError(reason)
    return code


def events(root):
    try:
        with (root / "generation-events").open("rb") as stream:
            # Keep polling work independent of generator.log and of event file size.
            offset = max(0, os.fstat(stream.fileno()).st_size - 4096)
            stream.seek(offset)
            if offset:
                stream.readline(4096)
            raw = stream.read(4096).decode("ascii", errors="replace")
            activity = os.fstat(stream.fileno()).st_mtime
    except OSError:
        return [], None
    lines = raw.rpartition("\n")[0].splitlines()
    valid = []
    for line in lines:
        code, _, module = line.partition(":")
        if line in EVENTS or (code in ROM_ERRORS or code in ("world_error", "probe_world_error")) and re.fullmatch(
                r'[A-Za-z0-9_]{1,80}', module):
            valid.append(line)
    return valid[-30:], activity


if __name__ == "__main__":
    _supervise(sys.argv[1], sys.argv[2:])
