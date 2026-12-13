"""Private ROM storage, versioned assignments and generation preflight."""
import json
import os
from functools import lru_cache
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import yaml
from werkzeug.utils import secure_filename

from hub.services import artifact_changes
from hub import ap_bridge, auth, config, db
from hub.integrations import roms

AVAILABLE = "available"
MISSING = "missing"
INCOMPATIBLE = "incompatible"
REVIEW = "review"
NONE = "none"
LABELS = {
    AVAILABLE: "ROM verfügbar",
    MISSING: "ROM fehlt",
    INCOMPATIBLE: "ROM nicht kompatibel",
    REVIEW: "Host-ROM-Anforderung unbekannt",
    NONE: "Keine ROM erforderlich",
}


class Conflict(ValueError):
    pass


def blocks_generation(row):
    # A stale mapping cannot override the current world's validated requirements.
    return any(field["state"] in (MISSING, INCOMPATIBLE) for field in row["fields"])


def directory():
    return config.DATA / "roms"


def catalog(conn):
    return [dict(row) for row in conn.execute("""
        SELECT a.*, f.size,f.md5,f.header_md5,f.header_sha256
        FROM game_roms a JOIN rom_files f USING(sha256)
        ORDER BY a.slug,a.setting
    """)]


def mappings(conn):
    return {r["slug"]: {"revision": r["revision"], "files": json.loads(r["files"])}
            for r in conn.execute("SELECT * FROM rom_mappings")}


def capability(slug, active_worlds=None):
    schema = ap_bridge.schema(slug)
    if schema is None or ap_bridge.world_error(slug, active_worlds=active_worlds):
        return None
    return schema.get("rom")


def _host_config():
    index = ap_bridge.index()
    paths = index.get("rom_host_paths", {})
    if not paths:
        return {}, config.AP_SOURCE, config.AP_SOURCE
    locations = [Path(p) for p in paths["settings"]]
    for location in locations:
        try:
            values = yaml.safe_load(location.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, yaml.YAMLError):
            return {}, Path(paths["user"]), Path(paths["local"])
        return values if isinstance(values, dict) else {}, Path(paths["user"]), Path(paths["local"])
    return {}, Path(paths["user"]), Path(paths["local"])


@lru_cache(maxsize=64)
def _metadata(path, stat):
    return roms.file_metadata(path)


def _local_status(rule, scope, host):
    values, user_path, local_path = host
    section = values.get(scope, {})
    if not isinstance(section, dict):
        return MISSING, None
    name = section.get(rule["key"], rule.get("default"))
    if not isinstance(name, str) or not name:
        return MISSING, None
    base = local_path if rule.get("location") == "local" else user_path
    path = Path(name)
    if not path.is_absolute():
        direct = local_path / path
        path = direct if rule.get("location") is None and direct.is_file() else base / path
    try:
        stat = path.stat()
        if not path.is_file():
            return MISSING, None
        metadata = _metadata(path, (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino))
    except FileNotFoundError:
        return MISSING, None
    except (OSError, ValueError):
        return INCOMPATIBLE, None
    if roms.matches(rule, metadata, roms.local_extension(path, rule)):
        return AVAILABLE, metadata["sha256"]
    return INCOMPATIBLE, None


def statuses(slugs, conn=None):
    conn = conn if conn is not None else db.get()
    available = catalog(conn)
    assigned = mappings(conn)
    host = _host_config()
    active = {v["module"]: v["sha256"] for v in ap_bridge.list_apworld_versions() if v["active"]}
    result = {}
    for slug in dict.fromkeys(slugs):
        info = ap_bridge.index()["games"].get(slug, {})
        cap = capability(slug, active)
        if cap is None:
            continue
        mapping = assigned.get(slug)
        mode, rules = roms.requirements(cap, mapping)
        rows = [r for r in available if r["slug"] == slug]
        fields = []
        for rule in rules:
            copies = roms.matching_uploads(available, slug, rule)
            compatible = next((r for r in copies if _blob_present(r)), None)
            local, local_sha = _local_status(rule, cap["group"], host) if compatible is None else (None, None)
            previous = next((r for r in rows if r["setting"] == rule["key"]), None)
            state = AVAILABLE if compatible else local
            if state == MISSING and (previous or copies):
                state = INCOMPATIBLE
            fields.append(dict(**rule, state=state, message=LABELS[state], upload=previous, stored=compatible,
                               local=local == AVAILABLE, local_sha=local_sha))
        stale = bool(mapping and mapping["revision"] != cap["revision"])
        states = {field["state"] for field in fields}
        state = (REVIEW if stale or mode == "review" else
                 INCOMPATIBLE if INCOMPATIBLE in states else MISSING if MISSING in states else
                 AVAILABLE if rules else NONE)
        result[slug] = dict(slug=slug, game=info.get("game", slug), version=info.get("version", ""),
                            state=state, message=LABELS[state], fields=fields, capability=cap,
                            mapping=mapping, uploads=rows)
    return result


def _blob_present(row):
    path = directory() / row["sha256"]
    try:
        if path.is_symlink() or not path.is_file():
            return False
        stat = path.stat()
        return (stat.st_size == row["size"] and
                _metadata(path, (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino))["sha256"] == row["sha256"])
    except (OSError, ValueError):
        return False


def _idle(conn, slug, sha256=None):
    for row in conn.execute("SELECT snapshot FROM seed_builds WHERE status IN ('queued','running','cancelling')"):
        snapshot = db.loads(row["snapshot"])
        if any(s["game"] == slug for s in snapshot.get("slots", [])):
            raise Conflict("Für dieses Spiel läuft bereits eine Generierung.")
        if sha256 and sha256 in snapshot.get("rom_uploads", []):
            raise Conflict("Diese ROM wird für eine laufende Generierung benötigt.")


def _discard(conn, sha256):
    if sha256 and not conn.execute("SELECT 1 FROM game_roms WHERE sha256=?", (sha256,)).fetchone():
        conn.execute("DELETE FROM rom_files WHERE sha256=?", (sha256,))
        return sha256
    return None


def _purge(sha256):
    # Commit the reference change before removing a blob. A concurrent upload
    # may have reattached it in the meantime, so serialize and recheck.
    if sha256:
        with db.transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM rom_files WHERE sha256=?", (sha256,)).fetchone():
                (directory() / sha256).unlink(missing_ok=True)


@artifact_changes.changing()
def upload(slug, key, revision, file, user_id):
    current = statuses([slug]).get(slug)
    rule = next((r for r in current["fields"] if r["key"] == key), None) if current else None
    if not rule or current["state"] == REVIEW or revision != current["capability"]["revision"]:
        raise Conflict("Die ROM-Anforderungen haben sich geändert. Lade die Seite neu.")
    extension = Path(file.filename or "").suffix.lower()
    if extension not in rule["extensions"]:
        raise ValueError("Das Dateiformat passt nicht zur ROM-Anforderung.")
    filename = secure_filename(file.filename)[:200] or f"ROM{extension}"
    root = directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=root, prefix=".upload-", delete=False) as staged:
        temp = Path(staged.name)
    obsolete = None
    try:
        with temp.open("wb") as target:
            data = roms.fingerprint(file.stream, target)
        if not roms.matches(rule, data, extension):
            raise ValueError("Die Prüfsumme passt nicht. Prüfe Version, Region und Dateiintegrität.")
        with db.transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not auth.trusted(user):
                raise PermissionError
            latest = statuses([slug], conn).get(slug)
            latest_rule = next((r for r in latest["fields"] if r["key"] == key), None) if latest else None
            if (not latest_rule or latest["state"] == REVIEW or latest["capability"]["revision"] != revision
                    or not roms.matches(latest_rule, data, extension)):
                raise Conflict("Die ROM-Anforderungen haben sich geändert. Lade die Seite neu.")
            previous = conn.execute("SELECT sha256 FROM game_roms WHERE slug=? AND setting=?",
                                    (slug, key)).fetchone()
            if previous and previous["sha256"] == data["sha256"] and _blob_present(data):
                return
            if previous and not user["is_admin"]:
                raise PermissionError
            if previous:
                _idle(conn, slug, previous["sha256"])
            blob = root / data["sha256"]
            if not _blob_present(data):
                os.replace(temp, blob)
            conn.execute("""INSERT OR IGNORE INTO rom_files(sha256,md5,header_md5,header_sha256,size)
                            VALUES (:sha256,:md5,:header_md5,:header_sha256,:size)""", data)
            conn.execute("""INSERT OR REPLACE INTO game_roms(slug,setting,sha256,filename,extension,uploader)
                            VALUES (?,?,?,?,?,?)""", (slug, key, data["sha256"], filename, extension, user["username"]))
            if previous:
                obsolete = _discard(conn, previous["sha256"])
    finally:
        temp.unlink(missing_ok=True)
    _purge(obsolete)


@artifact_changes.changing()
def delete(slug, key):
    with db.transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute("SELECT sha256 FROM game_roms WHERE slug=? AND setting=?", (slug, key)).fetchone()
        if not previous:
            return
        _idle(conn, slug, previous["sha256"])
        conn.execute("DELETE FROM game_roms WHERE slug=? AND setting=?", (slug, key))
        obsolete = _discard(conn, previous["sha256"])
    _purge(obsolete)


def set_mapping(slug, revision, rows, mode):
    """Assign one or more local AP settings for exactly this world revision."""
    if mode not in ("required", "none", "auto"):
        raise ValueError("Wähle die ROM-Anforderung aus.")
    files = []
    if mode == "required":
        for key, extensions, checksums, *label in rows:
            key = key.strip()
            if not key and not extensions.strip() and not checksums.strip():
                continue
            formats = sorted(set(extensions.lower().split()))
            hashes = sorted(set(checksums.lower().split()))
            if (not roms.SETTING.fullmatch(key) or not formats or not hashes
                    or any(not roms.EXTENSION.fullmatch(e) for e in formats)
                    or any(not re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{64}", h) for h in hashes)
                    or len(hashes) > 20 or len(formats) > 10):
                raise ValueError("Gib AP-Einstellung, Dateiendung und eine gültige MD5- oder SHA-256-Prüfsumme an.")
            md5 = [h for h in hashes if len(h) == 32]
            sha256 = [h for h in hashes if len(h) == 64]
            if md5 and sha256:
                raise ValueError("Verwende je AP-Einstellung entweder MD5 oder SHA-256.")
            files.append(dict(key=key, extensions=formats, md5=md5, sha256=sha256,
                              label=label[0].strip()[:100] if label else ""))
        if not files or len(files) > 12 or len({f["key"] for f in files}) != len(files):
            raise ValueError("Gib jede benötigte AP-Einstellung genau einmal an.")
    with db.transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cap = capability(slug)
        if not cap or cap["revision"] != revision or not roms.SETTING.fullmatch(cap["group"]):
            raise Conflict("Die ROM-Anforderungen haben sich geändert. Lade die Seite neu.")
        if cap.get("builtin") and cap["mode"] == "required":
            raise Conflict("Diese APWorld deklariert die ROM-Anforderungen für den Generator.")
        if any(rule["key"] in cap.get("executable_settings", ()) for rule in files):
            raise ValueError("Ausführbare AP-Einstellungen sind für Basis-ROMs gesperrt.")
        _idle(conn, slug)
        if mode == "auto":
            conn.execute("DELETE FROM rom_mappings WHERE slug=?", (slug,))
        else:
            conn.execute("INSERT OR REPLACE INTO rom_mappings VALUES (?,?,?)",
                         (slug, revision, json.dumps(files)))


def worker_plan(pinned=None):
    with db.transaction() as conn:
        conn.execute("BEGIN")
        rows = catalog(conn)
        return dict(blobs=str(directory().resolve()), mappings=mappings(conn),
                    uploads=rows if pinned is None else [row for row in rows if row["sha256"] in pinned],
                    protected=[{key: row[key] for key in ("sha256", "size", "header_sha256")} for row in rows])
