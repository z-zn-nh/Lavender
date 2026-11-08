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


class WindowsAPI:
    def __init__(self):
        self.kernel = c.WinDLL("kernel32", use_last_error=True)
        self.security = c.WinDLL("advapi32", use_last_error=True)
        p = c.c_void_p
        for dll, signatures in [
            (self.kernel, {
                "GetCurrentProcess": ([], w.HANDLE),
                "CloseHandle": ([w.HANDLE], w.BOOL),
                "LocalFree": ([p], p),
                "CreateFileW": ([w.LPCWSTR, w.DWORD, w.DWORD, p, w.DWORD, w.DWORD, w.HANDLE], w.HANDLE),
                "GetFileInformationByHandle": ([w.HANDLE, p], w.BOOL),
                "GetStdHandle": ([w.DWORD], w.HANDLE),
                "SetHandleInformation": ([w.HANDLE, w.DWORD, w.DWORD], w.BOOL),
                "InitializeProcThreadAttributeList": ([p, w.DWORD, w.DWORD, p], w.BOOL),
                "UpdateProcThreadAttribute": ([p, w.DWORD, c.c_size_t, p, c.c_size_t, p, p], w.BOOL),
                "DeleteProcThreadAttributeList": ([p], None),
                "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
                "GetExitCodeProcess": ([w.HANDLE, p], w.BOOL),
                "ResumeThread": ([w.HANDLE], w.DWORD),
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

    def label_workspace(self, workspace, stack, *, prepare_temp=False):
        # Hold directories against rename throughout preparation. Open each object
        # without following reparse points, and reject hard links before any ACL edit.
        handles = []

        def visit(path):
            handle = self.kernel.CreateFileW(str(path), 0x80000, 3, None, 3,
                                             0x02200000, None)  # WRITE_OWNER for LABEL_SECURITY_INFORMATION
            if handle == w.HANDLE(-1).value:
                self.check(False, f"open workspace object {path}")
            stack.callback(self.kernel.CloseHandle, handle)
            info = FileInfo()
            self.check(self.kernel.GetFileInformationByHandle(handle, c.byref(info)), "inspect workspace object")
            if info.attributes & 0x400:
                raise OSError(f"workspace contains a reparse point: {path}")
            if not info.attributes & 0x10 and info.links != 1:
                raise OSError(f"workspace contains a hard-linked file: {path}")
            handles.append(handle)
            if info.attributes & 0x10:
                for child in path.iterdir():
                    visit(child)

        visit(workspace)
        if prepare_temp:
            # Validate and hold the existing tree before creating anything: a
            # workspace or temp junction must not redirect preparation outside it.
            temp = workspace / TEMP_DIR
            try:
                temp.mkdir()
            except FileExistsError:
                if not temp.is_dir():
                    raise OSError(f"CLI temp path is not a directory: {temp}")
                # An existing temp directory was already inspected by visit().
            else:
                visit(temp)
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


def run_windows_sandbox(argv: list[str], workspace: Path, *, shell: bool = False) -> int:
    # Pin both lpCurrentDirectory and temp env values to the same absolute path.
    # Do not resolve symlinks here: label_workspace must reject the alias itself.
    workspace = workspace.absolute()
    api = WindowsAPI()
    with ExitStack() as stack:
        token = api.low_token(stack)
        with ExitStack() as files:
            api.label_workspace(workspace, files, prepare_temp=True)
        return api.launch(token, argv, workspace, shell, stack)
