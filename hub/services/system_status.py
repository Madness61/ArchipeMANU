"""Cached administrator diagnostics for the running hub."""
from contextlib import closing
from functools import lru_cache
import os
import platform
import shutil
import sqlite3
import sys
import time

from hub import ap_bridge, config, runtime
from hub.integrations import generation_diagnostic
from hub.services import backups
from hub.services.backup_format import InvalidBackup, readonly


def _free(path):
    try:
        while not path.exists() and path != path.parent:
            path = path.parent
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _database(path):
    try:
        with closing(readonly(path)) as conn:
            conn.execute("SELECT id FROM users LIMIT 1").fetchone()
    except sqlite3.Error:
        return "unreadable"
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.25)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(f"PRAGMA user_version={version}")
            conn.rollback()
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY):
            return "busy"
        return "readonly"
    return "ok"


@lru_cache(maxsize=4)
def _checks(data, database, backup, python, ap_source, interval):
    ready = ap_bridge.ap_ready()
    backup_free = _free(backup) if backup else None
    return dict(data_ok=data.is_dir() and os.access(data, os.R_OK | os.X_OK),
                database=_database(database), worker=ready,
                windows=generation_diagnostic.diagnose(python, config.ROOT) if ready else "",
                data_free=_free(data), backup_free=backup_free,
                backup_ok=bool(backup and backup_free is not None
                               and (not backup.exists() or backup.is_dir())))


def overview():
    try:
        backup = backups.location()
    except (OSError, InvalidBackup):
        backup = None
    data = config.DATA.resolve()
    checks = _checks(data, config.DB_PATH, backup, config.AP_PYTHON, config.AP_SOURCE,
                     int(time.monotonic() // 60))
    return dict(**checks, data=data, backup=backup, project=config.ROOT, ap_home=config.AP_HOME.resolve(),
                ap_source=config.AP_SOURCE.resolve(), python=runtime.PYTHON, archipelago=runtime.ARCHIPELAGO,
                system=platform.platform(), started=runtime.STARTED.isoformat(), uptime=runtime.elapsed(),
                disk_reserve=backups.DISK_RESERVE, python_supported=(3, 11) <= sys.version_info[:2] <= (3, 13))
