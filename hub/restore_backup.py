"""Verify a local backup or restore a copy into a new private directory."""
import argparse
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile
import sqlite3

from hub.services.backup_format import InvalidBackup, verify
from hub.services.backup_paths import checked, private_dir


def restore(archive, target):
    archive, target = checked(archive), checked(target)
    private_dir(target)
    try:
        return verify(archive, target, extract=True)
    except BaseException:
        shutil.rmtree(checked(target))
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--extract-to", type=Path, help="New directory for an isolated restore")
    args = parser.parse_args()
    try:
        archive = checked(args.archive)
        if args.extract_to:
            manifest = restore(archive, args.extract_to)
            print(f"Kopie erstellt: {args.extract_to}")
        else:
            with TemporaryDirectory() as work:
                manifest = verify(archive, Path(work))
    except FileExistsError:
        parser.exit(1, "Das Ziel existiert bereits. Wähle ein neues Verzeichnis.\n")
    except (OSError, sqlite3.Error, BadZipFile, ValueError, KeyError) as exc:
        detail = str(exc) if isinstance(exc, InvalidBackup) else "Archiv oder Ziel konnte nicht verarbeitet werden."
        parser.exit(1, f"Prüfung fehlgeschlagen: {detail}\n")
    print(f"Integrität geprüft · Format {manifest['format']} · {len(manifest['files'])} Dateien")
    return 0


if __name__ == "__main__":
    sys.exit(main())
