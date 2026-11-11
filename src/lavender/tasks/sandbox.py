"""Low-integrity Windows external CLIs, owned by the existing Job bootstrap.

Only the task tree is labeled Low; DACLs, ancestors and system settings are
untouched. Low IL prevents writing up, not writing to other Low objects.
See docs/TASK-08.md for the supported boundary.
"""

from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import uuid

READY = "LAVENDER_SANDBOX_READY"
TEMP_DIR = ".lavender-cli-tmp"
TOKEN_FLAGS = 0x1  # DISABLE_MAX_PRIVILEGE; no disabled or restricting SIDs.
# CREATE_NO_WINDOW | CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT |
# EXTENDED_STARTUPINFO_PRESENT (for the standard-stream handle whitelist).
CHILD_FLAGS = 0x08080404


def validate_workspace(workspace: Path, tasks_root: Path | None) -> Path:
    """Validate scope before opening tokens or changing any integrity labels."""
    if tasks_root is None or not Path(tasks_root).is_absolute():
        raise ValueError("External CLI sandbox setup failed: an absolute LAVENDER_TASKS_ROOT is required")
    workspace = Path(os.path.abspath(workspace))
    tasks_root = Path(os.path.abspath(tasks_root))
    # Resolve for comparison only (e.g. short 8.3 names); preparation still opens
    # the original path component by component and rejects every reparse point.
    canonical = workspace.resolve()
    canonical_root = tasks_root.resolve()
    protected = [Path(__file__).resolve().parents[3], Path.home().resolve()]
    if (canonical == Path(canonical.anchor)
            or str(workspace).startswith("\\\\") or str(tasks_root).startswith("\\\\")
            or canonical == canonical_root or not canonical.is_relative_to(canonical_root)
            or any(path.is_relative_to(canonical) for path in protected)):
        raise ValueError(f"External CLI sandbox setup failed: unsafe workspace {workspace}; "
                         "use a task directory strictly beneath the configured tasks root")
    return workspace


class SidAttributes(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("attributes", w.DWORD)]


class StartupInfo(c.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR),
                ("title", w.LPWSTR), ("x", w.DWORD), ("y", w.DWORD),
                ("xsize", w.DWORD), ("ysize", w.DWORD), ("xchars", w.DWORD),
                ("ychars", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
                ("show", w.WORD), ("reserved_size", w.WORD), ("reserved2", c.c_void_p),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]


class StartupInfoEx(c.Structure):
    _fields_ = [("startup", StartupInfo), ("attributes", c.c_void_p)]


class ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE),
                ("pid", w.DWORD), ("tid", w.DWORD)]


class FileInfo(c.Structure):
    _fields_ = [("attributes", w.DWORD), ("creation", w.FILETIME),
                ("access", w.FILETIME), ("write", w.FILETIME), ("volume", w.DWORD),
                ("size_high", w.DWORD), ("size_low", w.DWORD), ("links", w.DWORD),
                ("index_high", w.DWORD), ("index_low", w.DWORD)]


class UnicodeString(c.Structure):
    _fields_ = [("length", w.WORD), ("maximum", w.WORD), ("buffer", w.LPWSTR)]


class ObjectAttributes(c.Structure):
    _fields_ = [("length", w.ULONG), ("root", w.HANDLE), ("name", c.POINTER(UnicodeString)),
                ("attributes", w.ULONG), ("security", c.c_void_p), ("qos", c.c_void_p)]


class IoStatus(c.Structure):
    _fields_ = [("status", c.c_void_p), ("information", c.c_size_t)]


class DirectoryEntry(c.Structure):
    _fields_ = [("next", w.DWORD), ("index", w.DWORD), ("times_sizes", c.c_int64 * 6),
                ("attributes", w.DWORD), ("name_length", w.DWORD), ("ea_size", w.DWORD),
                ("short_length", c.c_byte), ("short_name", w.WCHAR * 12),
                ("file_id", c.c_int64), ("name", w.WCHAR * 1)]


class Trustee(c.Structure):
    _fields_ = [("multiple", c.c_void_p), ("multiple_op", c.c_int),
                ("form", c.c_int), ("type", c.c_int), ("name", c.c_void_p)]


class ExplicitAccess(c.Structure):
    _fields_ = [("permissions", w.DWORD), ("mode", c.c_int),
                ("inheritance", w.DWORD), ("trustee", Trustee)]


class WindowsAPI:
    def __init__(self):
        self.kernel = c.WinDLL("kernel32", use_last_error=True)
        self.security = c.WinDLL("advapi32", use_last_error=True)
        self.native = c.WinDLL("ntdll", use_last_error=True)
        p = c.c_void_p
        for dll, signatures in [
            (self.kernel, {
                "GetCurrentProcess": ([], w.HANDLE),
                "CloseHandle": ([w.HANDLE], w.BOOL),
                "LocalFree": ([p], p),
                "CreateFileW": ([w.LPCWSTR, w.DWORD, w.DWORD, p, w.DWORD, w.DWORD, w.HANDLE], w.HANDLE),
                "GetFileInformationByHandle": ([w.HANDLE, p], w.BOOL),
                "GetFileInformationByHandleEx": ([w.HANDLE, c.c_int, p, w.DWORD], w.BOOL),
                "GetStdHandle": ([w.DWORD], w.HANDLE),
                "SetHandleInformation": ([w.HANDLE, w.DWORD, w.DWORD], w.BOOL),
                "InitializeProcThreadAttributeList": ([p, w.DWORD, w.DWORD, p], w.BOOL),
                "UpdateProcThreadAttribute": ([p, w.DWORD, c.c_size_t, p, c.c_size_t, p, p], w.BOOL),
                "DeleteProcThreadAttributeList": ([p], None),
                "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
                "GetExitCodeProcess": ([w.HANDLE, p], w.BOOL),
                "ResumeThread": ([w.HANDLE], w.DWORD),
            }),
            (self.native, {
                "NtCreateFile": ([p, w.DWORD, p, p, p, w.DWORD, w.DWORD, w.DWORD,
                                   w.DWORD, p, w.DWORD], w.LONG),
                "RtlNtStatusToDosError": ([w.LONG], w.ULONG),
            }),
            (self.security, {
                "OpenProcessToken": ([w.HANDLE, w.DWORD, p], w.BOOL),
                "CreateRestrictedToken": ([w.HANDLE, w.DWORD, w.DWORD, p, w.DWORD, p, w.DWORD, p, p], w.BOOL),
                "ImpersonateLoggedOnUser": ([w.HANDLE], w.BOOL),
                "RevertToSelf": ([], w.BOOL),
                "SetTokenInformation": ([w.HANDLE, c.c_int, p, w.DWORD], w.BOOL),
                "GetTokenInformation": ([w.HANDLE, c.c_int, p, w.DWORD, p], w.BOOL),
                "ConvertStringSidToSidW": ([w.LPCWSTR, p], w.BOOL),
                "GetLengthSid": ([p], w.DWORD),
                "SetKernelObjectSecurity": ([w.HANDLE, w.DWORD, p], w.BOOL),
                "ConvertStringSecurityDescriptorToSecurityDescriptorW": ([w.LPCWSTR, w.DWORD, p, p], w.BOOL),
                "CreateProcessAsUserW": ([w.HANDLE, w.LPCWSTR, w.LPWSTR, p, p, w.BOOL,
                                          w.DWORD, p, w.LPCWSTR, p, p], w.BOOL),
                "GetSecurityInfo": ([w.HANDLE, c.c_int, w.DWORD, p, p, p, p, p], w.DWORD),
                "SetSecurityInfo": ([w.HANDLE, c.c_int, w.DWORD, p, p, p, p], w.DWORD),
                "SetEntriesInAclW": ([w.ULONG, p, p, p], w.DWORD),
            }),
        ]:
            for name, (args, result) in signatures.items():
                function = getattr(dll, name)
                function.argtypes, function.restype = args, result

    @staticmethod
    def check(ok, operation):
        if not ok:
            raise OSError(f"{operation}: {c.WinError(c.get_last_error())}")

    def sid(self, text: str, stack: ExitStack):
        sid = c.c_void_p()
        self.check(self.security.ConvertStringSidToSidW(text, c.byref(sid)), "ConvertStringSidToSidW")
        stack.callback(self.kernel.LocalFree, sid)
        return sid

    def token_info(self, token, kind):
        length = w.DWORD()
        self.security.GetTokenInformation(token, kind, None, 0, c.byref(length))
        data = c.create_string_buffer(length.value)
        self.check(self.security.GetTokenInformation(token, kind, data, length, c.byref(length)),
                   "GetTokenInformation")
        return data

    def low_token(self, stack):
        original, token = w.HANDLE(), w.HANDLE()
        # QUERY | DUPLICATE | ASSIGN_PRIMARY | ADJUST_DEFAULT; never enable privileges.
        self.check(self.security.OpenProcessToken(self.kernel.GetCurrentProcess(), 0x8B,
                                                  c.byref(original)), "OpenProcessToken")
        stack.callback(self.kernel.CloseHandle, original)
        if w.DWORD.from_buffer(self.token_info(original, 11)).value:
            raise OSError("caller already has restricting SIDs; start Lavender from a normal "
                          "non-admin user session (nested token sandbox is unsupported)")
        # Keep the user's identity and default DACL intact, including access to
        # OWNER RIGHTS-only private directories and ordinary runtime objects.
        self.check(self.security.CreateRestrictedToken(original, TOKEN_FLAGS, 0, None, 0, None,
                                                        0, None, c.byref(token)),
                   "CreateRestrictedToken(remove privileges)")
        stack.callback(self.kernel.CloseHandle, token)
        low_sid = self.sid("S-1-16-4096", stack)
        sid_size = self.security.GetLengthSid(low_sid)
        integrity = c.create_string_buffer(c.sizeof(SidAttributes) + sid_size)
        low = SidAttributes.from_buffer(integrity)
        low.sid = c.addressof(integrity) + c.sizeof(SidAttributes)
        low.attributes = 0x20  # SE_GROUP_INTEGRITY
        c.memmove(low.sid, low_sid, sid_size)
        self.check(self.security.SetTokenInformation(token, 25, integrity, len(integrity)),
                   "SetTokenInformation(Low integrity)")
        return token

    def open_relative(self, parent, name, access, *, create_dir=False):
        """Open one component against its pinned parent; never traverse reparse data."""
        text = c.create_unicode_buffer(name)
        length = len(name.encode("utf-16-le"))
        string = UnicodeString(length, length + 2, c.cast(text, w.LPWSTR))
        attributes = ObjectAttributes(c.sizeof(ObjectAttributes), parent, c.pointer(string),
                                      0x1040, None, None)  # OBJ_DONT_REPARSE | CASE_INSENSITIVE
        handle, status = w.HANDLE(), IoStatus()
        result = self.native.NtCreateFile(
            c.byref(handle), access | 0x100001, c.byref(attributes), c.byref(status), None,
            0x10 if create_dir else 0, 1, 3 if create_dir else 1,
            0x200020 | (1 if create_dir else 0), None, 0)
        # SYNCHRONIZE/READ_DATA, SHARE_READ, OPEN_IF/OPEN,
        # OPEN_REPARSE_POINT | SYNCHRONOUS_IO_NONALERT [| DIRECTORY_FILE].
        if result < 0:
            c.set_last_error(self.native.RtlNtStatusToDosError(result))
            self.check(False, f"open sandbox component (no reparse) {name}")
        return handle.value

    def entries(self, handle):
        """Enumerate the opened directory itself, even if its path becomes a junction."""
        data = c.create_string_buffer(65536)
        kind = 11  # FileIdBothDirectoryRestartInfo, then FileIdBothDirectoryInfo.
        while True:
            if not self.kernel.GetFileInformationByHandleEx(handle, kind, data, len(data)):
                if c.get_last_error() == 18:  # ERROR_NO_MORE_FILES
                    return
                self.check(False, "enumerate sandbox directory handle")
            kind, offset = 10, 0
            while True:
                entry = DirectoryEntry.from_buffer(data, offset)
                name = c.wstring_at(c.addressof(data) + offset + DirectoryEntry.name.offset,
                                    entry.name_length // 2)
                if name not in {".", ".."}:
                    yield name
                if not entry.next:
                    break
                offset += entry.next

    def label_workspace(self, workspace, stack, *, tasks_root, prepare_temp=False):
        workspace = validate_workspace(workspace, tasks_root)
        handles = []

        def inspect(handle, path):
            if handle == w.HANDLE(-1).value:
                self.check(False, f"open workspace object {path}")
            stack.callback(self.kernel.CloseHandle, handle)
            info = FileInfo()
            self.check(self.kernel.GetFileInformationByHandle(handle, c.byref(info)), "inspect workspace object")
            if info.attributes & 0x400:
                raise OSError(f"workspace contains a reparse point: {path}")
            if not info.attributes & 0x10 and info.links != 1:
                raise OSError(f"workspace contains a hard-linked file: {path}")
            return info

        # Start at the drive, then walk only by pinned parent handles. No later
        # path lookup can be redirected through a renamed/reparsed ancestor.
        path = Path(workspace.anchor)
        parent = self.kernel.CreateFileW(str(path), 0x100081, 1, None, 3, 0x02200000, None)
        inspect(parent, path)
        for name in workspace.parts[1:-1]:
            path /= name
            parent = self.open_relative(parent, name, 0x80)
            inspect(parent, path)  # Ancestors are never relabeled.

        def visit(handle, path):
            info = inspect(handle, path)
            handles.append(handle)
            if info.attributes & 0x10:
                for name in self.entries(handle):
                    visit(self.open_relative(handle, name, 0x80080), path / name)
            return info

        root = self.open_relative(parent, workspace.name, 0x80080)
        visit(root, workspace)
        if prepare_temp:
            # Atomic relative create/open, followed by inspection of that handle.
            # Never follow a competing temp junction through mkdir/is_dir/stat.
            temp = workspace / TEMP_DIR
            handle = self.open_relative(root, TEMP_DIR, 0x80080, create_dir=True)
            if not visit(handle, temp).attributes & 0x10:
                raise OSError(f"CLI temp path is not a directory: {temp}")
            # The medium-integrity bootstrap created this directory. Explicitly
            # label it below; do not rely on the creator's integrity level.
        label = c.c_void_p()
        self.check(self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "S:(ML;OICI;NW;;;LW)", 1, c.byref(label), None), "create Low integrity label")
        stack.callback(self.kernel.LocalFree, label)
        for handle in handles:
            # Handle-based label only: no DACL changes or recursive propagation.
            self.check(self.security.SetKernelObjectSecurity(handle, 0x10, label), "label workspace Low")

    def check_launch_access(self, token, executable, workspace):
        """Check real filesystem access as the child, without executing a CLI.

        Impersonating a restricted token of our own user needs no elevation.
        Only the temporary write probe creates an object, inside the workspace.
        """
        self.check(self.security.ImpersonateLoggedOnUser(token), "check sandbox token access")
        try:
            temp = workspace / TEMP_DIR
            for purpose, path, access in [
                ("cwd traverse", workspace, 0x100020),  # SYNCHRONIZE | FILE_TRAVERSE
                ("temp traverse", temp, 0x100020),
                ("executable read/execute", executable, 0x1200A9),
            ]:
                handle = self.kernel.CreateFileW(str(path), access, 7, None, 3, 0x02000000, None)
                if handle == w.HANDLE(-1).value:
                    self.check(False, f"sandbox {purpose} denied: {path}")
                self.kernel.CloseHandle(handle)
            probe = temp / (".lavender-access-" + uuid.uuid4().hex)
            # GENERIC_WRITE | DELETE, CREATE_NEW, TEMPORARY | DELETE_ON_CLOSE.
            handle = self.kernel.CreateFileW(str(probe), 0x40010000, 7, None, 1, 0x04000100, None)
            if handle == w.HANDLE(-1).value:
                self.check(False, f"sandbox temp write denied: {temp}")
            self.kernel.CloseHandle(handle)
        finally:
            self.check(self.security.RevertToSelf(), "restore bootstrap token after access check")

    def launch(self, token, argv, workspace, shell, stack):
        if shell:
            executable = str(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe")
            command = f'"{executable}" /d /s /c "{argv[0]}"'
        else:
            executable = argv[0]
            command = subprocess.list2cmdline(argv)
        self.check_launch_access(token, executable, workspace)
        startup = StartupInfoEx()
        startup.startup.cb = c.sizeof(startup)
        startup.startup.flags = 0x100  # STARTF_USESTDHANDLES
        streams = [self.kernel.GetStdHandle(n & 0xFFFFFFFF) for n in (-10, -11, -12)]
        startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = streams
        inherited = (w.HANDLE * len(set(streams)))(*dict.fromkeys(streams))
        for handle in inherited:
            self.check(self.kernel.SetHandleInformation(handle, 1, 1), "inherit CLI standard stream")
        size = c.c_size_t()
        self.kernel.InitializeProcThreadAttributeList(None, 1, 0, c.byref(size))
        attributes = c.create_string_buffer(size.value)
        self.check(self.kernel.InitializeProcThreadAttributeList(attributes, 1, 0, c.byref(size)),
                   "initialize CLI handle list")
        stack.callback(self.kernel.DeleteProcThreadAttributeList, attributes)
        self.check(self.kernel.UpdateProcThreadAttribute(attributes, 0, 0x20002, inherited,
                                                         c.sizeof(inherited), None, None),
                   "restrict inherited CLI handles")
        startup.attributes = c.cast(attributes, c.c_void_p)
        # The temp directory is already included in the workspace security pass.
        # Windows keys are case-insensitive; avoid duplicate spellings in the
        # environment block. TMPDIR also covers Python/POSIX-style CLI libraries.
        environment = {k: v for k, v in os.environ.items() if k.upper() not in {"TEMP", "TMP", "TMPDIR"}}
        temp = str(workspace / TEMP_DIR)
        environment.update(TEMP=temp, TMP=temp, TMPDIR=temp)
        block = c.create_unicode_buffer("\0".join(f"{k}={v}" for k, v in sorted(
            environment.items(), key=lambda item: item[0].upper())) + "\0\0")
        process = ProcessInfo()
        # This bootstrap joined the owning no-breakaway job before entering here;
        # the restricted child inherits it atomically, before executing any code.
        self.check(self.security.CreateProcessAsUserW(
            token, executable, c.create_unicode_buffer(command), None, None, True,
            CHILD_FLAGS, block, str(workspace), c.byref(startup), c.byref(process)),
            "CreateProcessAsUserW (no elevation or unsandboxed fallback)")
        stack.callback(self.kernel.CloseHandle, process.process)
        stack.callback(self.kernel.CloseHandle, process.thread)
        # No CLI code runs before this trusted startup acknowledgment. The adapter
        # waits for it before sending a potentially large prompt to stdin.
        print(READY, flush=True)
        if self.kernel.ResumeThread(process.thread) == 0xFFFFFFFF:
            self.check(False, "resume sandboxed CLI")
        if self.kernel.WaitForSingleObject(process.process, 0xFFFFFFFF) == 0xFFFFFFFF:
            self.check(False, "wait for sandboxed CLI")
        code = w.DWORD()
        self.check(self.kernel.GetExitCodeProcess(process.process, c.byref(code)), "get CLI exit code")
        if code.value:
            # Separate our UTF-8 diagnostics from a CLI's OEM/UTF-16 stderr.
            print(f"\nLAVENDER_SANDBOX_DIAGNOSTIC: child exit {code.value} (0x{code.value:08X}); executable={executable}; "
                  f"cwd={workspace}; TEMP/TMP/TMPDIR={temp}; token_flags=0x{TOKEN_FLAGS:X}; "
                  f"creation_flags=0x{CHILD_FLAGS:X}; "
                  "Low IL; cwd/temp/executable access checks passed", file=sys.stderr, flush=True)
        return code.value


OWNER_RIGHTS_SID = "S-1-3-4"
GENERIC_ALL = 0x001F01FF
GRANT_ACCESS = 1
SUB_CONTAINERS_AND_OBJECTS_INHERIT = 0x3
TRUSTEE_IS_SID = 0
SE_FILE_OBJECT = 1
DACL_SECURITY_INFORMATION = 0x4
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
READ_CONTROL = 0x00020000
FILE_READ_ATTRIBUTES = 0x80


def prepare_workspace(workspace) -> None:
    """Make one workspace directory labelable by the Low-integrity sandbox.

    Setting an object's mandatory integrity label requires WRITE_OWNER (WRITE_DAC
    is not enough; verified on Windows 11). A directory that only inherits a
    Modify ACE -- as ``<core>/router-workspace`` does under many real parents --
    has no WRITE_OWNER, so the sandbox's label pass dies with WinError 5 before
    the command ever starts. Add one inheritable OWNER RIGHTS full-control ACE to
    this workspace only; its children inherit it, and no other directory's DACL
    is read or written. A workspace that already grants the owner WRITE_OWNER is
    left untouched.
    """
    if os.name != "nt":
        return
    workspace = Path(workspace)
    api = WindowsAPI()
    handle = api.kernel.CreateFileW(str(workspace), WRITE_OWNER | FILE_READ_ATTRIBUTES,
                                    1, None, 3, 0x02200000, None)
    if handle != w.HANDLE(-1).value:
        api.kernel.CloseHandle(handle)
        return
    # Taking WRITE_DAC on our own directory is allowed implicitly for the owner.
    handle = api.kernel.CreateFileW(str(workspace), WRITE_DAC | READ_CONTROL,
                                    1, None, 3, 0x02200000, None)
    if handle == w.HANDLE(-1).value:
        raise OSError(f"prepare workspace {workspace}: cannot open for WRITE_DAC: "
                      f"{c.WinError(c.get_last_error())}")
    with ExitStack() as stack:
        stack.callback(api.kernel.CloseHandle, handle)
        dacl, descriptor = c.c_void_p(), c.c_void_p()
        api.check(api.security.GetSecurityInfo(handle, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
                                               None, None, c.byref(dacl), None,
                                               c.byref(descriptor)) == 0, "GetSecurityInfo")
        stack.callback(api.kernel.LocalFree, descriptor)
        entry = ExplicitAccess()
        entry.permissions = GENERIC_ALL
        entry.mode = GRANT_ACCESS
        entry.inheritance = SUB_CONTAINERS_AND_OBJECTS_INHERIT
        entry.trustee.multiple = None
        entry.trustee.multiple_op = 0
        entry.trustee.form = TRUSTEE_IS_SID
        entry.trustee.type = 0  # TRUSTEE_IS_UNKNOWN
        entry.trustee.name = api.sid(OWNER_RIGHTS_SID, stack)
        merged = c.c_void_p()
        api.check(api.security.SetEntriesInAclW(1, c.byref(entry), dacl,
                                                c.byref(merged)) == 0, "SetEntriesInAclW")
        stack.callback(api.kernel.LocalFree, merged)
        api.check(api.security.SetSecurityInfo(handle, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
                                               None, None, merged, None) == 0, "SetSecurityInfo")


def run_windows_sandbox(argv: list[str], workspace: Path, *, tasks_root: Path,
                        shell: bool = False) -> int:
    # Pin both lpCurrentDirectory and temp env values to the same absolute path.
    # Do not resolve symlinks here: label_workspace must reject the alias itself.
    workspace = validate_workspace(workspace, tasks_root)
    api = WindowsAPI()
    with ExitStack() as stack:
        token = api.low_token(stack)
        with ExitStack() as files:
            api.label_workspace(workspace, files, tasks_root=tasks_root, prepare_temp=True)
        return api.launch(token, argv, workspace, shell, stack)
