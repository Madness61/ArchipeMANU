"""Detect overlap with changes spanning SQLite and permanent files."""
from contextlib import contextmanager
import threading

_lock = threading.Lock()
_revision = 0
_writers = 0


@contextmanager
def changing():
    global _revision, _writers
    with _lock:
        _writers += 1
        _revision += 1
    try:
        yield
    finally:
        with _lock:
            _writers -= 1


def checkpoint():
    with _lock:
        return None if _writers else _revision


@contextmanager
def reading(revision):
    """Keep the Windows file handle closed at the next mutation boundary."""
    with _lock:
        yield not _writers and _revision == revision
