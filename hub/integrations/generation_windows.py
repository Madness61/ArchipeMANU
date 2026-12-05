"""Windows Job Object ownership for an isolated Archipelago process tree."""
import ctypes as c
from ctypes import wintypes as w
import os
import subprocess
import threading
from contextlib import contextmanager

kernel = c.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
SIZE = c.c_size_t
HANDLE = w.HANDLE
_lock = threading.Lock()


class StartupInfo(c.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
        ("window_geometry", w.DWORD * 7), ("flags", w.DWORD), ("show", w.WORD), ("reserved_size", w.WORD),
        ("reserved_data", c.c_void_p), ("stdin", HANDLE), ("stdout", HANDLE), ("stderr", HANDLE),
        ("attributes", c.c_void_p),
    ]


class ProcessInfo(c.Structure):
    _fields_ = [("process", HANDLE), ("thread", HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class BasicLimits(c.Structure):
    _fields_ = [
        ("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
        ("min_working_set", SIZE), ("max_working_set", SIZE), ("active_processes", w.DWORD),
        ("affinity", SIZE), ("priority", w.DWORD), ("scheduling", w.DWORD),
    ]


class ExtendedLimits(c.Structure):
    _fields_ = [("basic", BasicLimits), ("io", c.c_uint64 * 6), ("memory", SIZE * 4)]


class Accounting(c.Structure):
    _fields_ = [("times", c.c_int64 * 4), ("faults", w.DWORD), ("total", w.DWORD),
                ("active", w.DWORD), ("terminated", w.DWORD)]


def _api(name, result, *args):
    if kernel is None:
        return None
    function = getattr(kernel, name)
    function.restype = result
    function.argtypes = args
    return function


_create_job = _api("CreateJobObjectW", HANDLE, c.c_void_p, w.LPCWSTR)
_open_job = _api("OpenJobObjectW", HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
_close = _api("CloseHandle", w.BOOL, HANDLE)
_set_info = _api("SetInformationJobObject", w.BOOL, HANDLE, c.c_int, c.c_void_p, w.DWORD)
_query = _api("QueryInformationJobObject", w.BOOL, HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p)
_init_attrs = _api("InitializeProcThreadAttributeList", w.BOOL, c.c_void_p, w.DWORD, w.DWORD, c.POINTER(SIZE))
_set_attr = _api("UpdateProcThreadAttribute", w.BOOL, c.c_void_p, w.DWORD, SIZE, c.c_void_p, SIZE,
                 c.c_void_p, c.c_void_p)
_delete_attrs = _api("DeleteProcThreadAttributeList", None, c.c_void_p)
_create_process = _api("CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p,
                       w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR, c.POINTER(StartupInfo), c.POINTER(ProcessInfo))
_terminate_job = _api("TerminateJobObject", w.BOOL, HANDLE, w.UINT)
_exit_code = _api("GetExitCodeProcess", w.BOOL, HANDLE, c.POINTER(w.DWORD))
_wait = _api("WaitForSingleObject", w.DWORD, HANDLE, w.DWORD)


def _check(result):
    if not result:
        raise c.WinError(c.get_last_error())
    return result


@contextmanager
def _attributes(job, handles):
    size = SIZE()
    _init_attrs(None, 2, 0, c.byref(size))
    attributes = c.create_string_buffer(size.value)
    _check(_init_attrs(attributes, 2, 0, c.byref(size)))
    try:
        job_list = (HANDLE * 1)(job)
        handle_list = (HANDLE * len(handles))(*handles)
        # Assign during CreateProcess, before the Python launcher can spawn descendants.
        for attribute, value in ((0x0002000D, job_list), (0x00020002, handle_list)):
            _check(_set_attr(attributes, 0, attribute, value, c.sizeof(value), None, None))
        yield c.cast(attributes, c.c_void_p)
    finally:
        _delete_attrs(attributes)


def _active(job):
    counts = Accounting()
    _check(_query(job, 1, c.byref(counts), c.sizeof(counts), None))
    return counts.active


def _name(token):
    return "Local\\ArchipeMANU-Generation-" + token


def still_active(token):
    job = _open_job(0x0004, False, _name(token))  # JOB_OBJECT_QUERY
    if not job:
        if c.get_last_error() == 2:  # ERROR_FILE_NOT_FOUND
            return False
        raise c.WinError(c.get_last_error())
    try:
        return bool(_active(job))
    finally:
        _close(job)


class WindowsGeneration:
    def __init__(self, cmd, cwd, env, log, token):
        import msvcrt

        c.set_last_error(0)
        job = _check(_create_job(None, _name(token)))
        try:
            if c.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                raise RuntimeError("Generation job already exists")
            limits = ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            _check(_set_info(job, 9, c.byref(limits), c.sizeof(limits)))
            info = ProcessInfo()
            with open(os.devnull, "rb") as stdin, _lock:
                input_handle = msvcrt.get_osfhandle(stdin.fileno())
                output_handle = msvcrt.get_osfhandle(log.fileno())
                handles = (input_handle, output_handle)
                try:
                    for handle in handles:
                        os.set_handle_inheritable(handle, True)
                    with _attributes(job, handles) as attrs:
                        startup = StartupInfo(cb=c.sizeof(StartupInfo), flags=0x100, stdin=input_handle,
                                              stdout=output_handle, stderr=output_handle, attributes=attrs)
                        command = c.create_unicode_buffer(subprocess.list2cmdline(cmd))
                        environment = c.create_unicode_buffer("\0".join(
                            f"{key}={value}" for key, value in sorted(env.items(), key=lambda item: item[0].upper())
                        ) + "\0")
                        flags = 0x00080000 | 0x00000400 | 0x08000000  # extended startup, Unicode, no console
                        _check(_create_process(cmd[0], command, None, None, True, flags,
                                               environment, str(cwd), c.byref(startup), c.byref(info)))
                finally:
                    for handle in handles:
                        os.set_handle_inheritable(handle, False)
            _close(info.thread)
        except BaseException:
            _close(job)
            raise
        self.job = job
        self.process = info.process

    def poll(self):
        result = _wait(self.process, 0)
        if result == 258:  # WAIT_TIMEOUT
            return None
        if result:
            raise c.WinError(c.get_last_error())
        code = w.DWORD()
        _check(_exit_code(self.process, c.byref(code)))
        return code.value

    def active(self):
        return bool(_active(self.job))

    def kill(self):
        _check(_terminate_job(self.job, 1))

    def close(self):
        _close(self.process)
        _close(self.job)
