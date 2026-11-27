"""Launch owned process trees, including Windows descendants of exited parents."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import uuid

# The standalone bootstrap reports sandbox preparation failures on stderr and
# exits with this code; the job never started.
SANDBOX_SETUP_FAILED = "External CLI sandbox setup failed"
SANDBOX_EXIT_CODE = 125


def _windows_api():
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
        "OpenJobObjectW": ([wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        "SetInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        "QueryInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                       wintypes.DWORD, ctypes.c_void_p], wintypes.BOOL),
        "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        "GetCurrentProcess": ([], wintypes.HANDLE),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (args, result) in signatures.items():
        function = getattr(api, name)
        function.argtypes, function.restype = args, result
    return api


class _WindowsJob:
    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                ("max_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
            ]

        self.api = _windows_api()
        self.name = "lavender-" + uuid.uuid4().hex
        self.handle = self.api.CreateJobObjectW(None, self.name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None

    def active_processes(self) -> int:
        import ctypes
        from ctypes import wintypes

        class Accounting(ctypes.Structure):
            _fields_ = [("times", ctypes.c_int64 * 4), ("page_faults", wintypes.DWORD),
                        ("total", wintypes.DWORD), ("active", wintypes.DWORD),
                        ("terminated", wintypes.DWORD)]

        info = Accounting()
        if not self.api.QueryInformationJobObject(
                self.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.active

    async def kill(self, timeout: float):
        import ctypes

        if self.handle:
            if not self.api.TerminateJobObject(self.handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            # Termination is asynchronous. A dead group leader's wait() alone
            # cannot guarantee that descendants stopped writing before rollback.
            try:
                async with asyncio.timeout(timeout):
                    while self.active_processes():
                        await asyncio.sleep(0.01)
            finally:
                self.close()


async def spawn_process(*argv: str, shell: bool = False,
                        sandbox_workspace: Path | None = None,
                        sandbox_tasks_root: Path | None = None, **options) -> asyncio.subprocess.Process:
    # The protocol and captured output are UTF-8, even under a legacy console.
    env = options.get("env")
    env = os.environ if env is None else env
    options["env"] = {key: value for key, value in env.items()
                      if key.upper() not in {"PYTHONUTF8", "PYTHONIOENCODING"}}
    options["env"].update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    if os.name != "nt":
        return await asyncio.create_subprocess_exec(*argv, **options)
    if sandbox_workspace is not None:
        from lavender.tasks.sandbox import validate_workspace
        sandbox_workspace = validate_workspace(sandbox_workspace, sandbox_tasks_root)
    try:
        job = _WindowsJob()
    except OSError as exc:
        if sandbox_workspace is not None:
            raise OSError(f"External CLI sandbox setup failed (Job Object): {exc}") from exc
        raise
    try:
        # The bootstrap joins before starting user code. Assigning a newly spawned
        # CLI in the parent races with that CLI spawning children and exiting.
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), job.name,
            ("sandbox-" if sandbox_workspace is not None else "") + ("shell" if shell else "exec"),
            *([str(sandbox_workspace), str(sandbox_tasks_root)] if sandbox_workspace is not None else []), *argv,
            creationflags=subprocess.CREATE_NO_WINDOW, **options,
        )
    except BaseException:
        job.close()
        raise
    process._lavender_job = job
    return process


async def kill_process_tree(
    process: asyncio.subprocess.Process,
    *,
    timeout: float = 5.0,
    graceful: bool = True,
) -> None:
    """Terminate a spawned process and any descendants using Windows Job / POSIX pgid."""
    from contextlib import suppress
    import signal

    if getattr(process, "_lavender_reaped", False) is True:
        return
    if os.name == "nt":
        job = getattr(process, "_lavender_job", None)
        if job is not None:
            await job.kill(timeout)
        else:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/T", "/F", "/PID", str(process.pid),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
    else:
        if graceful and process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), timeout)
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    with suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), timeout)
    process._lavender_reaped = True


def _bootstrap():
    import ctypes

    api = _windows_api()
    handle = api.OpenJobObjectW(0x0001, False, sys.argv[1])  # JOB_OBJECT_ASSIGN_PROCESS
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not api.AssignProcessToJobObject(handle, api.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        # Only the owning runner retains a handle. Its exit kills the job too.
        api.CloseHandle(handle)
    if sys.argv[2].startswith("sandbox-"):
        # -I removes the script directory from sys.path. Load only this trusted
        # sibling by absolute path; the standalone bootstrap needs no site packages.
        import runpy
        run_windows_sandbox = runpy.run_path(str(Path(__file__).with_name("sandbox.py")))["run_windows_sandbox"]
        code = run_windows_sandbox(sys.argv[5:], Path(sys.argv[3]), tasks_root=Path(sys.argv[4]),
                                   shell=sys.argv[2] == "sandbox-shell")
        # sys.exit parses a signed C int; a Win32 DWORD above INT_MAX otherwise
        # becomes -1, hiding NTSTATUS failures such as STATUS_DLL_INIT_FAILED.
        raise SystemExit(ctypes.c_int32(code).value)
    shell = sys.argv[2] == "shell"
    command = sys.argv[3] if shell else sys.argv[3:]
    raise SystemExit(subprocess.call(command, shell=shell,
                                    stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        _bootstrap()
    except Exception as exc:
        if len(sys.argv) > 2 and sys.argv[2].startswith("sandbox-"):
            print(f"{SANDBOX_SETUP_FAILED}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            raise SystemExit(SANDBOX_EXIT_CODE)
        raise
