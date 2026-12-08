"""Exercise the actual Windows generation interpreter with a harmless child process."""
from functools import lru_cache
import os
import subprocess
from tempfile import TemporaryFile
import time
from uuid import uuid4

_CHILD = """
import ctypes as c
from ctypes import wintypes as w
import sys
kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.OpenJobObjectW.argtypes = [w.DWORD, w.BOOL, w.LPCWSTR]
kernel.OpenJobObjectW.restype = w.HANDLE
kernel.GetCurrentProcess.restype = w.HANDLE
kernel.IsProcessInJob.argtypes = [w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)]
job = kernel.OpenJobObjectW(0x0004, False, sys.argv[1])
result = w.BOOL()
if not job or not kernel.IsProcessInJob(kernel.GetCurrentProcess(), job, c.byref(result)):
    raise c.WinError(c.get_last_error())
print("member" if result.value else "outside", flush=True)
"""

_PARENT = """
import subprocess
import sys
subprocess.run([sys.executable, "-c", sys.argv[1], sys.argv[2]], check=True, timeout=5)
"""


@lru_cache(maxsize=4)
def diagnose(python, cwd):
    if os.name != "nt":
        return ""
    from hub.integrations.archipelago import worker_environment
    from hub.integrations.generation_windows import WindowsGeneration, _name

    try:
        token = uuid4().hex
        with TemporaryFile() as output:
            process = WindowsGeneration(
                [str(python), "-c", _PARENT, _CHILD, _name(token)], cwd, worker_environment(), output, token
            )
            try:
                deadline = time.monotonic() + 8
                while process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                if process.poll() != 0:
                    return "unknown"
                output.seek(0)
                lines = output.read(4096).splitlines()
                if b"outside" in lines:
                    return "outside"
                return "ok" if b"member" in lines else "unknown"
            finally:
                process.close()
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return "unknown"
