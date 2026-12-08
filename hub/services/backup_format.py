"""Local backup format, validation, and isolated extraction."""
from contextlib import closing
import hashlib
import json
import re
import sqlite3
import stat
from zipfile import ZipFile

FORMAT = 1
BLOCK = 1024 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}")
RESERVED = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³]", re.I)
DATABASES = ("data/hub.db", "data/apworld_versions.sqlite3")
REQUIRED = {*DATABASES, "data/secret.key"}


class InvalidBackup(ValueError):
    pass


def member_name(name):
    if not isinstance(name, str):
        raise InvalidBackup("Ungültiger Dateiname im Backup.")
    parts = name.split("/")
    if (len(parts) < 2 or parts[0] not in ("data", "ap-config")
            or any(not part or part in (".", "..") or part.endswith((".", " "))
                   or RESERVED.fullmatch(part.split(".", 1)[0].rstrip())
                   or re.search(r'[\\:*?"<>|\x00-\x1f]', part) for part in parts)):
        raise InvalidBackup("Ungültiger Dateiname im Backup.")
    return name


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def transfer(source, target=None):
    digest = hashlib.sha256()
    size = 0
    while block := source.read(BLOCK):
        digest.update(block)
        size += len(block)
        if target is not None:
            target.write(block)
    return {"size": size, "sha256": digest.hexdigest()}


def _references(work, files):
    def require(name, digest="", size=None):
        row = files.get(member_name(name))
        if row is None or digest and row["sha256"] != digest or size is not None and row["size"] != size:
            raise InvalidBackup("Eine Datei fehlt oder stimmt nicht mit ihrer Datenbankreferenz überein.")

    def component(value):
        if not isinstance(value, str) or "/" in value:
            raise InvalidBackup("Ungültige Dateireferenz in der Sicherung.")
        member_name(f"data/{value}")
        return value

    for name in DATABASES:
        with closing(readonly(work / name)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise InvalidBackup("SQLite-Integritätsprüfung fehlgeschlagen.")
            if name == DATABASES[1]:
                worlds = set()
                for sha, module, size, active in conn.execute(
                    "SELECT sha256,module,size,active FROM apworld_versions"
                ):
                    require(f"data/apworlds/_versions/{component(sha)}.apworld", sha, size)
                    worlds.add(sha)
                    if active:
                        require(f"data/apworlds/{component(module)}.apworld", sha, size)
                continue
            for sha, size in conn.execute("SELECT sha256,size FROM rom_files"):
                require(f"data/roms/{component(sha)}", sha, size)
            if conn.execute("""SELECT 1 FROM game_roms AS g LEFT JOIN rom_files AS f USING (sha256)
                               WHERE f.sha256 IS NULL LIMIT 1""").fetchone():
                raise InvalidBackup("Eine ROM-Zuordnung verweist auf eine fehlende Datei.")
            uploads = conn.execute("SELECT sha256,yaml_file,yaml_sha256 FROM community_games").fetchall()
            for sha, folder, digest in uploads:
                if folder:
                    require(f"data/community/{component(folder)}/options.yaml", digest)
            for sid, filename in conn.execute("SELECT id,gen_file FROM sessions WHERE gen_file != ''"):
                require(f"data/sessions/{sid}/output/{component(filename)}")
            for bid, status, filename, snapshot in conn.execute(
                "SELECT id,status,zip_name,snapshot FROM seed_builds"
            ):
                if status in ("queued", "running", "cancelling"):
                    raise InvalidBackup("Eine Generierung läuft oder wartet.")
                if status == "succeeded":
                    root = f"data/sessions/_seeds/{bid}"
                    require(f"{root}/output/{component(filename)}")
                    for player, digest in json.loads(snapshot).get("yamls", {}).items():
                        require(f"{root}/players/{component(player)}", digest)
    if any(sha not in worlds for sha, _, _ in uploads):
        raise InvalidBackup("Eine APWorld-Zuordnung verweist auf eine fehlende Datei.")


def verify(archive_path, work, *, extract=False):
    """Stream/check every member. Populate only a newly owned private staging directory."""
    with ZipFile(archive_path) as archive:
        members = archive.infolist()
        names = {entry.filename.casefold() for entry in members}
        if len(names) != len(members) or "manifest.json" not in archive.namelist():
            raise InvalidBackup("Die Dateiliste der Sicherung ist ungültig.")
        index = archive.getinfo("manifest.json")
        if index.file_size > 32 * BLOCK:
            raise InvalidBackup("Das Backup-Manifest ist zu groß.")
        with archive.open(index) as raw:
            manifest = json.load(raw)
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise InvalidBackup("Diese Backup-Formatversion wird nicht unterstützt.")
        files = manifest.get("files")
        if (not isinstance(files, dict) or not REQUIRED <= files.keys()
                or len(files) != len(members) - 1
                or not isinstance(manifest.get("directories"), list)):
            raise InvalidBackup("Die Dateiliste der Sicherung ist unvollständig.")
        directories = {member_name(name) for name in manifest["directories"]}
        # Ensure each path has a single spelling and no file is also used as a directory.
        parents = {}
        for name in [*directories, *files]:
            parts = member_name(name).split("/")
            last = len(parts) if name in directories else len(parts) - 1
            for depth in range(1, last + 1):
                parent = "/".join(parts[:depth])
                if parent.casefold() in names or parents.setdefault(parent.casefold(), parent) != parent:
                    raise InvalidBackup("Die Verzeichnisliste der Sicherung ist ungültig.")
        if len({name.casefold() for name in directories}) != len(manifest["directories"]):
            raise InvalidBackup("Die Verzeichnisliste der Sicherung ist ungültig.")
        for entry in members:
            if (entry.is_dir() or entry.orig_filename != entry.filename
                    or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)):
                raise InvalidBackup("Das Archiv enthält eine unerwartete Pfadumleitung.")
            if entry is index:
                continue
            name = member_name(entry.filename)
            expected = files.get(name)
            if (not isinstance(expected, dict) or expected.get("size") != entry.file_size
                    or not isinstance(expected.get("sha256"), str) or not DIGEST.fullmatch(expected["sha256"])):
                raise InvalidBackup("Die Dateigröße oder Prüfsumme ist ungültig.")
            with archive.open(entry) as source:
                if extract or name in DATABASES:
                    path = work / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as target:
                        actual = transfer(source, target)
                else:
                    actual = transfer(source)
            if actual != expected:
                raise InvalidBackup("Eine Datei stimmt nicht mit ihrer Prüfsumme überein.")
        if extract:
            for name in sorted(directories):
                (work / name).mkdir(parents=True, exist_ok=True)
        _references(work, files)
    return manifest
