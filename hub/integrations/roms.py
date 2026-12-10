"""ROM capabilities and validation shared by the Hub and its AP subprocess."""
import hashlib
import re
import shutil
import sys
import zipfile
from pathlib import Path
from tempfile import SpooledTemporaryFile

MAX_SIZE = 128 * 1024 * 1024
BLOCK = 1024 * 1024
SETTING = re.compile(r"[a-z][a-z0-9_]{0,63}")
EXTENSION = re.compile(r"\.[a-z0-9]{1,10}")

# Display descriptions are only valid for these known source checksums.
ROM_LABELS = {
    "03a63945398191337e896e5771f77173": "Japan · 1.0",
    "5bd1fe107bf8106b2ab6650abecd54d6": "USA · 1.0",
    "6697768a7a7df2dd27a692a2638ea90b": "USA · 1.0",
    "05f0f3ebacbc8df9243b6148ffe4792f": "USA · 1.0",
    "cdd3c8c37322978ca8669b34bc89c804": "USA",
    "6efc477d6203ed2b3b9133c1cd9e9c5d": "USA",
    "6fe31df0144759b34ad666badaacc442": "USA · Blue",
    "cb472164c5a71ccd3739963390ec6a50": "USA · 1.0",
    "337bd6f1a1163df31bf2633665589ab0": "USA · 1.0 PRG0",
    "6e9c94511d04fac6e0a1e582c170be3a": "USA",
}


def describe(world):
    """Inspect an already loaded world inside the trusted AP worker.

    The delta patch writer reads its source ROM during generation. A path
    setting by itself may only be used by a client or a procedure patch.
    """
    import settings
    from worlds import __file__ as worlds_source
    from worlds.Files import APDeltaPatch, AutoPatchRegister

    group = world.settings_key
    source = Path(sys.modules[world.__module__].__file__)
    slug = world.__module__.split(".")[1]
    archive = next((p for p in source.parents if p.suffix == ".apworld" and p.is_file()), None)
    # The round preview changes cwd to a private workspace. The imported AP
    # package still identifies the built-in worlds for both worker commands.
    builtin = archive is None and source.is_relative_to(Path(worlds_source).parent)
    revision = hashlib.sha256()
    if archive:
        with archive.open("rb") as stream:
            revision = hashlib.file_digest(stream, "sha256")
    else:
        for path in sorted(source.parent.rglob("*.py")):
            revision.update(path.relative_to(source.parent).as_posix().encode())
            with path.open("rb") as stream:
                revision.update(hashlib.file_digest(stream, "sha256").digest())

    candidates = []
    executable_settings = []
    setting_group = getattr(settings.get_settings(), group, None)
    if isinstance(setting_group, settings.Group):
        for key in setting_group.get_type_hints():
            path = getattr(type(setting_group), key, None)
            if not isinstance(path, settings.FilePath):
                continue
            if path.is_exe:
                executable_settings.append(key)
                continue
            snes = isinstance(path, settings.SNESRomPath)
            if not snes and "rom" not in key.split("_"):
                continue
            # Use declarations on the class. A host's local filename is not a format.
            default = str(path)
            extension = Path(default).suffix.lower()
            extensions = [extension] if EXTENSION.fullmatch(extension) else []
            if snes and extension in (".sfc", ".smc"):
                extensions = [".sfc", ".smc"]
            if builtin and slug == "oot":
                extensions = [".z64", ".n64"]
            hashes = [md5.hex() if isinstance(md5, bytes) else md5.lower() for md5 in path.md5s]
            labels = {ROM_LABELS.get(md5, "") for md5 in hashes}
            candidates.append(dict(key=key, default=default, extensions=extensions, md5=hashes,
                                   sha256=[], snes=snes, label=labels.pop() if len(labels) == 1 else "",
                                   location="local" if isinstance(path, settings.LocalFilePath) else "user"))

    patch = AutoPatchRegister.patch_types.get(world.game)
    delta = patch is not None and issubclass(patch, APDeltaPatch)
    required = delta or builtin and slug == "oot"  # OoT uses a separate patch writer.
    if required and candidates and all(c["md5"] and c["extensions"] for c in candidates):
        mode = "required"
    elif required or (not builtin and candidates):
        mode = "review"
    else:
        mode = "none"
    return dict(group=group, revision=revision.hexdigest(), candidates=candidates, mode=mode, builtin=builtin,
                executable_settings=executable_settings,
                isolate_oot=builtin and slug == "oot")


def requirements(capability, mapping=None):
    if mapping and mapping["revision"] == capability["revision"]:
        # Retain native validation and path resolution for typed settings.
        candidates = {c["key"]: c for c in capability["candidates"]}
        return "required" if mapping["files"] else "none", [
            {**candidates.get(rule["key"], {}), **rule} for rule in mapping["files"]
        ]
    if capability["mode"] == "required":
        return "required", capability["candidates"]
    return capability["mode"], []


def fingerprint(stream, destination=None):
    """Stream a bounded file and also hash the payload of headered SNES dumps."""
    sha = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)
    payload_sha = hashlib.sha256()
    payload_md5 = hashlib.md5(usedforsecurity=False)
    size = 0
    while block := stream.read(BLOCK):
        if size + len(block) > MAX_SIZE:
            raise ValueError("Die ROM überschreitet das Größenlimit von 128 MiB.")
        sha.update(block)
        md5.update(block)
        payload = block[max(0, 512 - size):]
        payload_sha.update(payload)
        payload_md5.update(payload)
        if destination is not None:
            destination.write(block)
        size += len(block)
    if not size:
        raise ValueError("Die ROM-Datei ist leer.")
    header = size % 1024 == 512
    return dict(size=size, sha256=sha.hexdigest(), md5=md5.hexdigest(),
                header_sha256=payload_sha.hexdigest() if header else "",
                header_md5=payload_md5.hexdigest() if header else "")


def matches(rule, metadata, extension):
    if extension not in rule["extensions"]:
        return False
    prefix = ""
    if rule.get("snes"):
        if metadata["size"] % 1024 not in (0, 512):
            return False
        if metadata["size"] % 1024 == 512:
            prefix = "header_"
    return bool(rule["md5"] or rule["sha256"]) and all(
        not rule[algorithm] or metadata[prefix + algorithm] in rule[algorithm]
        for algorithm in ("md5", "sha256")
    )


def matching_uploads(rows, slug, rule):
    """Prefer a direct assignment. A matching upload can serve another game."""
    return sorted((r for r in rows if matches(rule, r, r["extension"])),
                  key=lambda r: (r["slug"] != slug or r["setting"] != rule["key"], r["sha256"]))


def local_extension(path, rule):
    extension = path.suffix.lower()
    return extension if extension in rule["extensions"] else rule["extensions"][0]


def file_metadata(path):
    with path.open("rb") as stream:
        return fingerprint(stream)


class WorldUnavailable(KeyError):
    pass


class RomPreparationError(ValueError):
    def __init__(self, reason, module, message):
        super().__init__(message)
        self.reason = reason
        self.module = module


def prepare(players, plan, working):
    """Resolve the actual AP runtime again and only expose per-job ROM copies."""
    import settings
    import yaml
    from worlds import AutoWorldRegister

    games = {yaml.safe_load(path.read_text(encoding="utf-8"))["game"]
             for path in Path(players).glob("*.yaml")}
    configured = settings.get_settings()
    used = []
    installed = {}
    for game in sorted(games):
        world = AutoWorldRegister.world_types.get(game)
        if world is None:
            raise WorldUnavailable(game)
        slug = world.__module__.split(".")[1]
        try:
            capability = describe(world)
        except (OSError, ValueError) as exc:
            raise RomPreparationError("rom_error", slug, f"{game}: ROM-Anforderungen konnten nicht gelesen werden.") from exc
        mapping = plan["mappings"].get(slug)
        mode, rules = requirements(capability, mapping)
        if mode == "review" or mapping and mapping["revision"] != capability["revision"]:
            raise RomPreparationError("rom_review_error", slug,
                                      f"{game}: ROM-Anforderungen für diese APWorld-Version prüfen.")
        if not rules:
            continue
        section = capability["group"]
        group = getattr(configured, section, None)
        if group is None:
            group = {}
            configured[section] = group
        for rule in rules:
            key = rule["key"]
            raw = group.get(key) if isinstance(group, dict) else getattr_raw(group, key)
            if key in capability["executable_settings"]:
                raise RomPreparationError("rom_invalid_setting_error", slug,
                                          f"{game}: Ausführbare AP-Einstellungen sind für Basis-ROMs gesperrt ({key}).")
            if raw is not None and not isinstance(raw, str):
                raise RomPreparationError("rom_invalid_setting_error", slug,
                                          f"{game}: Die AP-Einstellung {key} ist kein Dateipfad.")
            assigned = matching_uploads(plan["uploads"], slug, rule)
            sources = [(Path(plan["blobs"]) / row["sha256"], row["extension"], row["sha256"])
                       for row in assigned]
            if isinstance(raw, str) and raw:
                host_paths = plan.get("host_paths")
                if host_paths:
                    local = Path(raw)
                    if not local.is_absolute():
                        direct = Path(host_paths["local"]) / raw
                        base = host_paths.get(rule.get("location") or "user")
                        local = direct if rule.get("location") is None and direct.is_file() else Path(base) / raw
                else:
                    local = Path(raw.resolve() if isinstance(raw, settings.Path) else raw)
                    if not local.is_absolute() and not local.is_file():
                        from Utils import user_path
                        local = Path(user_path(raw))
                expected = plan.get("local_roms", {}).get(slug, {}).get(key)
                if expected or not host_paths:
                    sources.append((local, local_extension(local, rule), expected))
            copy = None
            inaccessible = incompatible = False
            for source, extension, expected in sources:
                if extension not in rule["extensions"]:
                    continue
                target = working / f"{len(used)}{extension}"
                try:
                    with source.open("rb") as stream, target.open("xb") as destination:
                        metadata = fingerprint(stream, destination)
                    if not matches(rule, metadata, extension) or expected and metadata["sha256"] != expected:
                        incompatible = True
                        continue
                    if isinstance(raw, settings.FilePath):
                        type(raw).validate(str(target))
                    copy = target
                    used.append(metadata)
                    break
                except FileNotFoundError:
                    pass
                except OSError:
                    inaccessible = True
                except ValueError:
                    incompatible = True
                finally:
                    if copy is None:
                        target.unlink(missing_ok=True)
            if copy is None:
                if inaccessible:
                    raise RomPreparationError("rom_access_error", slug,
                                              f"{game}: Die Basis-ROM konnte nicht gelesen oder kopiert werden ({key}).")
                if incompatible:
                    raise RomPreparationError("rom_incompatible_error", slug,
                                              f"{game}: Die Basis-ROM hat die Validierung nicht bestanden ({key}).")
                raise RomPreparationError("rom_missing_error", slug,
                                          f"{game}: Keine kompatible Basis-ROM verfügbar ({key}).")
            setting = (section, key)
            if setting in installed and installed[setting] != metadata["sha256"]:
                raise RomPreparationError("rom_conflict_error", slug,
                                          f"{game}: Widersprüchliche Basis-ROMs für dieselbe AP-Einstellung ({key}).")
            installed[setting] = metadata["sha256"]
            group[key] = type(raw)(str(copy)) if isinstance(raw, settings.FilePath) else str(copy)
        if capability["isolate_oot"]:
            # OoT writes and prefers a decompressed cache via this imported alias.
            from worlds.oot import Rom
            original = Rom.user_path

            def private_user_path(*parts):
                if parts == ("ZOOTDEC.z64",):
                    return str(working / "ZOOTDEC.z64")
                return original(*parts)

            Rom.user_path = private_user_path
    return used


def getattr_raw(group, key):
    try:
        return object.__getattribute__(group, key)
    except AttributeError:
        return None


def assert_archive_safe(archive, roms):
    """Reject an original ROM even if a world put it inside a ZIP-based patch."""
    if not roms:
        return
    digests = {r[k] for r in roms for k in ("sha256", "header_sha256") if r[k]}
    sizes = {size for r in roms for size in (r["size"], r["size"] + 512, r["size"] - 512)}

    def inspect(container, depth=0):
        for entry in container.infolist():
            if entry.is_dir():
                continue
            with container.open(entry) as stream:
                if entry.file_size in sizes and 0 < entry.file_size <= MAX_SIZE:
                    metadata = fingerprint(stream)
                    if digests.intersection((metadata["sha256"], metadata["header_sha256"])):
                        raise ValueError("Ein Seed-Archiv enthält eine Basis-ROM.")
                    stream.seek(0)
                if stream.read(4) == b"PK\x03\x04":
                    if depth == 4 or entry.file_size > 512 * 1024 * 1024:
                        raise ValueError("Ein verschachteltes Seed-Archiv konnte nicht geprüft werden.")
                    stream.seek(0)
                    with SpooledTemporaryFile(max_size=BLOCK) as buffer:
                        shutil.copyfileobj(stream, buffer, BLOCK)
                        if zipfile.is_zipfile(buffer):
                            with zipfile.ZipFile(buffer) as nested:
                                inspect(nested, depth + 1)

    with zipfile.ZipFile(archive) as container:
        inspect(container)
