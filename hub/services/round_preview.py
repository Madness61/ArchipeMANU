"""A bounded generation probe for a lobby's effective YAMLs."""
import hashlib
import json
import logging
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time

from hub import ap_bridge, apworld_library, check_preview, config, db, yamlgen
from hub.integrations import generation_process, roms as worker_roms
from hub.services import artifact_changes, rom_library

_TIMEOUT = 120
_MAX_RESULT = 256 * 1024
_VERSION = 1
_logger = logging.getLogger(__name__)


def _file_hash(path):
    stamp = path.stat()
    return check_preview._digest(str(path), stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns)


def _runtime(selected):
    if not ap_bridge.ap_ready():
        raise ValueError("runtime")
    index = ap_bridge.index()
    source = config.AP_SOURCE.resolve()
    paths = index.get("rom_host_paths", {})
    paths = dict(user=paths.get("user", str(source)), local=paths.get("local", str(source)),
                 settings=paths.get("settings", [str(source / "options.yaml"), str(source / "host.yaml")]))
    settings = next((Path(p) for p in paths["settings"] if Path(p).is_file()), None)
    archives = ap_bridge.preview_worlds()
    archive_hashes = {name: _file_hash(path) for name, path in archives.items()}
    for slot in selected:
        sha = slot["apworld_sha256"]
        if sha and archive_hashes.get(slot["game"] + ".apworld") != sha:
            raise ValueError("stale_world")
    core = [source / name for name in
            ("Main.py", "Generate.py", "BaseClasses.py", "Options.py", "Fill.py", "Utils.py", "settings.py")]
    core += [source / "worlds" / "__init__.py", ap_bridge.RUNNER, config.AP_PYTHON, Path(worker_roms.__file__)]
    for slug in {slot["game"] for slot in selected}:
        if slug + ".apworld" not in archives:
            world = source / "worlds" / slug
            core.extend(world.rglob("*.py"))
            core.extend(world.rglob("*.json"))
            core.extend(source.glob(f"worlds/{slug}.apworld"))
    fingerprint = dict(version=index.get("ap_version"), archives=archive_hashes,
                       files={str(p): _file_hash(p) for p in core if p.is_file()},
                       settings=_file_hash(settings) if settings else None, paths=paths)
    return dict(fingerprint=fingerprint, archives=archives, settings=settings)


def _inputs(selected, yamls, roms):
    runtime = _runtime(selected)
    slots = sorted((s["slot"], s["player_id"], s["game"], s["game_name"], s["game_version"],
                    s["apworld_sha256"], s["configuration_hash"]) for s in selected)
    roms = {slug: {field["key"]: field["stored"]["sha256"] if field["stored"] else field["local_sha"]
                  for field in row["fields"]} for slug, row in roms.items()}
    signature = dict(algorithm=_VERSION, race=False, slots=slots, yamls=yamls, roms=roms,
                     runtime=runtime["fingerprint"])
    key = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    return key, runtime


def yaml_hashes(files):
    return {name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in files}


def _path(sid):
    return config.DATA / "check_previews" / f"round-{sid}.json"


def _counts(rows, selected):
    if not isinstance(rows, list) or len(rows) != len(selected):
        return None
    expected = {(s["slot"], s["game_name"]) for s in selected}
    if any(not isinstance(row, dict) or set(row) != {"slot", "game", "checks"}
           or not isinstance(row["slot"], str) or not isinstance(row["game"], str)
           or type(row["checks"]) is not int or not 0 <= row["checks"] <= 1_000_000 for row in rows):
        return None
    if len(expected) != len(rows) or {(r["slot"], r["game"]) for r in rows} != expected:
        return None
    return {r["slot"]: r["checks"] for r in rows}


def _cached(sid):
    path = _path(sid)
    try:
        if path.stat().st_size <= _MAX_RESULT:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def matching(sid, selected, yamls, roms):
    """Freeze a comparable probe only when the current build has the same inputs."""
    saved = _cached(sid)
    if saved.get("version") != _VERSION:
        return None
    try:
        key, _ = _inputs(selected, yamls, roms)
        if saved.get("key") == key and _counts(saved.get("rows"), selected) is not None:
            return dict(version=_VERSION, rows=saved["rows"])
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


class _Probe:
    def __init__(self):
        self.cancelled = threading.Event()
        self.started = threading.Event()

    def stopping_failed(self):
        _logger.warning("Waiting for the round preview worker to exit")


def _cleanup(workdir):
    for path in workdir.glob("round-*"):
        if not path.is_dir() or path.is_symlink() or path.resolve().parent != workdir:
            continue
        try:
            if not generation_process.process_still_active(path / "process-work"):
                shutil.rmtree(path)
        except (OSError, ValueError, subprocess.SubprocessError):
            _logger.warning("Could not clean an interrupted round preview")


def recover():
    if ap_bridge.ap_lock.acquire(blocking=False):
        try:
            _cleanup((config.DATA / "check_previews" / "_work").resolve())
        finally:
            ap_bridge.ap_lock.release()


def _run(sid, key, runtime, selected, files, roms, probe):
    deadline = time.monotonic() + _TIMEOUT
    acquired = False
    try:
        while not probe.cancelled.is_set() and time.monotonic() < deadline:
            if ap_bridge.ap_lock.acquire(timeout=generation_process.POLL_INTERVAL):
                acquired = True
                break
        if not acquired or probe.cancelled.is_set():
            return dict(state="failed", reason="busy")
        probe.started.set()
        slots = [slot["game"] for slot in selected]
        with db.transaction() as conn:
            current_roms = rom_library.statuses(slots, conn)
        current, _ = _inputs(selected, yaml_hashes(files), current_roms)
        if current != key:
            return dict(state="stale")
        workdir = (config.DATA / "check_previews" / "_work").resolve()
        workdir.mkdir(parents=True, exist_ok=True)
        _cleanup(workdir)
        with tempfile.TemporaryDirectory(prefix="round-", dir=workdir) as folder:
            root = probe.root = Path(folder)
            players, output, workspace = (root / name for name in ("players", "output", "workspace"))
            for path in (players, output, workspace):
                path.mkdir()
            (workspace / "worlds").mkdir()
            (workspace / "custom_worlds").mkdir()
            for name, path in runtime["archives"].items():
                target = workspace / "worlds" / name
                shutil.copyfile(path, target)
                if _file_hash(target) != runtime["fingerprint"]["archives"][name]:
                    return dict(state="stale")
            host = runtime["settings"]
            settings_args = []
            if host:
                staged = root / "host.yaml"
                shutil.copyfile(host, staged)
                if _file_hash(staged) != runtime["fingerprint"]["settings"]:
                    return dict(state="stale")
                settings_args = ["--host-settings", str(staged)]
            for name, content in files:
                if Path(name).name != name or not name.endswith(".yaml"):
                    raise ValueError("invalid_preview_filename")
                (players / name).write_bytes(content.encode("utf-8"))
            uploads = {field["stored"]["sha256"] for row in roms.values()
                       for field in row["fields"] if field["stored"]}
            rom_plan = rom_library.worker_plan(uploads)
            rom_plan["host_paths"] = runtime["fingerprint"]["paths"]
            rom_plan["local_roms"] = {slug: {f["key"]: f["local_sha"] for f in row["fields"]}
                                     for slug, row in roms.items()}
            rom_dir = root / "rom-work"
            rom_dir.mkdir()
            plan_path = rom_dir / "rom-plan.json"
            plan_path.write_text(json.dumps(rom_plan), encoding="utf-8")
            ap_bridge._run(["round-preview", "--players", str(players), "--out", str(output),
                            "--rom-plan", str(plan_path), "--generation-root", str(root), *settings_args],
                           _TIMEOUT, control=probe, workspace=workspace)
            result = output / "round_preview.json"
            if result.stat().st_size > _MAX_RESULT:
                raise ValueError("preview_output_size")
            rows = json.loads(result.read_text(encoding="utf-8"))
            if _counts(rows, selected) is None:
                return dict(state="failed", reason="incomplete")
        payload = dict(version=_VERSION, key=key, rows=rows)
        with artifact_changes.changing():
            apworld_library._write_atomic(_path(sid), json.dumps(payload).encode())
        return dict(state="ready", counts=_counts(rows, selected))
    except generation_process.GenerationError as exc:
        reason, _, slug = exc.reason.partition(":")
        game = next((slot["game_name"] for slot in selected if slot["game"] == slug), None)
        if reason == "probe_world_error" and not game:
            reason = "ap_error"
        result = dict(state="failed", reason=reason, game=game)
        if reason in generation_process.ROM_ERRORS:
            result["rom_error"] = generation_process.ROM_ERRORS[reason]
        return result
    except Exception:
        _logger.warning("Round preview for lobby %s could not be completed", sid)
        return dict(state="failed", reason="worker")
    finally:
        if acquired:
            ap_bridge.ap_lock.release()


# The same executor and capacity as the existing single-game probes.
_probes = {}


def yield_to_generation():
    with check_preview._lock:
        for key, probe in _probes.items():
            if key[0] == str(config.DATA):
                probe.cancelled.set()


def status(sid, selected, files, roms, start=False):
    saved = _cached(sid)
    try:
        if not files:
            return dict(state="stale" if saved else "idle")
        source = config.AP_SOURCE / "Generate.py"
        if not source.is_file() or "--skip_output" not in source.read_text(encoding="utf-8"):
            return dict(state="failed", reason="no_output")
        key, runtime = _inputs(selected, yaml_hashes(files), roms)
    except (OSError, ValueError, KeyError, TypeError):
        return dict(state="stale" if saved else "failed", reason="runtime")
    if saved.get("version") == _VERSION and saved.get("key") == key:
        counts = _counts(saved.get("rows"), selected)
        if counts is not None:
            return dict(state="ready", counts=counts)
    identity = (str(config.DATA), "round", sid)
    if start and db.query("SELECT 1 FROM seed_builds WHERE status IN ('queued','running','cancelling') LIMIT 1", one=True):
        return dict(state="failed", reason="busy")
    with check_preview._lock:
        jobs = check_preview._jobs
        future = jobs.get(identity)
        probe = _probes.get(identity)
        if future and not future.done():
            return dict(state="running" if probe.started.is_set() else "waiting")
        if not start:
            if future and probe.key == key:
                return future.result()
            return dict(state="stale" if saved else "idle")
        if sum(not job.done() for job in jobs.values()) >= 4:
            return dict(state="failed", reason="busy")
        for old in list(jobs):
            if jobs[old].done() and old not in _probes:
                del jobs[old]
        finished = [old for old in _probes if old not in jobs or jobs[old].done()]
        for old in finished[:-32]:
            _probes.pop(old, None)
            jobs.pop(old, None)
        probe = _probes[identity] = _Probe()
        probe.key = key
        jobs[identity] = check_preview._pool.submit(_run, sid, key, runtime, selected, files, roms, probe)
        return dict(state="waiting")


def options(entry):
    selected = []
    schema = entry.get("_schema") or {}
    options = {opt["key"]: opt for opt in schema.get("options", [])}
    keys = {"goal": "Spielziel", "death_link": "DeathLink", "progression_balancing": "Progression Balancing"}
    for key, label in keys.items():
        opt = options.get(key)
        if opt and ("default" in opt or key in entry["values"]):
            value = entry["values"].get(key, opt.get("default"))
            if yamlgen.is_weighted(opt, value):
                selected.append((label, "Gewichtete Auswahl"))
            elif isinstance(value, (str, bool, int, float)):
                selected.append((label, yamlgen.display_value(opt, value)))
    inventory = entry["values"].get("start_inventory")
    if isinstance(inventory, dict) and inventory:
        selected.append(("Startinventar", str(len(inventory))))
    return selected


def generated_summary(selected, distribution, saved):
    checks = {}
    rows_for_display = selected
    complete = False
    if distribution and not selected:
        # Some older snapshots only have verified AP counts, without account IDs.
        rows_for_display = [dict(slot=p["name"], game_name=p["game"], game=p["game"])
                            for p in distribution["players"]]
    if distribution:
        rows = [dict(slot=p["name"], game=p["game"], checks=distribution["location_totals"][str(p["id"])])
                for p in distribution["players"]]
        checks = _counts(rows, rows_for_display)
        complete = checks is not None
        if not complete:
            available = {(row["slot"], row["game"]): row["checks"] for row in rows}
            checks = {slot["slot"]: available[(slot["slot"], slot["game_name"])]
                      for slot in selected if (slot["slot"], slot["game_name"]) in available}
    preview = (_counts(saved.get("rows"), selected) if isinstance(saved, dict) and saved.get("version") == _VERSION
               else None)
    return dict(rows=rows_for_display, checks=checks,
                total=sum(checks.values()) if complete else None,
                preview=preview, preview_total=sum(preview.values()) if preview is not None else None,
                players=len({slot["player_id"] for slot in selected}) if selected else None,
                games=len({slot["game"] for slot in rows_for_display}))
