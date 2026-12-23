"""Prepare a private host directory or import an age-encrypted hub backup."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
from uuid import uuid4

from hub import config
from hub.services.backup_paths import checked, private_dir


def host_root(path):
    root = checked(path).resolve()
    if any((part / ".git").exists() for part in (root, *root.parents)) or root.is_relative_to(config.ROOT):
        raise ValueError("Für die Host-Daten ein Verzeichnis außerhalb des Checkouts wählen.")
    return root


def generate_key(root):
    from pyrage import x25519

    identity = x25519.Identity.generate()
    with checked(root / "transfer-identity.txt").open("x", encoding="ascii") as stream:
        stream.write(str(identity) + "\n")
    return str(identity.to_public())


def import_archive(root, archive, expected_digest):
    from hub.services.backups import _lock

    with _lock(root):
        return _import_archive(root, archive, expected_digest)


def _import_archive(root, archive, expected_digest):
    from pyrage import decrypt_file, x25519
    from hub import runtime
    from hub.restore_backup import restore

    target = checked(root / "restored")
    if target.exists():
        raise FileExistsError("Der wiederhergestellte Datenordner existiert bereits.")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_digest):
        raise ValueError("Die SHA-256-Prüfsumme vom bisherigen Host fehlt.")
    identity = x25519.Identity.from_str(checked(root / "transfer-identity.txt").read_text("ascii").strip())
    source = checked(root / "runtime/Archipelago")
    if not (source / "Generate.py").is_file() or source.resolve() != config.AP_SOURCE.resolve():
        raise ValueError("AP_SOURCE passt nicht zur vorbereiteten Installation.")
    work = root / (".import-" + uuid4().hex)
    private_dir(work)
    installed = []
    try:
        # Authenticate the exact bytes that will be decrypted, even on removable media.
        sealed = work / "incoming.age"
        shutil.copyfile(checked(archive), sealed)
        with sealed.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected_digest.lower():
                raise ValueError("Die Transferdatei stimmt nicht mit der Prüfsumme des Hosts überein.")
        plain = work / "backup.zip"
        decrypt_file(str(sealed), str(plain), [identity])
        staged = work / "restored"
        manifest = restore(plain, staged)
        if not manifest.get("archipelago") or manifest["archipelago"] != runtime.archipelago_version():
            raise ValueError("Archipelago-Version passt nicht. Setup mit passender Version wiederholen.")
        index = staged / "data/schemas/index.json"
        if index.is_file():
            catalog = json.loads(index.read_text("utf-8"))
            if "rom_host_paths" in catalog:
                del catalog["rom_host_paths"]
                index.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        worlds = checked(source / "custom_worlds")
        config_dir = staged / "ap-config"
        for path in (*config_dir.glob("custom_worlds/*"), *config_dir.glob("user_worlds/*")):
            if not path.is_file() or (path.suffix.lower() != ".apworld" and path.name != ".hub-managed.json"):
                raise ValueError("Unerwartete Datei im APWorld-Verzeichnis.")
            worlds.mkdir(exist_ok=True)
            dest = checked(worlds / path.name)
            if dest.exists():
                with dest.open("rb") as current:
                    expected = manifest["files"][path.relative_to(staged).as_posix()]["sha256"]
                    if hashlib.file_digest(current, "sha256").hexdigest() == expected:
                        continue
                raise FileExistsError("Eine andere APWorld-Datei existiert bereits.")
            with path.open("rb") as src, dest.open("xb") as out:
                installed.append(dest)
                shutil.copyfileobj(src, out)
        staged.rename(target)
    except BaseException:
        for path in installed:
            path.unlink()
        raise
    finally:
        shutil.rmtree(checked(work))
    return target / "data"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("prepare", "key", "import"):
        command = commands.add_parser(action)
        command.add_argument("root", type=Path)
        if action == "import":
            command.add_argument("archive", type=Path)
            command.add_argument("digest")
    args = parser.parse_args()
    root = host_root(args.root)
    if args.command == "prepare":
        private_dir(root)
    elif args.command == "key":
        print(generate_key(root))
    else:
        print(import_archive(root, args.archive, args.digest))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Parsing an identity must never echo its contents in a diagnostic.
        print(str(exc) if type(exc) in (ValueError, FileExistsError) else
              "Übergabe fehlgeschlagen. Schlüssel, Archiv und lokale Pfade prüfen.", file=sys.stderr)
        sys.exit(1)
