"""Process-start version and explicitly refreshed operational information."""
import ast
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
import platform
import subprocess
import time

from hub import config


@dataclass(frozen=True)
class Checkout:
    commit: str = ""
    short: str = ""
    branch: str = ""
    changes: str = ""

    @property
    def dirty(self):
        return bool(self.changes)


def _git(*args):
    return subprocess.check_output(
        ["git", "-C", str(config.ROOT), *args], stderr=subprocess.DEVNULL,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}, timeout=5,
    ).rstrip(b"\r\n")


def checkout():
    try:
        # A ZIP installation nested inside somebody else's checkout has no hub build ID.
        top = os.fsdecode(_git("rev-parse", "--show-toplevel"))
        if os.path.normcase(os.path.realpath(top)) != os.path.normcase(str(config.ROOT)):
            return Checkout()
        commit = _git("rev-parse", "--verify", "HEAD").decode("ascii")
        branch = _git("rev-parse", "--abbrev-ref", "HEAD")
        # Include the bytes behind unchanged status entries (e.g. editing an already dirty file).
        status = _git("status", "--porcelain=v1", "-z", "--untracked-files=all")
        fingerprint = hashlib.sha256(status)
        if status:
            fingerprint.update(_git("diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD"))
            for name in _git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0"):
                if not name:
                    continue
                path = config.ROOT / os.fsdecode(name)
                try:
                    if path.is_symlink():
                        fingerprint.update(os.fsencode(os.readlink(path)))
                    else:
                        with path.open("rb") as stream:
                            fingerprint.update(hashlib.file_digest(stream, "sha256").digest())
                except OSError:
                    fingerprint.update(b"unreadable")
        return Checkout(commit, commit[:7], branch.decode("utf-8", "replace"),
                        fingerprint.hexdigest() if status else "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return Checkout()


def _archipelago_version():
    try:
        module = ast.parse((config.AP_SOURCE / "Utils.py").read_text(encoding="utf-8-sig"))
        for assignment in module.body:
            if isinstance(assignment, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__version__" for target in assignment.targets
            ):
                if isinstance(assignment.value, ast.Constant) and isinstance(assignment.value.value, str):
                    return assignment.value.value
    except (OSError, ValueError, SyntaxError):
        pass
    return ""


STARTED = datetime.now(timezone.utc)
STARTED_MONOTONIC = time.monotonic()
BUILD = checkout()
ARCHIPELAGO = _archipelago_version()
PYTHON = platform.python_version()


def elapsed():
    return int(time.monotonic() - STARTED_MONOTONIC)


def banner(host, port):
    build = BUILD.short or "unbekannt (Git-Stand nicht verfügbar)"
    if BUILD.dirty:
        build += " · lokal geändert"
    values = {
        "Hub-Version": build,
        "Git-Branch": BUILD.branch or "unbekannt",
        "Arbeitsverzeichnis": config.ROOT,
        "Datenverzeichnis": config.DATA.resolve(),
        "Python": PYTHON,
        "Archipelago": ARCHIPELAGO or "unbekannt",
        "Serveradresse": f"http://{'localhost' if host in ('0.0.0.0', '127.0.0.1') else '[' + host + ']' if ':' in host else host}:{port}",
    }
    print("ArchipeMANU", *(f"{label:<19}{value}" for label, value in values.items()), sep="\n", flush=True)
