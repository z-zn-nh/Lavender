"""Validate the directory that a local user explicitly registers for threads."""

import os
from pathlib import Path
import stat

from lavender.db.schema import normalize_folder_root
from lavender.router.security import find_protected
from lavender.tasks.snapshots import is_link_or_reparse


_CORE_TREES = (
    ".git", ".lavender", ".lavender-cli-tmp", ".lavender-worktrees", ".failed_runs",
    ".trash", ".versions", ".venv", "attachments", "memory", "tasks",
)
_PROFILE_TREES = (".ssh", ".gnupg", ".aws", ".config", ".local/share", "AppData")
_POSIX_SYSTEM_TREES = (
    "/etc", "/usr", "/var", "/bin", "/sbin", "/lib", "/lib64", "/proc", "/sys",
    "/dev", "/boot", "/run", "/System", "/Library", "/private/etc",
)


def _plain_directory(path: Path) -> None:
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        if not stat.S_ISDIR(info.st_mode) or is_link_or_reparse(info):
            raise ValueError("Folder root must not traverse links or reparse points")


def validate_folder_root(value: str, *, workspace: Path, db_path: Path, memory: Path,
                         router_workspace: Path, policy: dict) -> str:
    """Check the root now; a later thread launch must revalidate and confine access."""
    if "\x00" in value:
        raise ValueError("Folder root must not contain a null byte")
    raw = Path(value)
    if not raw.is_absolute() or ".." in raw.parts:
        raise ValueError("Folder root must be absolute and must not contain '..'")
    if os.name == "nt":
        # Reject UNC/device paths and mapped network drives before probing them.
        if raw.anchor.startswith("\\\\"):
            raise ValueError("Folder root must be on a local drive")
        import ctypes
        from ctypes import wintypes

        drive_type = ctypes.WinDLL("kernel32").GetDriveTypeW
        drive_type.argtypes = [wintypes.LPCWSTR]
        drive_type.restype = wintypes.UINT
        if drive_type(raw.anchor) not in {2, 3, 6}:
            raise ValueError("Folder root must be on a local drive")

    _plain_directory(raw)
    normalized = normalize_folder_root(raw)
    root = Path(normalized)
    if root != raw:
        _plain_directory(root)
    core, database = workspace.resolve(), db_path.resolve()
    home = Path.home().resolve()
    if (root == root.parent or home.is_relative_to(root) or core.is_relative_to(root)
            or database.parent.is_relative_to(root)):
        raise ValueError("Folder root is too broad or contains core data")

    protected = [memory, router_workspace, database.parent / "attachments",
                 *(core / name for name in _CORE_TREES), *(home / name for name in _PROFILE_TREES)]
    if os.name == "nt":
        protected.extend(Path(value) for key in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
                         if (value := os.environ.get(key)))
    else:
        protected.extend(Path(path) for path in _POSIX_SYSTEM_TREES)
    for path in protected:
        if any(root.is_relative_to(form) or form.is_relative_to(root)
               for form in (path.absolute(), path.resolve())):
            raise ValueError("Folder root overlaps a protected directory")
    # Match the core policy against the selected directory and its ancestors.
    for part in (root, *root.parents):
        rel = part.relative_to(core).as_posix() if part.is_relative_to(core) else part.name
        if find_protected(policy, rel, str(part)):
            raise ValueError("Folder root is protected by the security policy")
    return normalized
