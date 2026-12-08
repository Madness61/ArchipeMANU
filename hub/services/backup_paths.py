"""Private directories and paths for local backup work."""
import os
from pathlib import Path
import stat


def checked(path):
    path = Path(os.path.abspath(path))
    for part in reversed((*path.parents, path)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise OSError("Backup path uses a link or reparse point")
    return path


def private_dir(path):
    if os.name != "nt":
        path.mkdir(mode=0o700)
        if path.stat().st_mode & 0o077:
            path.rmdir()
            raise PermissionError("Backup file permissions are unavailable")
        return
    import ctypes as c
    from ctypes import wintypes as w

    class SecurityAttributes(c.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", c.c_void_p), ("inherit", w.BOOL)]

    advapi = c.WinDLL("advapi32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [w.LPCWSTR, w.DWORD, c.POINTER(c.c_void_p), c.c_void_p]
    create = kernel.CreateDirectoryW
    create.argtypes = [w.LPCWSTR, c.POINTER(SecurityAttributes)]
    kernel.LocalFree.argtypes = [c.c_void_p]
    kernel.LocalFree.restype = c.c_void_p
    volume = c.create_unicode_buffer(32768)
    kernel.GetVolumePathNameW.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD]
    kernel.GetDriveTypeW.argtypes = [w.LPCWSTR]
    volume_info = kernel.GetVolumeInformationW
    volume_info.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD, c.POINTER(w.DWORD),
                            c.POINTER(w.DWORD), c.POINTER(w.DWORD), w.LPWSTR, w.DWORD]
    capabilities = w.DWORD()
    if not kernel.GetVolumePathNameW(str(path.parent), volume, len(volume)):
        raise c.WinError(c.get_last_error())
    if (kernel.GetDriveTypeW(volume) == 4  # DRIVE_REMOTE
            or not volume_info(volume, None, 0, None, None, c.byref(capabilities), None, 0)
            or not capabilities.value & 0x8):  # FILE_PERSISTENT_ACLS
        raise PermissionError("Backup requires a local volume with file permissions")

    descriptor = c.c_void_p()
    # Protect the directory from parent ACL inheritance. Owner and SYSTEM rights inherit to files.
    if not convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)", 1, c.byref(descriptor), None):
        raise c.WinError(c.get_last_error())
    try:
        attrs = SecurityAttributes(c.sizeof(SecurityAttributes), descriptor, False)
        if not create(str(path), c.byref(attrs)):
            if c.get_last_error() == 183:
                raise FileExistsError(str(path))
            raise c.WinError(c.get_last_error())
    finally:
        kernel.LocalFree(descriptor)
