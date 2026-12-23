"""Collect and verify live hub data in one private, local background job."""
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from threading import Thread
import time
from uuid import uuid4
from zipfile import ZipFile, BadZipFile, ZIP_DEFLATED
from pyrage import encrypt_file, x25519, RecipientError

from hub import ap_bridge, apworld_library, config, runtime
from hub.services import artifact_changes
from hub.services.backup_format import (
    BLOCK, DATABASES, FORMAT, InvalidBackup, member_name, readonly, verify,
)
from hub.services.backup_paths import checked, private_dir

ID = re.compile(r"[a-f0-9]{32}")
ACTIVE = frozenset({"preparing", "copying", "verifying"})
GENERATING = ("queued", "running", "cancelling")
ACTIVE_SQL = "SELECT COUNT(*) FROM seed_builds WHERE status IN (?, ?, ?)"
ARCHIVE = "archipemanu-backup.zip"
DISK_RESERVE = 16 * 1024**2
CONFIG_FILES = ("host.yaml", "options.yaml")
READY = {"phase": "ready"}


class Busy(InvalidBackup):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat()


def _archive_stamp(path):
    info = checked(path).stat()
    return [info.st_size, info.st_mtime_ns]


def _signature(info):
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev


def location():
    data = checked(config.DATA).resolve()
    default = data / "_backups"
    path = checked(os.environ.get("HUB_BACKUP_DIR") or default).resolve()
    project = config.ROOT.resolve()
    protected = (project / "hub", config.AP_SOURCE.resolve(), config.AP_HOME.resolve(),
                 config.APWORLDS.resolve(), config.SESSIONS.resolve(), config.SCHEMAS.resolve(),
                 (data / "roms"), (data / "community"))
    if (path == data or data.is_relative_to(path) or path.anchor == str(path)
            or path.is_relative_to(project) and path != default
            or path.is_relative_to(data) and path != default
            or any(path.is_relative_to(root) or root.is_relative_to(path) for root in protected)):
        raise InvalidBackup("Backup-Verzeichnis überschneidet sich mit Daten, Installation oder Projektdateien.")
    return path


def _vault():
    root = location()
    root.parent.mkdir(parents=True, exist_ok=True)
    try:
        private_dir(root)
    except FileExistsError:
        if not checked(root).is_dir():
            raise InvalidBackup("Der Backup-Speicherort ist kein Verzeichnis.") from None
    return root


@contextmanager
def _lock(root):
    # A kernel lock also guards simultaneous processes and is released on process exit.
    with checked(root / "backup.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                raise Busy("Eine Sicherung oder Prüfung läuft bereits.") from None
        else:
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Busy("Eine Sicherung oder Prüfung läuft bereits.") from None
        yield


def _read(path):
    with checked(path).open("rb") as stream:
        return json.load(stream)


def _write(path, value):
    pending = path.with_suffix(".pending")
    # Job state and receipts contain metadata only. Temporary names are fixed inside the checked vault.
    checked(pending).unlink(missing_ok=True)
    with pending.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    target = checked(path)
    for attempt in range(10):
        try:
            pending.replace(target)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 9:
                raise
            time.sleep(0.02)


def _discard_work(root):
    for path in root.glob(".work-*"):
        if ID.fullmatch(path.name.removeprefix(".work-")):
            shutil.rmtree(checked(path))


def _record(root, backup_id):
    if not ID.fullmatch(backup_id):
        raise FileNotFoundError()
    path = checked(root / backup_id)
    archive = checked(path / ARCHIVE)
    if not archive.is_file():
        raise FileNotFoundError()
    return path, archive


def details(backup_id, root=None):
    path, archive = _record(root or location(), backup_id)
    stamp = _archive_stamp(archive)
    try:
        receipt = _read(path / "receipt.json")
    except (OSError, ValueError):
        receipt = {}
    if not isinstance(receipt, dict):
        receipt = {}
    if receipt.get("stamp") != stamp or receipt.get("integrity") not in ("verified", "failed"):
        receipt["integrity"] = "unverified"
    return {**receipt, "id": backup_id, "size": stamp[0]}


def overview(page=1, per_page=8):
    root = location()
    items = []
    for path in root.iterdir() if root.is_dir() else ():
        if ID.fullmatch(path.name):
            try:
                items.append(details(path.name, root))
            except OSError:
                continue
    items.sort(key=lambda row: row.get("created", ""), reverse=True)
    latest = next((row for row in items if row.get("created")), None)
    return items[(page-1)*per_page:page*per_page], latest, len(items)


def status():
    root = location()
    try:
        job = _read(root / "job.json")
    except (OSError, ValueError):
        return READY
    if not isinstance(job, dict) or job.get("phase") not in ACTIVE | {"success", "failed"}:
        return READY
    if job["phase"] in ACTIVE:
        try:
            with _lock(root):
                job = _read(root / "job.json")
                if job["phase"] not in ACTIVE:
                    return job
                try:
                    record = details(job["id"], root)
                except OSError:
                    pass
                else:
                    if record.get("integrity") == "verified" and record.get("verified", "") >= job["started"]:
                        return {**job, "phase": "success", "finished": record["verified"], "size": record["size"]}
                return {**job, "phase": "failed", "error": "Der Hub wurde während des Vorgangs beendet."}
        except Busy:
            pass
    return job


def start(operation, backup_id=None, *, recipient="", include_roms=False):
    if operation == "transfer":
        try:
            recipient = str(x25519.Recipient.from_str(recipient))
        except (ValueError, RecipientError):
            raise InvalidBackup("Der öffentliche age-Schlüssel ist ungültig.") from None
        if not runtime.ARCHIPELAGO or runtime.ARCHIPELAGO != runtime.archipelago_version():
            raise InvalidBackup("Archipelago-Version unbekannt oder seit dem Start geändert.")
    root = _vault()
    with ExitStack() as reservation:
        reservation.enter_context(_lock(root))
        if operation == "verify":
            _record(root, backup_id)
        _discard_work(root)
        state = dict(phase="preparing", operation=operation, id=backup_id or uuid4().hex, started=_now())
        if operation == "transfer":
            state.update(recipient=recipient, include_roms=include_roms)
        _write(root / "job.json", state)
        held = reservation.pop_all()
        thread = Thread(target=_run, args=(root, state, held), daemon=True, name="hub-backup")
        try:
            thread.start()
        except RuntimeError:
            with held:
                _write(root / "job.json", {**state, "phase": "failed", "error": "Der Hintergrundjob konnte nicht starten."})
            raise


def delete(backup_id):
    root = location()
    with _lock(root):
        path, _archive = _record(root, backup_id)
        retired = root / (".work-" + uuid4().hex)
        path.rename(retired)
        shutil.rmtree(checked(retired))


def _excluded(parts, db_names, unsuccessful):
    first, name = parts[0], parts[-1]
    if (first.casefold() in {"_backups", "schemas.new", "extract_status.json", "test-results", ".pytest_cache"}
            or any(part.casefold() == "__pycache__" for part in parts) or name.endswith((".pyc", ".pyo")) or name == ARCHIVE
            or len(parts) == 1 and name in db_names
            or name.startswith(".upload-") and first == "roms"
            or first == "check_previews" and len(parts) > 1 and parts[1] == "_work"):
        return True
    if first == "sessions" and len(parts) > 1:
        if parts[1].startswith(".delete-"):
            return True
        if len(parts) > 3 and parts[1] == "_seeds":
            return (parts[3] in {"rom-work", "process-work"}
                    or parts[3] == "output" and parts[2] in unsuccessful)
    return False


def _inventory(data, unsuccessful, include_roms=True):
    files, directories = {}, set()
    db_names = {Path(name).name + suffix for name in DATABASES for suffix in ("", "-wal", "-shm", "-journal")}
    source = checked(config.AP_SOURCE).resolve()

    def add(path, name):
        info = checked(path).lstat()
        if not stat.S_ISREG(info.st_mode):
            raise InvalidBackup("Eine zu sichernde Datei ist keine reguläre Datei.")
        files[member_name(name)] = (path, _signature(info))

    def visit(folder, parts=()):
        for path in folder.iterdir():
            current = (*parts, path.name)
            if not include_roms and current[0].casefold() == "roms":
                continue
            if _excluded(current, db_names, unsuccessful) or path == source:
                continue
            checked(path)
            name = member_name("/".join(("data", *current)))
            if path.is_dir():
                directories.add(name)
                visit(path, current)
            else:
                # The local backup also carries arbitrary operator files. On a
                # ROM-free handover only publish recognized Hub artifacts.
                if not include_roms and not _hub_artifact(current, path.suffix.lower()):
                    raise InvalidBackup(f"Unbekannte Datei im Transfer ohne ROMs: {name}")
                add(path, name)

    visit(data)
    paths = ap_bridge.index().get("rom_host_paths", {})
    candidates = [source / name for name in CONFIG_FILES]
    candidates.extend(Path(name) for name in paths.get("settings", []) if Path(name).name in CONFIG_FILES)
    for index, path in enumerate(dict.fromkeys(checked(path).resolve() for path in candidates)):
        if path.is_file() and (not path.is_relative_to(data) or path.is_relative_to(source)):
            add(path, f"ap-config/settings-{index}/{path.name}")
    worlds = checked(source / "custom_worlds")
    if worlds.is_dir() and (not worlds.is_relative_to(data) or worlds.is_relative_to(source)):
        for path in worlds.iterdir():
            if path.suffix.casefold() == ".apworld" or path.name == ".hub-managed.json":
                add(path, f"ap-config/custom_worlds/{path.name}")
    if paths.get("user") and checked(paths["user"]).resolve() != source:
        for path in checked(Path(paths["user"]) / "worlds").glob("*.apworld"):
            add(path, f"ap-config/user_worlds/{path.name}")
    return files, directories


def _hub_artifact(parts, suffix):
    if len(parts) == 1:
        return parts[0] in ("secret.key", *CONFIG_FILES)
    if parts[0] in ("apworlds", "logic_tools"):
        return suffix == ".apworld"
    if parts[0] in ("schemas", "check_previews"):
        return suffix == ".json"
    if parts[0] == "community":
        return parts[-1] == "options.yaml"
    if parts[0] == "sessions":
        return (parts[-1] == "generation-events" or suffix in (".yaml", ".yml", ".json", ".log", ".txt")
                or "output" in parts and (suffix in (".zip", ".archipelago") or suffix.startswith(".ap")))
    return False


def _sqlite(source, target):
    deadline = time.monotonic() + 30

    def progress(_status, _remaining, _total):
        if time.monotonic() > deadline:
            raise Busy("SQLite war zu lange beschäftigt. Bitte versuche es erneut.")

    with closing(readonly(checked(source))) as original, closing(sqlite3.connect(target)) as snapshot:
        original.backup(snapshot, pages=128, progress=progress, sleep=0.05)


def _chunk(path, offset, expected, revision):
    # Windows cannot replace a file held open in this process, even with delete
    # sharing. Keep the handle only for one bounded read. ZIP writes happen
    # outside this section, and a pending mutation invalidates the snapshot.
    with artifact_changes.reading(revision) as stable:
        if not stable or _signature(checked(path).stat()) != expected:
            raise Busy("Dateien wurden während der Sicherung geändert. Bitte versuche es erneut.")
        with path.open("rb") as source:
            source.seek(offset)
            return source.read(BLOCK)


def _copy(path, signature, revision, target):
    size = 0
    digest = hashlib.sha256()
    while block := _chunk(path, size, signature, revision):
        size += len(block)
        digest.update(block)
        target.write(block)
    if size != signature[0]:
        raise Busy("Dateien wurden während der Sicherung geändert. Bitte versuche es erneut.")
    return {"size": size, "sha256": digest.hexdigest()}


def _create(root, work, state, report):
    # Windows may expose the same directory through an 8.3 name and a long name.
    data = checked(config.DATA).resolve()
    change = artifact_changes.checkpoint()
    if change is None:
        raise Busy("Dateiänderungen laufen. Bitte starte die Sicherung danach erneut.")
    with closing(readonly(config.DB_PATH)) as conn:
        active = conn.execute(ACTIVE_SQL, GENERATING).fetchone()[0]
        unsuccessful = {str(bid) for bid, in conn.execute("SELECT id FROM seed_builds WHERE status != 'succeeded'")}
        active += conn.execute("SELECT COUNT(*) FROM sessions WHERE gen_status='running'").fetchone()[0]
    if active:
        raise Busy("Eine Generierung läuft oder wartet.")
    # The existing admin view initializes legacy APWorld metadata before the first backup.
    if not apworld_library._db_path().is_file():
        raise InvalidBackup("Die APWorld-Bibliothek muss einmal in der Administration geöffnet werden.")
    include_roms = state.get("include_roms", True)
    files, directories = _inventory(data, unsuccessful, include_roms)
    snapshots = work / "snapshots"
    snapshots.mkdir()
    for name in DATABASES:
        path = snapshots / Path(name).name
        source = config.DB_PATH if name == DATABASES[0] else apworld_library._db_path()
        _sqlite(source, path)
        if not include_roms and name == DATABASES[0]:
            with closing(sqlite3.connect(path)) as copy, copy:
                copy.execute("DELETE FROM game_roms")
                copy.execute("DELETE FROM rom_files")
        files[name] = (path, _signature(path.stat()))
    estimate = sum(info[0] for _, info in files.values())
    if shutil.disk_usage(root).free < estimate + max(DISK_RESERVE, estimate // 100):
        raise InvalidBackup("Für die Sicherung ist nicht genügend freier Speicherplatz verfügbar.")
    report("copying")
    archive_path = work / ARCHIVE
    with ZipFile(archive_path, "x", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        manifest = dict(format=FORMAT, created=state["started"], hub=runtime.BUILD.short,
                        hub_commit=runtime.BUILD.commit, hub_dirty=runtime.BUILD.dirty,
                        archipelago=runtime.ARCHIPELAGO, directories=sorted(directories), files={})
        for name, (path, signature) in sorted(files.items()):
            with archive.open(name, "w", force_zip64=True) as target:
                manifest["files"][name] = _copy(path, signature, change, target)
        current, current_dirs = _inventory(data, unsuccessful, include_roms)
        original = {name: info for name, info in files.items() if name not in DATABASES}
        if current != original or current_dirs != directories or artifact_changes.checkpoint() != change:
            raise Busy("Dateien wurden während der Sicherung geändert. Bitte versuche es erneut.")
        manifest["areas"] = sorted({"/".join(name.split("/")[:2]) if name.count("/") > 1
                                    else name.split("/")[0] for name in manifest["files"]} | directories.intersection(
                                        {"data/apworlds", "data/sessions", "data/schemas"}))
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
    with archive_path.open("r+b") as stream:
        os.fsync(stream.fileno())
    shutil.rmtree(snapshots)
    return archive_path


def _receipt(manifest, archive):
    return dict(created=manifest["created"], hub=manifest["hub"], hub_commit=manifest["hub_commit"],
                hub_dirty=manifest["hub_dirty"], archipelago=manifest["archipelago"], format=FORMAT,
                areas=manifest["areas"], count=len(manifest["files"]), stamp=_archive_stamp(archive),
                verified=_now(), integrity="verified")


def _process(root, work, state, report):
    creating = state["operation"] in ("create", "transfer")
    if creating:
        archive = _create(root, work, state, report)
        target = work
    else:
        target, archive = _record(root, state["id"])
    report("verifying")
    check = work / "verify"
    check.mkdir()
    stamp = _archive_stamp(archive)
    try:
        manifest = verify(archive, check)
        if _archive_stamp(archive) != stamp:
            raise InvalidBackup("Die Sicherungsdatei wurde während der Prüfung geändert.")
    except Exception:
        if not creating:
            previous = details(state["id"], root)
            _write(target / "receipt.json", {**previous, "stamp": stamp, "integrity": "failed", "verified": _now()})
        raise
    if state["operation"] == "transfer":
        encrypted = work / "host-transfer.age"
        encrypt_file(str(archive), str(encrypted), [x25519.Recipient.from_str(state["recipient"])])
        with encrypted.open("rb") as stream:
            state["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        archive.unlink()
        shutil.rmtree(check)
        size = encrypted.stat().st_size
        work.rename(root / ("transfer-" + state["id"]))
        return size
    _write(target / "receipt.json", _receipt(manifest, archive))
    if creating:
        shutil.rmtree(check)
        work.rename(root / state["id"])
    return stamp[0]


def _run(root, state, held):
    def report(phase, **data):
        _write(root / "job.json", {**state, **data, "phase": phase})

    with held:
        work = root / (".work-" + uuid4().hex)
        try:
            private_dir(work)
            size = _process(root, work, state, report)
            result = dict(phase="success", size=size)
        except Exception as exc:
            if isinstance(exc, InvalidBackup):
                error = str(exc)
            elif isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                error = "Für die Sicherung ist nicht genügend freier Speicherplatz verfügbar."
            elif isinstance(exc, PermissionError):
                error = "Dateizugriff verweigert. Prüfe Rechte und belegte Dateien."
            elif isinstance(exc, (BadZipFile, sqlite3.Error, ValueError, KeyError)):
                error = "Archiv, Manifest oder SQLite-Daten konnten nicht verifiziert werden."
            else:
                error = "Dateien konnten nicht gelesen oder geschrieben werden. Prüfe die Speicherorte."
            result = dict(phase="failed", error=error)
        finally:
            if work.is_dir():
                try:
                    shutil.rmtree(checked(work))
                except OSError:
                    logging.getLogger(__name__).warning("Could not remove private backup staging files")
        try:
            report(finished=_now(), **result)
        except OSError:
            logging.getLogger(__name__).warning("Could not persist final backup job status")
