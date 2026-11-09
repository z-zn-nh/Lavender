"""Dispose of CLI state by pinned handles, only after its process tree is drained."""

from contextlib import ExitStack
import logging
import os
from pathlib import Path
import shutil
import stat

TEMP_DIR = ".lavender-cli-tmp"


class _WindowsStateRemover:
    def __init__(self):
        from .sandbox import WindowsAPI, c, w
        self.api = WindowsAPI()
        self.c, self.w = c, w
        self.api.kernel.GetFinalPathNameByHandleW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD]
        self.api.kernel.GetFinalPathNameByHandleW.restype = w.DWORD
        self.api.kernel.SetFileInformationByHandle.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
        self.api.kernel.SetFileInformationByHandle.restype = w.BOOL

    def open_child(self, parent, name, *, delete=False):
        """One literal component, relative to a pinned directory, final link opened."""
        from .sandbox import IoStatus, ObjectAttributes, UnicodeString
        c, w = self.c, self.w
        if name in {".", ".."} or any(ch in name for ch in "\\/:"):
            raise OSError("invalid cleanup component")
        text = c.create_unicode_buffer(name)
        length = len(name.encode("utf-16-le"))
        string = UnicodeString(length, length + 2, c.cast(text, w.LPWSTR))
        attributes = ObjectAttributes(c.sizeof(ObjectAttributes), parent, c.pointer(string), 0x40, None, None)
        handle, status = w.HANDLE(), IoStatus()
        result = self.api.native.NtCreateFile(
            c.byref(handle), 0x100081 | (0x10000 if delete else 0), c.byref(attributes),
            c.byref(status), None, 0, 1, 1, 0x200020, None, 0)
        # READ_DATA/LIST_DIRECTORY | READ_ATTRIBUTES | SYNCHRONIZE [| DELETE],
        # SHARE_READ (pin name), FILE_OPEN_REPARSE_POINT | SYNCHRONOUS_IO_NONALERT.
        # No OBJ_DONT_REPARSE: the final link must be opened so we can delete it.
        # There is no intermediate component to traverse in this relative open.
        if result < 0:
            error = self.api.native.RtlNtStatusToDosError(result)
            raise c.WinError(error)
        return handle.value

    def info(self, handle):
        from .sandbox import FileInfo
        info = FileInfo()
        self.api.check(self.api.kernel.GetFileInformationByHandle(handle, self.c.byref(info)), "inspect cleanup handle")
        return info

    def final_path(self, handle):
        name = self.c.create_unicode_buffer(32768)
        size = self.api.kernel.GetFinalPathNameByHandleW(handle, name, len(name), 0)
        if not size or size >= len(name):
            raise OSError("cannot resolve cleanup handle")
        return Path(name.value.removeprefix("\\\\?\\"))

    def delete(self, handle, workspace, state_root):
        # Recheck immediately before disposition, then delete THIS handle. No
        # path-based delete, even if metadata changed to a reparse point meanwhile.
        path = self.final_path(handle)
        if (path == workspace or not path.is_relative_to(workspace)
                or not path.is_relative_to(state_root)):
            raise OSError("cleanup handle escaped workspace")
        disposition = self.w.BOOL(True)
        self.api.check(self.api.kernel.SetFileInformationByHandle(
            handle, 4, self.c.byref(disposition), self.c.sizeof(disposition)), "delete cleanup handle")

    def remove_entry(self, parent, name, workspace, state_root):
        with ExitStack() as stack:
            try:
                handle = self.open_child(parent, name, delete=True)
            except FileNotFoundError:
                return
            stack.callback(self.api.kernel.CloseHandle, handle)
            info = self.info(handle)
            if info.attributes & 0x10 and not info.attributes & 0x400:
                # Enumerate the object, not its path. Metadata can become a
                # junction; relative opens still address this pinned directory.
                for child in list(self.api.entries(handle)):
                    self.remove_entry(handle, child, workspace, state_root)
            self.delete(handle, workspace, state_root)

    def remove(self, workspace):
        if not workspace.is_absolute() or str(workspace).startswith("\\\\"):
            raise OSError("cleanup requires a local absolute workspace")
        with ExitStack() as stack:
            parent = self.api.kernel.CreateFileW(str(workspace.anchor), 0x100081, 1, None, 3, 0x02200000, None)
            if parent == self.w.HANDLE(-1).value:
                raise self.c.WinError(self.c.get_last_error())
            stack.callback(self.api.kernel.CloseHandle, parent)
            for name in workspace.parts[1:]:
                parent = self.open_child(parent, name)
                stack.callback(self.api.kernel.CloseHandle, parent)
                info = self.info(parent)
                if info.attributes & 0x400 or not info.attributes & 0x10:
                    raise OSError("workspace alias")
            pinned = self.final_path(parent)
            self.remove_states(parent, pinned, pinned)

    def remove_states(self, parent, directory, workspace):
        """Find state through pinned directories, never through directory links."""
        for name in list(self.api.entries(parent)):
            path = directory / name
            if name.rstrip(" .").casefold() == TEMP_DIR:
                self.remove_entry(parent, name, workspace, path)
                continue
            with ExitStack() as stack:
                try:
                    handle = self.open_child(parent, name)
                except FileNotFoundError:
                    continue
                stack.callback(self.api.kernel.CloseHandle, handle)
                info = self.info(handle)
                if info.attributes & 0x10 and not info.attributes & 0x400:
                    self.remove_states(handle, path, workspace)


def _remove_posix(workspace):
    # fd-relative rmtree has its own open/fstat/samestat no-follow checks.
    if not shutil.rmtree.avoids_symlink_attacks:
        raise OSError("safe fd-relative cleanup unavailable")
    with ExitStack() as stack:
        parent = os.open(workspace.anchor, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, parent)
        for name in workspace.parts[1:]:
            parent = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        _remove_posix_states(parent)


def _remove_posix_states(parent):
    for name in os.listdir(parent):
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if name.rstrip(" .").casefold() == TEMP_DIR:
            if stat.S_ISDIR(info.st_mode):
                shutil.rmtree(name, dir_fd=parent)
            else:
                os.unlink(name, dir_fd=parent)
        elif stat.S_ISDIR(info.st_mode):
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                _remove_posix_states(child)
            finally:
                os.close(child)


def cleanup_cli_state(workspace: Path) -> bool:
    workspace = workspace.absolute()
    try:
        if os.name == "nt":
            _WindowsStateRemover().remove(workspace)
        else:
            _remove_posix(workspace)
        return True
    except OSError:
        logging.getLogger(__name__).warning("CLI state cleanup incomplete; task-local state may remain")
        return False
