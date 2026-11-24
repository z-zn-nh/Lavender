"""The Gmail refresh token lives outside SQLite in a per-user private file."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import stat
import tempfile


def valid_secret(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[!-~]{1,4096}", value) is not None


@dataclass(frozen=True)
class Credential:
    id: str
    refresh: str = field(repr=False)


def _windows_private(path: Path, directory: bool) -> None:
    # Use the process token SID, not a login/account name or inherited groups.
    import ctypes as c
    from ctypes import wintypes as w

    adv = c.WinDLL("advapi32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)

    def api(dll, name, result, *args):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, args
        return fn

    ptr = c.c_void_p
    process = api(kernel, "GetCurrentProcess", w.HANDLE)
    open_token = api(adv, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE))
    token_info = api(adv, "GetTokenInformation", w.BOOL, w.HANDLE, c.c_int, ptr,
                     w.DWORD, c.POINTER(w.DWORD))
    sid_string = api(adv, "ConvertSidToStringSidW", w.BOOL, ptr, c.POINTER(w.LPWSTR))
    descriptor = api(adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL,
                     w.LPCWSTR, w.DWORD, c.POINTER(ptr), c.POINTER(w.DWORD))
    set_security = api(adv, "SetFileSecurityW", w.BOOL, w.LPCWSTR, w.DWORD, ptr)
    close_handle = api(kernel, "CloseHandle", w.BOOL, w.HANDLE)
    local_free = api(kernel, "LocalFree", ptr, ptr)
    token, sid, security = w.HANDLE(), w.LPWSTR(), ptr()
    try:
        if not open_token(process(), 0x0008, c.byref(token)):  # TOKEN_QUERY
            raise OSError("cannot identify credential owner")
        size = w.DWORD()
        token_info(token, 1, None, 0, c.byref(size))  # TokenUser
        info = c.create_string_buffer(size.value)
        if not size.value or not token_info(token, 1, info, size, c.byref(size)) or not sid_string(
                c.cast(info, c.POINTER(ptr))[0], c.byref(sid)):
            raise OSError("cannot identify credential owner")
        sddl = f"D:P(A;{'OICI' if directory else ''};FA;;;{sid.value})"
        if not descriptor(sddl, 1, c.byref(security), None) or not set_security(str(path), 0x80000004, security):
            raise OSError("cannot restrict credential ACL")
    finally:
        if security:
            local_free(security)
        if sid:
            local_free(c.cast(sid, ptr))
        if token:
            close_handle(token)


def _check(path: Path, directory: bool) -> None:
    info = path.lstat()
    if ((getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or (not directory and info.st_nlink != 1)
            or (os.name != "nt" and info.st_uid != os.getuid())):
        raise OSError("unsafe credential path")


def _private(path: Path, directory: bool) -> None:
    _check(path, directory)
    if os.name == "nt":
        _windows_private(path, directory)
    else:
        path.chmod(0o700 if directory else 0o600)


class CredentialStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.path = directory / "refresh-token.json"

    def _prepare(self, *, create: bool = False) -> None:
        if create:
            self.directory.parent.mkdir(parents=True, exist_ok=True)
        _check(self.directory.parent, True)
        if create:
            self.directory.mkdir(mode=0o700, exist_ok=True)
        _private(self.directory, True)

    def load(self) -> Credential | None:
        try:
            self._prepare()
            _private(self.path, False)
        except FileNotFoundError:
            return None
        with self.path.open("rb") as stream:
            raw = stream.read(16385)
        try:
            value = json.loads(raw) if len(raw) <= 16384 else None
            if (isinstance(value, dict) and isinstance(value.get("id"), str)
                    and re.fullmatch(r"[0-9a-f]{32}", value["id"]) and valid_secret(value.get("refresh"))):
                return Credential(value["id"], value["refresh"])
        except (ValueError, RecursionError):
            pass
        raise OSError("invalid stored credential")

    def save(self, value: Credential) -> None:
        self._prepare(create=True)
        try:
            _check(self.path, False)
        except FileNotFoundError:
            pass
        fd, name = tempfile.mkstemp(dir=self.directory, prefix=".refresh-")
        staging = Path(name)
        try:
            # Apply the exclusive ACL before writing any credential bytes.
            os.close(fd)
            _private(staging, False)
            with staging.open("wb") as stream:
                stream.write(json.dumps({"id": value.id, "refresh": value.refresh}).encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
            staging.replace(self.path)
        finally:
            staging.unlink(missing_ok=True)

    def remove(self) -> None:
        try:
            self._prepare()
        except FileNotFoundError:
            return
        self.path.unlink(missing_ok=True)
