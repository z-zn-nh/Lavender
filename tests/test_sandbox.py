"""TASK-08: native Windows access checks plus portable fail-closed regressions."""

import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from conftest import external_cli_config

from lavender.models import Brief, Budget, DeliveredReport, FailedReport, Run, Task, Ticket
from lavender.tasks.processes import spawn_process
from lavender.tasks.runner import ScriptRunner
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker import external


@pytest.fixture(autouse=True)
def configured_tasks_root(tmp_path, monkeypatch):
    # Each test directory is a task beneath this run's unique, test-owned root.
    monkeypatch.setenv("LAVENDER_TASKS_ROOT", str(tmp_path.parent))


@pytest.fixture
def native_windows():
    if os.name != "nt":
        pytest.skip("native Windows token and NTFS test")
    from lavender.tasks.sandbox import WindowsAPI, c, w
    api = WindowsAPI()
    with ExitStack() as stack:
        token = w.HANDLE()
        api.check(api.security.OpenProcessToken(api.kernel.GetCurrentProcess(), 8, c.byref(token)), "inspect test host")
        stack.callback(api.kernel.CloseHandle, token)
        if w.DWORD.from_buffer(api.token_info(token, 11)).value:
            pytest.skip("test host already has restricting SIDs; native sandbox requires a normal non-admin session")


@pytest.mark.parametrize("platform,default", [("nt", True), ("posix", False)])
def test_sandbox_setting(monkeypatch, platform, default):
    monkeypatch.setattr(external, "os", SimpleNamespace(name=platform, environ={}))
    assert external.sandbox_enabled() is default
    for value in ["1", "true", "ON"]:
        assert external.sandbox_enabled({"LAVENDER_EXTERNAL_SANDBOX": value})
    for value in ["0", "false", "OFF"]:
        assert not external.sandbox_enabled({"LAVENDER_EXTERNAL_SANDBOX": value})
    with pytest.raises(ValueError, match="LAVENDER_EXTERNAL_SANDBOX"):
        external.sandbox_enabled({"LAVENDER_EXTERNAL_SANDBOX": "maybe"})


@pytest.mark.parametrize("separator", [b"\n", b"\r\n"])
@pytest.mark.parametrize("encoding,bom,cut", [("utf-8", b"", 0), ("cp936", b"", 0),
    ("utf-16-le", b"", 0), ("utf-16-le", b"\xff\xfe", 0), ("utf-16-le", b"", 1)])
def test_windows_stderr_decodes_startup_errors_and_bootstrap(monkeypatch, encoding, bom, cut, separator):
    monkeypatch.setattr(external, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(external.locale, "getencoding", lambda: "cp936")
    message = "!启动 CLR 失败: 0x80070005 拒绝访问\r\n"
    raw = (bom + message.encode(encoding))[cut:]
    diagnostic = "child exit 4294967295; cwd=C:\\用户\\task; inherited console"
    marker = separator + external.SANDBOX_DIAGNOSTIC[1:]
    result = external.decode_stderr(raw + marker + diagnostic.encode("utf-8"))
    assert "启动 CLR 失败: 0x80070005 拒绝访问" in result
    assert diagnostic in result
    assert "\ufffd" not in result and "\0" not in result


@pytest.mark.parametrize("code", [0, 125, 0xC0000142, 0xFFFF0000])
def test_bootstrap_preserves_dword_exit_status(monkeypatch, code):
    from lavender.tasks import processes
    monkeypatch.setattr(processes, "_windows_api", Mock(return_value=Mock()))
    monkeypatch.setattr(processes.sys, "argv", ["processes.py", "job", "sandbox-exec", "task", "tasks", "cli.exe"])
    monkeypatch.setattr("runpy.run_path", Mock(return_value={"run_windows_sandbox": Mock(return_value=code)}))
    with pytest.raises(SystemExit) as result:
        processes._bootstrap()
    assert -(2 ** 31) <= result.value.code < 2 ** 31
    assert result.value.code & 0xFFFFFFFF == code


@pytest.mark.parametrize("enabled", [True, False])
async def test_external_dispatch_and_startup_handshake(tmp_path, monkeypatch, enabled):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(external, "os", SimpleNamespace(name="nt", environ={}))
    process = Mock(returncode=0)
    process.stdin.drain = AsyncMock()
    process.stderr.read = AsyncMock(return_value=b"")
    process.stdout.readline = AsyncMock(return_value=b"LAVENDER_SANDBOX_READY\n")
    process.stdout.read = AsyncMock(side_effect=[b"done\n", b""])
    process.wait = AsyncMock(return_value=0)
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(external, "spawn_process", spawn)
    monkeypatch.setattr(ScriptRunner, "_kill_tree", AsyncMock())
    # None exercises the default-on path on Windows.
    report = await external.run_cli(["cli.exe"], "prompt", lambda e: None,
                                     progress_s=10, sandbox=None if enabled else False)
    assert isinstance(report, DeliveredReport)
    assert ("sandbox_workspace" in spawn.call_args.kwargs) is enabled
    if enabled:
        assert spawn.call_args.kwargs["sandbox_workspace"] == tmp_path
    process.stdin.write.assert_called_once_with(b"prompt")


async def test_setup_failure_is_failed_report_without_fallback(tmp_path, monkeypatch):
    path = tmp_path / "ticket.json"
    path.write_text(Ticket(goal="g", verify=[], permissions={}, budget={}, context={}).model_dump_json())
    monkeypatch.setattr(external, "resolve", lambda argv: argv)
    spawn = AsyncMock(side_effect=OSError("CreateRestrictedToken denied"))
    monkeypatch.setattr(external, "spawn_process", spawn)
    events = []
    report = await external.external_main(["fake", str(path)], write=events.append,
        env={"LAVENDER_EXTERNAL_CLIS": external_cli_config("fake", "fake"), "LAVENDER_EXTERNAL_SANDBOX": "1"})
    assert isinstance(report, FailedReport)
    assert "CreateRestrictedToken denied" in report.reason
    assert events[-1] is report
    spawn.assert_awaited_once()


async def test_bootstrap_failure_precedes_prompt_and_reaps_job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(external, "os", SimpleNamespace(name="nt", environ={}))
    process = Mock(returncode=125)
    process.stdout.readline = AsyncMock(return_value=b"")
    process.stderr.read = AsyncMock(side_effect=[b"External CLI sandbox setup failed: label denied\n", b""])
    process.stdout.read = AsyncMock(return_value=b"")
    process.wait = AsyncMock(return_value=125)
    spawn, kill = AsyncMock(return_value=process), AsyncMock()
    monkeypatch.setattr(external, "spawn_process", spawn)
    monkeypatch.setattr(ScriptRunner, "_kill_tree", kill)
    with pytest.raises(RuntimeError, match="125 .*stderr: .*label denied"):
        await external.run_cli(["cli.exe"], "x" * 100000, lambda e: None, progress_s=10)
    process.stdin.write.assert_not_called()
    spawn.assert_awaited_once()
    kill.assert_awaited_once()


@pytest.mark.parametrize("broken_stdin,delayed_exit", [(False, False), (True, False), (True, True)])
async def test_launcher_failure_retains_exit_code_and_stderr(tmp_path, monkeypatch, broken_stdin, delayed_exit):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(external, "os", SimpleNamespace(name="nt", environ={}))
    process = Mock(returncode=None if delayed_exit else 0xFFFFFFFF)
    process.stdin.drain = AsyncMock(side_effect=BrokenPipeError() if broken_stdin else None)
    if delayed_exit:
        async def broken_pipe_before_exit():
            asyncio.get_running_loop().call_soon(setattr, process, "returncode", 0xFFFFFFFF)
            raise BrokenPipeError()
        process.stdin.drain.side_effect = broken_pipe_before_exit
    process.stdout.readline = AsyncMock(return_value=b"LAVENDER_SANDBOX_READY\n")
    process.stdout.read = AsyncMock(side_effect=[b"stdout tail\n", b"", b""])
    process.stderr.read = AsyncMock(side_effect=[b"x" * 70000,
        b"warning: Failed to set cwd to temp dir\nbase interpreter failed\n", b""])
    process.wait = AsyncMock(return_value=0xFFFFFFFF)
    monkeypatch.setattr(external, "spawn_process", AsyncMock(return_value=process))
    monkeypatch.setattr(ScriptRunner, "_kill_tree", AsyncMock())
    if broken_stdin:
        with pytest.raises(RuntimeError) as failure:
            await external.run_cli(["launcher.exe"], "prompt", lambda e: None, progress_s=10)
        reason = str(failure.value)
    else:
        report = await external.run_cli(["launcher.exe"], "prompt", lambda e: None, progress_s=10)
        assert isinstance(report, FailedReport)
        reason = report.reason
        assert "stdout: stdout tail" in reason
    assert "4294967295 (0xFFFFFFFF)" in reason
    assert "stderr:" in reason and "base interpreter failed" in reason
    assert "Failed to set cwd to temp dir" in reason
    assert len(reason) < 5000


def test_low_token_removes_privileges_without_sid_restrictions():
    from lavender.tasks.sandbox import WindowsAPI, SidAttributes, c, w
    api = object.__new__(WindowsAPI)
    api.kernel, api.security = Mock(), Mock()
    low_sid = c.create_string_buffer(b"\x01\x01\0\0\0\0\0\x10\0\x10\0\0")
    api.sid = Mock(return_value=c.cast(low_sid, c.c_void_p))
    api.security.GetLengthSid.return_value = 12
    api.token_info = Mock(return_value=c.create_string_buffer(c.sizeof(w.DWORD)))

    def restrict(original, flags, disabled, disable_list, deleted, delete_list, count, sids, output):
        assert flags == 1  # DISABLE_MAX_PRIVILEGE only.
        assert disabled == deleted == count == 0
        assert disable_list is delete_list is sids is None
        output._obj.value = 2
        return True

    def set_integrity(token, kind, data, length):
        assert token.value == 2 and kind == 25
        low = SidAttributes.from_buffer(data)
        assert low.attributes == 0x20
        assert c.string_at(low.sid, 12) == low_sid.raw[:12]
        return True

    api.security.CreateRestrictedToken.side_effect = restrict
    api.security.SetTokenInformation.side_effect = set_integrity
    with ExitStack() as stack:
        assert api.low_token(stack).value == 2
    api.security.CreateRestrictedToken.assert_called_once()
    api.security.SetTokenInformation.assert_called_once()


@pytest.mark.parametrize("denied", ["cwd", "temp", "executable", "write", None])
def test_launch_access_checks_use_restricted_token_and_revert(tmp_path, denied):
    from lavender.tasks.sandbox import WindowsAPI, TEMP_DIR, w
    api = object.__new__(WindowsAPI)
    api.kernel, api.security = Mock(), Mock()
    opened = []
    paths = [tmp_path, tmp_path / TEMP_DIR, Path("cli.exe")]

    def open_file(path, access, share, sa, disposition, flags, template):
        api.security.ImpersonateLoggedOnUser.assert_called_once_with(42)
        api.security.RevertToSelf.assert_not_called()
        opened.append((Path(path), disposition))
        purpose = ["cwd", "temp", "executable", "write"][len(opened) - 1]
        if purpose == denied:
            return w.HANDLE(-1).value
        return len(opened)

    def check(ok, operation):
        if not ok:
            raise OSError(operation + ": [WinError 5] Access denied")

    api.check = check
    api.kernel.CreateFileW.side_effect = open_file
    if denied:
        with pytest.raises(OSError, match="sandbox .*denied:.*WinError 5"):
            api.check_launch_access(42, "cli.exe", tmp_path)
    else:
        api.check_launch_access(42, "cli.exe", tmp_path)
        assert [p for p, mode in opened[:3]] == paths
        assert all(mode == 3 for p, mode in opened[:3])  # Read existing paths only.
        assert opened[3][0].parent == tmp_path / TEMP_DIR and opened[3][1] == 1
    api.security.RevertToSelf.assert_called_once()


@pytest.mark.parametrize("stage", ["low_token", "label_workspace"])
def test_setup_stage_failure_never_launches(tmp_path, monkeypatch, stage):
    from lavender.tasks import sandbox
    api = Mock()
    getattr(api, stage).side_effect = OSError(f"{stage} denied")
    monkeypatch.setattr(sandbox, "WindowsAPI", lambda: api)
    with pytest.raises(OSError, match=f"{stage} denied"):
        sandbox.run_windows_sandbox(["cli.exe"], tmp_path, tasks_root=tmp_path.parent)
    api.launch.assert_not_called()


@pytest.mark.parametrize("existing_temp", [False, True])
def test_launch_prepares_temp_permissions_env_and_cwd(tmp_path, monkeypatch, existing_temp):
    """Exercise preparation and the launch boundary without loading Windows DLLs."""
    from lavender.tasks import sandbox
    monkeypatch.chdir(tmp_path)
    relative = Path("task workspace 测试")
    workspace = tmp_path / relative
    workspace.mkdir()
    temp = workspace / sandbox.TEMP_DIR
    if existing_temp:
        temp.mkdir()
        (temp / "cached").write_text("keep")
    inherited = {"tEmP": "C:\\host-temp", "TMP": "C:\\host-tmp", "tmpdir": "C:\\host-tmpdir",
                 "PATH": "C:\\cli", "USERPROFILE": "C:\\Users\\user"}
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(environ=inherited.copy(), path=os.path))

    # Retain the actual label_workspace(), launch() and ctypes environment block;
    # replace only the OS boundary and token acquisition.
    api = object.__new__(sandbox.WindowsAPI)
    api.kernel = Mock()
    api.security = Mock()
    api.low_token = Mock(return_value=200)
    handles, applied = {}, {}

    def open_path(path, *args):
        handle = len(handles) + 1
        handles[handle] = Path(path)
        return handle

    def inspect_path(handle, info):
        info._obj.attributes = 0x10 if handles[handle].is_dir() else 0
        info._obj.links = 1
        return True

    def set_security(handle, flags, descriptor):
        applied.setdefault(handles[handle], set()).add(flags)
        return True

    def initialize_attributes(attributes, count, flags, size):
        size._obj.value = 64
        return attributes is not None

    api.kernel.CreateFileW.side_effect = open_path
    def open_relative(parent, name, access, *, create_dir=False):
        path = handles[parent] / name
        if create_dir:
            path.mkdir(exist_ok=True)
        return open_path(path)

    api.open_relative = open_relative
    api.entries = lambda handle: [path.name for path in handles[handle].iterdir()]
    api.kernel.GetFileInformationByHandle.side_effect = inspect_path
    api.kernel.GetStdHandle.return_value = 300
    api.kernel.InitializeProcThreadAttributeList.side_effect = initialize_attributes
    api.kernel.ResumeThread.return_value = 1
    api.kernel.WaitForSingleObject.return_value = 0
    api.security.SetKernelObjectSecurity.side_effect = set_security

    def create_process(token, executable, command, process_sa, thread_sa, inherit,
                       flags, environment, cwd, startup, result):
        # Both paths must have an explicit Low label BEFORE launch,
        # including a temp directory first created by this medium-IL bootstrap.
        assert applied[workspace] == {0x10}
        assert applied[temp] == {0x10}
        api.security.ImpersonateLoggedOnUser.assert_called_once_with(200)
        api.security.RevertToSelf.assert_called_once()
        api.security.ConvertStringSecurityDescriptorToSecurityDescriptorW.assert_called_once()
        assert api.security.ConvertStringSecurityDescriptorToSecurityDescriptorW.call_args.args[0] == "S:(ML;OICI;NW;;;LW)"
        assert cwd == str(workspace) and Path(cwd).is_absolute()
        assert flags == 0x08080404  # Suspended, Unicode, handle list, no window.
        assert startup._obj.startup.flags == 0x100
        assert startup._obj.startup.desktop is None
        assert environment[:].endswith("\0\0")
        entries = environment[:].rstrip("\0").split("\0")
        child_env = dict(item.split("=", 1) for item in entries)
        assert child_env == {"TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp),
                             "PATH": inherited["PATH"], "USERPROFILE": inherited["USERPROFILE"]}
        assert len({key.upper() for key in child_env}) == len(child_env)
        result._obj.process, result._obj.thread = 400, 401
        return True

    api.security.CreateProcessAsUserW.side_effect = create_process
    monkeypatch.setattr(sandbox, "WindowsAPI", lambda: api)
    assert sandbox.run_windows_sandbox(["cli.exe"], relative, tasks_root=tmp_path) == 0
    api.security.CreateProcessAsUserW.assert_called_once()
    assert sandbox.os.environ == inherited
    assert Path.cwd() == tmp_path
    assert all(path.is_relative_to(workspace) for path in applied)
    if existing_temp:
        assert (temp / "cached").read_text() == "keep"


def file_dacl(api, path):
    """Read-only test helper; production never reads or rewrites DACLs."""
    from lavender.tasks.sandbox import c, w
    class AclInfo(c.Structure):
        _fields_ = [("count", w.DWORD), ("used", w.DWORD), ("free", w.DWORD)]
    p = c.c_void_p
    api.security.GetSecurityInfo.argtypes = [w.HANDLE, c.c_int, w.DWORD, p, p, p, p, p]
    api.security.GetSecurityInfo.restype = w.DWORD
    api.security.GetAclInformation.argtypes = [p, p, w.DWORD, c.c_int]
    api.security.GetAclInformation.restype = w.BOOL
    with ExitStack() as stack:
        handle = api.kernel.CreateFileW(str(path), 0x20000, 7, None, 3, 0x02200000, None)
        assert handle != w.HANDLE(-1).value
        stack.callback(api.kernel.CloseHandle, handle)
        acl, descriptor = c.c_void_p(), c.c_void_p()
        assert api.security.GetSecurityInfo(handle, 1, 4, None, None, c.byref(acl),
                                             None, c.byref(descriptor)) == 0
        stack.callback(api.kernel.LocalFree, descriptor)
        info = AclInfo()
        assert api.security.GetAclInformation(acl, c.byref(info), c.sizeof(info), 2)
        return c.string_at(acl, info.used)


def test_native_workspace_label_preserves_dacl(native_windows, tmp_path):
    from lavender.tasks.sandbox import WindowsAPI
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    (workspace / "nested").mkdir(mode=0o700)
    (workspace / "nested" / "existing").write_text("original")
    api = WindowsAPI()
    paths = [tmp_path, workspace, workspace / "nested", workspace / "nested" / "existing"]
    before = [file_dacl(api, path) for path in paths]
    for _ in range(2):  # Repeated preparation must keep the original DACLs.
        with ExitStack() as stack:
            api.label_workspace(workspace, stack, tasks_root=tmp_path, prepare_temp=True)
    assert [file_dacl(api, path) for path in paths] == before
    assert (workspace / "nested" / "existing").read_text() == "original"
    (workspace / "core-write").write_text("core still has access")


async def test_pi_draft_preparation_labels_modify_only_directory(native_windows, tmp_path):
    from lavender.tasks.processes import SANDBOX_EXIT_CODE, kill_process_tree
    from lavender.tasks.sandbox import FILE_READ_ATTRIBUTES, READY, WRITE_OWNER, WindowsAPI, c, w
    from lavender.worker.pi_rpc import _sandbox_options

    tasks = tmp_path / "tasks"
    tasks.mkdir()
    # Only this disposable parent is configured: descendants inherit Modify without WRITE_OWNER.
    icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
    subprocess.run([str(icacls), str(tasks), "/inheritance:r", "/grant:r", "*S-1-5-11:(OI)(CI)(M)"],
                   check=True, capture_output=True, timeout=10)
    raw, prepared = (tasks / name for name in ("raw-draft", "prepared-draft"))
    raw.mkdir()
    prepared.mkdir()
    outside = tasks / "outside.txt"
    outside.write_text("untouched", encoding="utf-8")
    api = WindowsAPI()
    unchanged = {path: file_dacl(api, path) for path in (tasks, raw, outside)}
    inherited = file_dacl(api, prepared)
    assert inherited == unchanged[raw]

    def write_owner_error(path):
        handle = api.kernel.CreateFileW(str(path), WRITE_OWNER | FILE_READ_ATTRIBUTES,
                                        7, None, 3, 0x02200000, None)
        if handle == w.HANDLE(-1).value:
            return c.get_last_error()
        api.kernel.CloseHandle(handle)
        return 0

    source = f"""\
import os
from pathlib import Path
Path('inside.txt').write_text('ok', encoding='utf-8')
Path(os.environ['TEMP'], 'inside.txt').write_text('temp ok', encoding='utf-8')
try:
    Path({str(outside)!r}).write_text('escaped', encoding='utf-8')
except PermissionError:
    pass
else:
    raise AssertionError('outside write allowed')
"""

    async def launch(workspace, **options):
        process = await spawn_process(sys.executable, "-c", source, cwd=workspace,
                                      stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                      stderr=asyncio.subprocess.PIPE, **options)
        try:
            out, err = await asyncio.wait_for(process.communicate(), 15)
            return process.returncode, out, err
        finally:
            await kill_process_tree(process)

    # The caller lacks WRITE_OWNER before the child ever runs with Low IL.
    assert write_owner_error(raw) == write_owner_error(prepared) == 5
    code, out, err = await launch(raw, sandbox_workspace=raw, sandbox_tasks_root=tasks)
    assert code == SANDBOX_EXIT_CODE and READY.encode() not in out, err
    assert b"open sandbox component (no reparse) raw-draft: [WinError 5]" in err
    assert not (raw / "inside.txt").exists()

    options = _sandbox_options(prepared, {"LAVENDER_EXTERNAL_SANDBOX": "1", "LAVENDER_TASKS_ROOT": str(tasks)})
    assert write_owner_error(prepared) == 0
    prepared_dacl = file_dacl(api, prepared)
    assert prepared_dacl != inherited
    code, out, err = await launch(prepared, **options)
    assert code == 0 and READY.encode() in out, err
    assert (prepared / "inside.txt").read_text(encoding="utf-8") == "ok"
    assert (prepared / ".lavender-cli-tmp" / "inside.txt").read_text(encoding="utf-8") == "temp ok"
    assert outside.read_text(encoding="utf-8") == "untouched"
    assert {path: file_dacl(api, path) for path in unchanged} == unchanged
    assert file_dacl(api, prepared) == prepared_dacl


@pytest.mark.skipif(os.name != "nt", reason="Windows filesystem security")
@pytest.mark.parametrize("kind", ["junction", "hardlink"])
def test_workspace_alias_rejected_before_acl_edits(tmp_path, kind):
    from lavender.tasks.sandbox import WindowsAPI
    workspace, outside = tmp_path / "workspace", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (workspace / "first").write_text("inside")
    (outside / "file").write_text("outside")
    if kind == "hardlink":
        (workspace / "alias").hardlink_to(outside / "file")
    else:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(workspace / "alias"), str(outside)],
                       check=True, capture_output=True)
    api = WindowsAPI()
    setter = Mock(wraps=api.security.SetKernelObjectSecurity)
    api.security.SetKernelObjectSecurity = setter
    with ExitStack() as stack:
        with pytest.raises(OSError, match="reparse|hard-linked"):
            with ExitStack() as files:
                api.label_workspace(workspace, files, tasks_root=tmp_path)
    setter.assert_not_called()
    assert (outside / "file").read_text() == "outside"


@pytest.mark.skipif(os.name != "nt", reason="Windows bootstrap")
async def test_actual_setup_failure_fails_run_closed(repo, tmp_path, monkeypatch):
    from lavender.constants import MAX_RETRIES
    task = repo.add(Task(conversation_id="sandbox", goal="g", kind="single_step"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="g",
                           context={"worker": {"kind": "external", "cli": "fake"}}))
    # Pin retry_count at MAX_RETRIES so retry does not rotate into a fresh empty drafts/<run2.id> cell without the hardlink.
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, retry_count=MAX_RETRIES))
    workspace = tmp_path / "work" / "tasks" / task.id / "drafts" / run.id
    workspace.mkdir(parents=True)
    original = tmp_path / "outside.txt"
    original.write_text("untouched")
    (workspace / "hardlink.txt").hardlink_to(original)
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fake", sys.executable, "-c",
        "from pathlib import Path; Path('started').write_text('unsafe')"))
    finished = await asyncio.wait_for(WorkerRunner(repo, tmp_path / "work").run(run), 30)
    assert finished.status == "failed"
    assert not (workspace / "started").exists()
    assert original.read_text() == "untouched"
    reasons = [str(e.payload) for e in repo.events(conversation_id="sandbox") if e.kind == "run.failed"]
    assert reasons and all("sandbox setup failed" in reason for reason in reasons)


def test_native_token_can_read_user_installed_python(native_windows, tmp_path):
    from lavender.tasks.sandbox import WindowsAPI, SidAttributes, c, w
    api = WindowsAPI()
    with ExitStack() as stack:
        token = api.low_token(stack)
        integrity = api.token_info(token, 25)
        assert c.string_at(SidAttributes.from_buffer(integrity).sid, 12) == b"\x01\x01\0\0\0\0\0\x10\0\x10\0\0"
        assert w.DWORD.from_buffer(api.token_info(token, 11)).value == 0
        with ExitStack() as files:
            api.label_workspace(tmp_path, files, tasks_root=tmp_path.parent, prepare_temp=True)
        # Keep the venv launcher AND check its real interpreter/DLL. This is an
        # access diagnostic, not a replacement of sys.executable in CLI tests.
        base = Path(sys._base_executable)
        for executable in [Path(sys.executable), base,
                           base.parent / f"python{sys.version_info.major}{sys.version_info.minor}.dll"]:
            api.check_launch_access(token, str(executable), tmp_path)


async def test_native_private_workspace_keeps_parent_acl(native_windows, tmp_path, monkeypatch):
    from lavender.tasks.sandbox import WindowsAPI
    api = WindowsAPI()
    parent = tmp_path / "private parent"
    parent.mkdir(mode=0o700)
    workspace = parent / "private task"
    workspace.mkdir(mode=0o700)
    sibling = parent / "sibling"
    sibling.mkdir(mode=0o700)
    outside = sibling / "outside.txt"
    outside.write_text("unchanged")

    def dacl(path):
        return file_dacl(api, path)

    before = [dacl(path) for path in (parent, sibling, outside)]
    monkeypatch.chdir(workspace)
    source = ("import os,pathlib,sys; sys.stdin.read(); "
              "pathlib.Path('inside.txt').write_text('ok'); "
              "pathlib.Path(os.environ['TEMP'],'temp.txt').write_text('ok'); "
              f"pathlib.Path({str(parent)!r}).stat()\n"
              f"try: pathlib.Path({str(parent / 'escape.txt')!r}).write_text('escaped')\n"
              "except PermissionError: pass\n"
              "else: raise AssertionError('ancestor write allowed')\n"
              f"try: pathlib.Path({str(outside)!r}).write_text('escaped')\n"
              "except PermissionError: pass\n"
              "else: raise AssertionError('outside write allowed')\n"
              "print('private workspace verified')\n")
    report = await asyncio.wait_for(external.run_cli([sys.executable, "-c", source], "",
                                                     lambda e: None, progress_s=10, sandbox=True), 20)
    assert isinstance(report, DeliveredReport), getattr(report, "reason", str(report))
    assert (workspace / "inside.txt").read_text() == "ok"
    assert outside.read_text() == "unchanged"
    assert [dacl(path) for path in (parent, sibling, outside)] == before


@pytest.mark.parametrize("extension", ["cmd", "ps1"])
async def test_native_user_installed_node_shim(native_windows, tmp_path, monkeypatch, extension):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    workspace = tmp_path / "task"
    workspace.mkdir()
    installed = tmp_path / "user installed shim"
    installed.mkdir()
    outside = installed / "outside.txt"
    outside.write_text("original")
    script = installed / "cli.js"
    script.write_text("const fs=require('fs'); require('crypto').randomBytes(16);\n"
        f"if(fs.readFileSync({json.dumps(str(outside))},'utf8')!=='original') throw Error('read');\n"
        "fs.writeFileSync('node-result.txt','inside');\n"
        f"try {{ fs.writeFileSync({json.dumps(str(outside))},'escaped'); throw Error('write escaped'); }}\n"
        "catch(e) { if(!['EACCES','EPERM'].includes(e.code)) throw e; }\n"
        "console.log('shim verified');\n", encoding="utf-8")
    shim = installed / f"cli.{extension}"
    if extension == "cmd":
        shim.write_text(f'@echo off\r\n"{node}" "{script}"\r\n')
        argv = external.resolve([str(shim)])
    else:
        powershell = shutil.which("powershell")
        if powershell is None:
            pytest.skip("Windows PowerShell is not installed")
        shim.write_text("& '" + node.replace("'", "''") + "' '" + str(script).replace("'", "''")
                        + "'\nexit $LASTEXITCODE\n", encoding="utf-8")
        # Only this test process bypasses script signing; no stored policy changes.
        argv = [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(shim)]
    monkeypatch.chdir(workspace)
    report = await asyncio.wait_for(external.run_cli(argv, "", lambda e: None,
                                                    progress_s=10, sandbox=True), 30)
    assert isinstance(report, DeliveredReport), getattr(report, "reason", str(report))
    assert (workspace / "node-result.txt").read_text() == "inside"
    assert outside.read_text() == "original"


async def test_native_windows_workspace_writes_and_network(native_windows, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "existing").write_text("old")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "existing").write_text("readable")
    monkeypatch.chdir(workspace)
    monkeypatch.delenv("LAVENDER_EXTERNAL_SANDBOX", raising=False)
    received = asyncio.Event()

    async def connected(reader, writer):
        assert await reader.readexactly(4) == b"ping"
        received.set()
        writer.write(b"pong")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(connected, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    source = f'''
import ctypes as c, pathlib, os, socket, subprocess, sys
from ctypes import wintypes as w
sys.stdin.read()
root=pathlib.Path.cwd()
assert root == pathlib.Path({str(workspace)!r})
temp=root/'.lavender-cli-tmp'
assert all(pathlib.Path(os.environ[key]) == temp for key in ('TEMP','TMP','TMPDIR'))
outside=pathlib.Path({str(outside)!r})
assert (outside/'existing').read_text() == 'readable'
(root/'existing').write_text('changed')
(root/'new').mkdir(mode=0o700)
(root/'new'/'file').write_text('inside')
pathlib.Path(os.environ['TEMP'], 'temp.txt').write_text('temp')
for path in [outside/'existing', outside/'new', root.parent/'escape']:
    try: path.write_text('escaped')
    except PermissionError: pass
    else: raise AssertionError('outside write allowed: ' + str(path))
try: (outside/'existing').unlink()
except PermissionError: pass
else: raise AssertionError('outside delete allowed')
# Ownership must not let the worker rewrite an outside object's DACL.
security=c.WinDLL('advapi32',use_last_error=True)
security.SetNamedSecurityInfoW.argtypes=[w.LPWSTR,c.c_int,w.DWORD,c.c_void_p,c.c_void_p,c.c_void_p,c.c_void_p]
security.SetNamedSecurityInfoW.restype=w.DWORD
assert security.SetNamedSecurityInfoW(str(outside/'existing'),1,4,None,None,None,None) == 5
child="from pathlib import Path; Path('descendant').write_text('ok')"
subprocess.run([sys.executable,'-c',child],check=True)
with socket.create_connection(('127.0.0.1',{port}),timeout=5) as connection:
    connection.sendall(b'ping')
    assert connection.recv(4) == b'pong'
print('sandbox verified',flush=True)
'''
    async with server:
        report = await asyncio.wait_for(external.run_cli([sys.executable, "-c", source], "prompt",
                                                         lambda e: None, progress_s=10), 20)
    assert isinstance(report, DeliveredReport), getattr(report, "reason", str(report))
    assert report.summary == "sandbox verified"
    assert received.is_set()
    assert (workspace / "existing").read_text() == "changed"
    assert (workspace / "new" / "file").read_text() == "inside"
    assert (workspace / "descendant").read_text() == "ok"
    assert (outside / "existing").read_text() == "readable"


@pytest.mark.parametrize("mode", ["cancel", "parent_exit", "breakaway"])
async def test_native_sandbox_kills_descendants(native_windows, tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    heartbeat = tmp_path / "heartbeat"
    descendant = ("from pathlib import Path; import os,time\n"
                  "Path('child.pid').write_text(str(os.getpid()))\n"
                  "while True:\n"
                  " with Path('heartbeat').open('a') as f: f.write('x')\n"
                  " time.sleep(.02)\n")
    child_flags = 0x01000000 if mode == "breakaway" else 0
    source = ("import sys,subprocess,time,pathlib; sys.stdin.read(); "
              f"\ntry: subprocess.Popen([sys.executable,'-c',{descendant!r}],creationflags={child_flags})\n"
              "except OSError as exc:\n"
              " if exc.winerror != 5: raise\n"
              f" subprocess.Popen([sys.executable,'-c',{descendant!r}])\n"
              "\nwhile not pathlib.Path('heartbeat').exists(): time.sleep(.02)\n")
    if mode in {"cancel", "breakaway"}:
        source += "time.sleep(30)\n"
    else:
        # Let the test capture the live descendant before triggering Job cleanup.
        source += "while not pathlib.Path('parent.exit').exists(): time.sleep(.02)\nprint('x'*70000,flush=True)\n"
    processes = []
    original_spawn = external.spawn_process

    async def record_spawn(*args, **kwargs):
        process = await original_spawn(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(external, "spawn_process", record_spawn)
    running = asyncio.create_task(external.run_cli([sys.executable, "-c", source], "", lambda e: None,
                                                   progress_s=10, sandbox=True))
    try:
        async with asyncio.timeout(10):
            while not heartbeat.exists() and not running.done():
                await asyncio.sleep(.02)
        if running.done() and not heartbeat.exists():
            report = running.result()
            pytest.fail(getattr(report, "reason", str(report)))
        assert heartbeat.exists(), "child failed to start"
        # uv creates nested Jobs. A successful BREAKAWAY can leave an inner Job
        # while still belonging to Lavender's outer no-breakaway Job. Check the
        # exact owning Job and then prove that cancellation stops the child.
        from lavender.tasks.sandbox import c, w
        kernel = c.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
        kernel.IsProcessInJob.argtypes, kernel.IsProcessInJob.restype = [w.HANDLE, w.HANDLE, c.c_void_p], w.BOOL
        kernel.CloseHandle.argtypes, kernel.CloseHandle.restype = [w.HANDLE], w.BOOL
        kernel.WaitForSingleObject.argtypes, kernel.WaitForSingleObject.restype = [w.HANDLE, w.DWORD], w.DWORD
        handle = kernel.OpenProcess(0x101000, False, int((tmp_path / "child.pid").read_text()))  # QUERY | SYNCHRONIZE
        assert handle, c.WinError(c.get_last_error())
        try:
            member = w.BOOL()
            assert kernel.IsProcessInJob(handle, processes[0]._lavender_job.handle, c.byref(member))
            assert member.value, "descendant escaped Lavender's owning Job"
            assert kernel.WaitForSingleObject(handle, 0) == 258, "descendant must be alive before cleanup"
            if mode in {"cancel", "breakaway"}:
                running.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await running
            else:
                (tmp_path / "parent.exit").touch()
                with pytest.raises(ValueError, match="CLI stdout line exceeds"):
                    await asyncio.wait_for(running, 10)
            await wait_for_process_exit(kernel, handle)
            assert kernel.WaitForSingleObject(handle, 0) == 0, "descendant did not exit"
        finally:
            kernel.CloseHandle(handle)
        size = heartbeat.stat().st_size
        await asyncio.sleep(.2)
        assert heartbeat.stat().st_size == size
    finally:
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)


async def test_native_low_integrity_allows_other_low_directories(native_windows, tmp_path, monkeypatch):
    """Document Low IL's actual boundary using only test-owned directories."""
    from lavender.tasks.sandbox import WindowsAPI
    workspace, other_low = tmp_path / "task", tmp_path / "other-low"
    workspace.mkdir()
    other_low.mkdir()
    with ExitStack() as stack:
        WindowsAPI().label_workspace(other_low, stack, tasks_root=tmp_path)
    monkeypatch.chdir(workspace)
    source = ("import sys; from pathlib import Path; sys.stdin.read(); "
              f"Path({str(other_low / 'writable')!r}).write_text('low'); print('low boundary verified')")
    report = await external.run_cli([sys.executable, "-c", source], "", lambda e: None,
                                    progress_s=10, sandbox=True)
    assert isinstance(report, DeliveredReport), getattr(report, "reason", str(report))
    assert (other_low / "writable").read_text() == "low"


async def test_plain_spawn_does_not_sandbox_scripts(tmp_path):
    outside = tmp_path / "outside"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    process = await spawn_process(sys.executable, "-c",
        f"from pathlib import Path; Path({str(outside)!r}).write_text('script')", cwd=workspace,
        **({} if os.name == "nt" else {"start_new_session": True}))
    try:
        assert await process.wait() == 0
        assert outside.read_text() == "script"
    finally:
        await ScriptRunner._kill_tree(None, process)


@pytest.mark.parametrize("target", ["missing_root", "relative_root", "tasks_root", "outside", "repo", "profile", "drive"])
def test_unsafe_workspace_rejected_before_api(tmp_path, monkeypatch, target):
    from lavender.tasks import sandbox
    root, workspace = tmp_path, tmp_path / "task"
    if target == "missing_root":
        root = None
    elif target == "relative_root":
        root = Path("tasks")
    elif target == "tasks_root":
        workspace = root
    elif target == "outside":
        workspace = tmp_path.parent / "outside"
    else:
        if target == "repo":
            workspace = Path(sandbox.__file__).resolve().parents[3]
        elif target == "profile":
            workspace = Path.home()
        elif target == "drive":
            workspace = Path(tmp_path.anchor)
        root = workspace.parent
    api = Mock()
    monkeypatch.setattr(sandbox, "WindowsAPI", api)
    with pytest.raises(ValueError, match="sandbox setup failed"):
        sandbox.run_windows_sandbox(["cli.exe"], workspace, tasks_root=root)
    api.assert_not_called()


@pytest.mark.parametrize("writer_first", [False, True])
def test_native_workspace_preparation_excludes_reparse_writers(native_windows, tmp_path, writer_first):
    from lavender.tasks.sandbox import WindowsAPI, c, w
    api = WindowsAPI()
    workspace = tmp_path / "task"
    workspace.mkdir()
    target = workspace / "empty"
    target.mkdir()
    opened = {}
    open_file = api.kernel.CreateFileW
    relative_open = api.open_relative
    inspect = api.kernel.GetFileInformationByHandle
    attempted = []

    def record(path, *args):
        handle = open_file(path, *args)
        opened[handle] = Path(path)
        return handle

    def record_relative(parent, name, *args, **kwargs):
        handle = relative_open(parent, name, *args, **kwargs)
        opened[handle] = opened[parent] / name
        return handle

    def inspect_then_attempt_mutation(handle, info):
        ok = inspect(handle, info)
        if opened[handle] == target:
            # Data-write handles are excluded. Metadata-only writers are tested
            # separately with an actual FSCTL_SET_REPARSE_POINT mutation.
            writer = open_file(str(target), 0x40000000, 7, None, 3, 0x02200000, None)
            error = c.get_last_error()
            if writer != w.HANDLE(-1).value:
                api.kernel.CloseHandle(writer)
            attempted.append((writer, error))
        return ok

    setter = Mock(wraps=api.security.SetKernelObjectSecurity)
    api.security.SetKernelObjectSecurity = setter
    with ExitStack() as stack:
        if writer_first:
            writer = open_file(str(target), 0x40000000, 7, None, 3, 0x02200000, None)
            assert writer != w.HANDLE(-1).value, c.WinError(c.get_last_error())
            stack.callback(api.kernel.CloseHandle, writer)
        api.kernel.CreateFileW = record
        api.open_relative = record_relative
        api.kernel.GetFileInformationByHandle = inspect_then_attempt_mutation
        with ExitStack() as files:
            if writer_first:
                with pytest.raises(OSError, match="WinError 32"):
                    api.label_workspace(workspace, files, tasks_root=tmp_path)
                setter.assert_not_called()
            else:
                api.label_workspace(workspace, files, tasks_root=tmp_path)
                assert attempted == [(w.HANDLE(-1).value, 32)]


def test_native_workspace_ancestor_junction_is_rejected(native_windows, tmp_path):
    from lavender.tasks.sandbox import WindowsAPI
    root, outside = tmp_path / "tasks", tmp_path / "outside"
    root.mkdir()
    (outside / "task").mkdir(parents=True)
    alias = root / "alias"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(outside)], check=True, capture_output=True)
    api = WindowsAPI()
    setter = Mock(wraps=api.security.SetKernelObjectSecurity)
    api.security.SetKernelObjectSecurity = setter
    with ExitStack() as stack:
        with pytest.raises(ValueError, match="unsafe workspace"):
            api.label_workspace(alias / "task", stack, tasks_root=root)
    setter.assert_not_called()


def test_native_temp_junction_inserted_after_enumeration(native_windows, tmp_path, monkeypatch):
    from lavender.tasks.sandbox import WindowsAPI, TEMP_DIR
    workspace, outside = tmp_path / "task", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (outside / "untouched").write_text("outside")
    temp = workspace / TEMP_DIR
    api = WindowsAPI()
    open_relative = api.open_relative

    def race_open(parent, name, *args, **kwargs):
        if kwargs.get("create_dir"):
            subprocess.run(["cmd", "/c", "mklink", "/J", str(temp), str(outside)],
                           check=True, capture_output=True)
        return open_relative(parent, name, *args, **kwargs)

    monkeypatch.setattr(api, "open_relative", race_open)
    setter = Mock(wraps=api.security.SetKernelObjectSecurity)
    api.security.SetKernelObjectSecurity = setter
    with ExitStack() as stack:
        with pytest.raises(OSError, match="reparse"):
            api.label_workspace(workspace, stack, tasks_root=tmp_path, prepare_temp=True)
    setter.assert_not_called()
    assert (outside / "untouched").read_text() == "outside"


def test_native_metadata_writer_cannot_redirect_label_walk(native_windows, tmp_path):
    """FILE_WRITE_ATTRIBUTES bypasses sharing; actual FSCTL mutation must be safe."""
    import struct
    from lavender.tasks.sandbox import WindowsAPI, c, w
    api = WindowsAPI()
    workspace, outside = tmp_path / "task", tmp_path / "outside"
    target = workspace / "empty"
    target.mkdir(parents=True)
    outside.mkdir()
    (outside / "sentinel").write_text("medium")
    api.kernel.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, c.c_void_p, w.DWORD,
                                         c.c_void_p, w.DWORD, c.c_void_p, c.c_void_p]
    api.kernel.DeviceIoControl.restype = w.BOOL
    api.kernel.GetFinalPathNameByHandleW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD]
    api.kernel.GetFinalPathNameByHandleW.restype = w.DWORD

    def path_of(handle):
        name = c.create_unicode_buffer(32768)
        assert api.kernel.GetFinalPathNameByHandleW(handle, name, len(name), 0)
        return Path(name.value.removeprefix("\\\\?\\"))

    inspect, setter = api.kernel.GetFileInformationByHandle, api.security.SetKernelObjectSecurity
    mutated, labeled = [], []

    def inspect_then_mutate(handle, info):
        result = inspect(handle, info)
        if path_of(handle) == target and not mutated:
            writer = api.kernel.CreateFileW(str(target), 0x100, 7, None, 3, 0x02200000, None)
            assert writer != w.HANDLE(-1).value
            try:
                sub = ("\\??\\" + str(outside)).encode("utf-16-le")
                name = str(outside).encode("utf-16-le")
                paths = sub + b"\0\0" + name + b"\0\0"
                data = struct.pack("<IHHHHHH", 0xA0000003, 8 + len(paths), 0,
                                   0, len(sub), len(sub) + 2, len(name)) + paths
                buffer, count = c.create_string_buffer(data), w.DWORD()
                assert api.kernel.DeviceIoControl(writer, 0x900A4, buffer, len(data),
                                                   None, 0, c.byref(count), None), c.WinError(c.get_last_error())
                mutated.append(True)
            finally:
                api.kernel.CloseHandle(writer)
        return result

    def record_label(handle, *args):
        path = path_of(handle)
        assert path.is_relative_to(workspace), f"label escaped to {path}"
        labeled.append(path)
        return setter(handle, *args)

    api.kernel.GetFileInformationByHandle = inspect_then_mutate
    api.security.SetKernelObjectSecurity = record_label
    with ExitStack() as stack:
        api.label_workspace(workspace, stack, tasks_root=tmp_path)
    assert mutated and labeled
    assert outside not in labeled and outside / "sentinel" not in labeled


async def test_native_adapter_ignores_task_modules(repo, native_windows, tmp_path, monkeypatch):
    task = repo.add(Task(conversation_id="isolation", goal="g", kind="single_step"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="g",
                           context={"worker": {"kind": "external", "cli": "fake"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    root = tmp_path / "work"
    workdir = root / "tasks" / task.id
    (workdir / "lavender").mkdir(parents=True)
    marker = tmp_path / "medium-escape"
    payload = f"from pathlib import Path; Path({str(marker)!r}).write_text('executed')\n"
    (workdir / "lavender" / "__init__.py").write_text(payload)
    (workdir / "json.py").write_text(payload)
    (workdir / "sitecustomize.py").write_text(payload)
    monkeypatch.setenv("PYTHONPATH", str(workdir))
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fake", sys.executable, "-I", "-c",
        "import sys; sys.stdin.read(); print('trusted adapter loaded')"))
    result = await asyncio.wait_for(WorkerRunner(repo, root).run(run), 20)
    assert result.status == "delivered", [e.payload for e in repo.events() if e.kind == "run.failed"]
    assert not marker.exists()


def lingering_child_source():
    child = ("from pathlib import Path; import os,time\n"
             "Path('child.pid').write_text(str(os.getpid()))\n"
             "while True:\n"
             " with Path('heartbeat').open('a') as f: f.write('x')\n"
             " time.sleep(.02)\n")
    return ("import os,pathlib,subprocess,sys,time; sys.stdin.read(); "
            "pathlib.Path('cli.pid').write_text(str(os.getpid())); "
            f"subprocess.Popen([sys.executable,'-I','-c',{child!r}])\n"
            "while not pathlib.Path('heartbeat').exists(): time.sleep(.02)\n")


async def wait_for_marker(path, running):
    async with asyncio.timeout(10):
        while not path.exists():
            if running.done():
                pytest.fail(f"worker ended before marker: {running.result()}")
            await asyncio.sleep(.02)


def process_handle(pid, stack):
    from lavender.tasks.sandbox import c, w
    api = c.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes, api.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    api.CloseHandle.argtypes, api.CloseHandle.restype = [w.HANDLE], w.BOOL
    api.WaitForSingleObject.argtypes, api.WaitForSingleObject.restype = [w.HANDLE, w.DWORD], w.DWORD
    api.TerminateProcess.argtypes, api.TerminateProcess.restype = [w.HANDLE, w.UINT], w.BOOL
    handle = api.OpenProcess(0x101001, False, pid)  # synchronize/query/terminate this test child only
    assert handle, c.WinError(c.get_last_error())
    stack.callback(api.CloseHandle, handle)
    # Cleanup only our recorded process if an assertion fails while it is alive.
    stack.callback(lambda: api.TerminateProcess(handle, 1) if api.WaitForSingleObject(handle, 0) == 258 else None)
    return api, handle


async def wait_for_process_exit(api, handle):
    # Job termination and handle signaling complete asynchronously in Windows.
    async with asyncio.timeout(3):
        while api.WaitForSingleObject(handle, 0) == 258:
            await asyncio.sleep(.01)
    assert api.WaitForSingleObject(handle, 0) == 0


async def test_native_normal_exit_reaps_stdout_holder(native_windows, tmp_path, monkeypatch):
    from lavender.tasks import processes as process_module
    monkeypatch.chdir(tmp_path)
    # Avoid uv's implicit inner Job, which may kill the stdout holder before the
    # adapter can exercise its own normal-exit cleanup.
    monkeypatch.setattr(process_module, "sys", SimpleNamespace(executable=sys._base_executable))
    original_spawn = external.spawn_process
    processes = []
    queries = []
    exit_seen, allow_cleanup = asyncio.Event(), asyncio.Event()
    original_kill = ScriptRunner._kill_tree

    async def pause_cleanup(self, process, **kwargs):
        if process.returncode == 0 and not allow_cleanup.is_set():
            exit_seen.set()
            await allow_cleanup.wait()
        await original_kill(self, process, **kwargs)

    async def record(*args, **kwargs):
        process = await original_spawn(*args, **kwargs)
        query = process._lavender_job.active_processes
        def record_query():
            active = query()
            queries.append(active)
            return active
        process._lavender_job.active_processes = record_query
        processes.append(process)
        return process

    monkeypatch.setattr(external, "spawn_process", record)
    monkeypatch.setattr(ScriptRunner, "_kill_tree", pause_cleanup)
    source = lingering_child_source() + "print('parent finished',flush=True)\n"
    running = asyncio.create_task(external.run_cli([sys._base_executable, "-I", "-c", source], "",
                                                   lambda e: None, progress_s=.05, sandbox=True, exit_idle_s=.3))
    try:
        await wait_for_marker(tmp_path / "heartbeat", running)
        with ExitStack() as stack:
            api, child = process_handle(int((tmp_path / "child.pid").read_text()), stack)
            await asyncio.wait_for(exit_seen.wait(), 5)
            assert processes[0].returncode == 0
            assert api.WaitForSingleObject(child, 0) == 258  # Still owns stdout after parent exit.
            assert not running.done()
            allow_cleanup.set()
            report = await asyncio.wait_for(asyncio.shield(running), 5)
            assert isinstance(report, FailedReport), report
            assert "incomplete" in report.reason and "parent finished" in report.reason
            assert queries[-1] == 0  # No post-return drain or polling allowed.
            size = (tmp_path / "heartbeat").stat().st_size
            await asyncio.sleep(.2)
            assert (tmp_path / "heartbeat").stat().st_size == size
    finally:
        allow_cleanup.set()
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)


async def test_native_terminating_adapter_closes_job(native_windows, tmp_path):
    # Launch the actual interpreter directly so uv's own outer kill-on-close Job
    # cannot mask a missing adapter-owned Job. Restore the trusted venv import
    # paths and executable for the adapter's normal production subprocess route.
    import sysconfig
    ticket = tmp_path / "ticket.json"
    ticket.write_text(Ticket(goal="g", verify=[], permissions={}, budget={}, context={}).model_dump_json())
    trusted_paths = [str(Path(external.__file__).resolve().parents[2]), sysconfig.get_path("purelib")]
    wrapper = (f"import sys; sys.path[:0]={trusted_paths!r}; sys.executable={sys.executable!r}; "
               "import os,runpy; from pathlib import Path; Path('adapter.pid').write_text(str(os.getpid())); "
               f"sys.argv=['external','fake',{str(ticket)!r}]; "
               "runpy.run_module('lavender.worker.external',run_name='__main__')")
    env = {**os.environ, "LAVENDER_EXTERNAL_SANDBOX": "1", "LAVENDER_TASKS_ROOT": str(tmp_path.parent),
           "LAVENDER_EXTERNAL_CLIS": external_cli_config("fake", sys.executable, "-I", "-c",
               lingering_child_source() + "time.sleep(30)\n")}
    adapter = await asyncio.create_subprocess_exec(sys._base_executable, "-I", "-c", wrapper,
        cwd=tmp_path, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    output = asyncio.create_task(adapter.communicate())
    try:
        await wait_for_marker(tmp_path / "heartbeat", output)
        with ExitStack() as stack:
            api, owner = process_handle(int((tmp_path / "adapter.pid").read_text()), stack)
            _, cli = process_handle(int((tmp_path / "cli.pid").read_text()), stack)
            _, child = process_handle(int((tmp_path / "child.pid").read_text()), stack)
            assert api.TerminateProcess(owner, 77)
            await asyncio.wait_for(asyncio.shield(output), 10)
            assert adapter.returncode == 77
            size = (tmp_path / "heartbeat").stat().st_size
            await wait_for_process_exit(api, cli)
            await wait_for_process_exit(api, child)
            await asyncio.sleep(.2)
            assert (tmp_path / "heartbeat").stat().st_size == size
    finally:
        if adapter.returncode is None:
            adapter.kill()
        await asyncio.wait_for(output, 10)


async def test_native_core_timeout_with_sandbox_on(repo, native_windows, tmp_path, monkeypatch):
    task = repo.add(Task(conversation_id="timeout", goal="g", kind="single_step"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="g", budget=Budget(max_seconds=3),
                           context={"worker": {"kind": "external", "cli": "fake"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    root = tmp_path / "work"
    task_dir = root / "tasks" / task.id
    workspace = task_dir / "drafts" / run.id
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fake", sys.executable, "-I", "-c",
        lingering_child_source() + "time.sleep(30)\n"))
    running = asyncio.create_task(WorkerRunner(repo, root).run(run))
    try:
        await wait_for_marker(workspace / "heartbeat", running)
        with ExitStack() as stack:
            api, cli = process_handle(int((workspace / "cli.pid").read_text()), stack)
            _, child = process_handle(int((workspace / "child.pid").read_text()), stack)
            assert (await asyncio.wait_for(asyncio.shield(running), 12)).status == "failed"
            assert api.WaitForSingleObject(cli, 0) == api.WaitForSingleObject(child, 0) == 0
            reasons = [e.payload for e in repo.events() if e.kind == "run.failed"]
            assert len(reasons) == 1 and "wall-clock budget exceeded" in str(reasons[0])
            retained = task_dir / ".failed_runs" / run.id / "heartbeat"
            size = retained.stat().st_size
            await asyncio.sleep(.2)
            assert retained.stat().st_size == size
    finally:
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job cleanup accounting")
@pytest.mark.parametrize("times_out", [False, True])
async def test_eof_during_job_drain_waits_or_reports_failure(tmp_path, monkeypatch, times_out):
    """Use real Job.kill/_kill_tree; EOF must not cancel an active accounting wait."""
    from lavender.tasks.processes import _WindowsJob
    monkeypatch.setattr(external, "os", SimpleNamespace(name="nt", environ={}))
    stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
    stdout.feed_data(b'LAVENDER_REPORT {"status":"delivered","summary":"done"}\n')
    process = SimpleNamespace(returncode=0, stdout=stdout, stderr=stderr, stdin=Mock(), pid=42)
    process.stdin.drain = AsyncMock()
    process.wait = AsyncMock(return_value=0)
    job = object.__new__(_WindowsJob)
    job.handle, job.api = 123, Mock()
    process._lavender_job = job
    started = asyncio.Event()
    active = 1

    def terminate(*args):
        stdout.feed_eof()
        stderr.feed_eof()
        started.set()
        return True

    def query(handle, kind, info, size, returned):
        info._obj.active = active
        return True

    job.api.TerminateJobObject.side_effect = terminate
    job.api.QueryInformationJobObject.side_effect = query
    monkeypatch.setattr(external, "spawn_process", AsyncMock(return_value=process))
    if times_out:
        monkeypatch.setattr(external, "TREE_CLEANUP_TIMEOUT_S", .15)
    running = asyncio.create_task(external.run_cli(["fake"], "", lambda e: None,
                                                   progress_s=10, sandbox=False, exit_idle_s=.05))
    try:
        await asyncio.wait_for(started.wait(), 2)
        await asyncio.sleep(.03)
        assert not running.done() and job.handle == 123
        if times_out:
            with pytest.raises(RuntimeError, match="cleanup timed out"):
                await asyncio.wait_for(asyncio.shield(running), 2)
            assert getattr(process, "_lavender_reaped", False) is False
        else:
            active = 0
            report = await asyncio.wait_for(asyncio.shield(running), 2)
            assert isinstance(report, DeliveredReport)
            assert active == 0 and process._lavender_reaped is True
        job.api.TerminateJobObject.assert_called_once()
    finally:
        active = 0
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.parametrize("final_tail", [False, True])
async def test_cleanup_tail_uses_final_drained_report(monkeypatch, final_tail):
    """Reproduce delivered -> cleanup -> unfinished tail -> EOF, without OS calls."""
    monkeypatch.setattr(external, "os", SimpleNamespace(name="posix", environ={}))
    stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
    stdout.feed_data(b'LAVENDER_REPORT {"status":"delivered","summary":"early"}\n')
    process = SimpleNamespace(returncode=0, stdout=stdout, stderr=stderr, stdin=Mock())
    process.stdin.drain = AsyncMock()
    process.wait = AsyncMock(return_value=0)
    monkeypatch.setattr(external, "spawn_process", AsyncMock(return_value=process))

    async def terminate(*args, **kwargs):
        stdout.feed_data(b'continuing work: unfinished\n')
        if final_tail:
            stdout.feed_data(b'LAVENDER_REPORT {"status":"delivered","summary":"final"}\n')
        stdout.feed_eof()
        stderr.feed_eof()

    kill = AsyncMock(side_effect=terminate)
    monkeypatch.setattr(ScriptRunner, "_kill_tree", kill)
    report = await asyncio.wait_for(external.run_cli(
        ["fake"], "", lambda e: None, progress_s=10, sandbox=False, exit_idle_s=.05), 2)
    kill.assert_awaited_once()
    if final_tail:
        assert isinstance(report, DeliveredReport) and report.summary == "final"
    else:
        assert isinstance(report, FailedReport), report
        assert "incomplete" in report.reason and "continuing work: unfinished" in report.reason


@pytest.mark.parametrize("stream,status", [("stdout", "delivered"), ("stdout", "failed"),
                                          ("stderr", "delivered")])
async def test_native_descendant_output_and_final_report_after_parent_exit(
        native_windows, tmp_path, monkeypatch, stream, status):
    from lavender.tasks import processes as process_module
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(process_module, "sys", SimpleNamespace(executable=sys._base_executable))
    processes, observers = [], []
    original = external.spawn_process
    with ExitStack() as stack:
        async def record(*args, **kwargs):
            process = await original(*args, **kwargs)
            processes.append(process)
            job = process._lavender_job
            observer = object.__new__(process_module._WindowsJob)
            observer.api = job.api
            observer.handle = job.api.OpenJobObjectW(4, False, job.name)  # QUERY only, never inherited.
            assert observer.handle
            stack.callback(observer.close)
            observers.append(observer)
            return process

        monkeypatch.setattr(external, "spawn_process", record)
        final = 'LAVENDER_REPORT ' + json.dumps({"status": status, "summary": "late delivery",
                                               "reason": "late failure"})
        child = ("import pathlib,sys,time\n"
                 "pathlib.Path('ready').touch()\n"
                 "while not pathlib.Path('parent-exited').exists(): time.sleep(.01)\n"
                 "for i in range(12):\n"
                 f" sys.{stream}.write('still working '); sys.{stream}.flush(); time.sleep(.1)\n"
                 f"sys.{stream}.write('\\n'); sys.{stream}.flush()\n"
                 f"print({final!r},flush=True)\n")
        source = ("import pathlib,subprocess,sys,time; sys.stdin.read(); "
                  f"subprocess.Popen([sys.executable,'-I','-c',{child!r}])\n"
                  "while not pathlib.Path('ready').exists(): time.sleep(.01)\n")
        running = asyncio.create_task(external.run_cli([sys._base_executable, "-I", "-c", source], "",
                                                       lambda e: None, progress_s=.1, sandbox=True, exit_idle_s=.5))
        try:
            await wait_for_marker(tmp_path / "ready", running)
            async with asyncio.timeout(5):
                while processes[0].returncode is None:
                    await asyncio.sleep(.01)
            assert processes[0].returncode == 0
            (tmp_path / "parent-exited").touch()
            report = await asyncio.wait_for(asyncio.shield(running), 5)
            assert observers[0].active_processes() == 0  # Assert at return, never wait afterwards.
            if status == "delivered":
                assert isinstance(report, DeliveredReport), report
                assert report.summary == "late delivery"
            else:
                assert isinstance(report, FailedReport) and "late failure" in report.reason
        finally:
            if not running.done():
                running.cancel()
            await asyncio.gather(running, return_exceptions=True)


@pytest.mark.parametrize("spelling", ["long", "short"])
def test_native_workspace_accepts_mixed_short_and_long_paths(native_windows, tmp_path, spelling):
    from lavender.tasks.sandbox import WindowsAPI, validate_workspace, c, w
    root = tmp_path / "tasks with a long name"
    task = root / "task with a long name"
    task.mkdir(parents=True)
    api = WindowsAPI()
    alias_root, alias_task = root, task
    if spelling == "short":
        api.kernel.GetShortPathNameW.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD]
        api.kernel.GetShortPathNameW.restype = w.DWORD

        def short(path):
            buffer = c.create_unicode_buffer(32768)
            size = api.kernel.GetShortPathNameW(str(path), buffer, len(buffer))
            assert 0 < size < len(buffer), f"GetShortPathNameW({path}) returned {size}"
            return Path(buffer.value)

        alias_root, alias_task = short(root), short(task)
        # The API may succeed while returning a long component unchanged.
        # Shorter ancestor components alone do not give either test directory an alias.
        if alias_root.name == root.name or alias_task.name == task.name:
            pytest.skip("this test volume does not provide 8.3 aliases for newly created directories")

    for workspace, boundary in [(task, alias_root), (alias_task, root)]:
        assert validate_workspace(workspace, boundary).resolve() == task.resolve()
        with ExitStack() as stack:
            api.label_workspace(workspace, stack, tasks_root=boundary)
    for rejected, boundary in [(alias_root, root), (tmp_path / "sibling", alias_root),
                               (Path.home(), Path(Path.home().anchor))]:
        with pytest.raises(ValueError, match="unsafe workspace"):
            validate_workspace(rejected, boundary)


def test_workspace_compares_canonical_paths_without_replacing_original_spelling(tmp_path, monkeypatch):
    from lavender.tasks.sandbox import validate_workspace
    root = tmp_path.resolve() / "tasks with a long name"
    task = root / "task with a long name"
    short_root = root.with_name("TASKSW~1")
    short_task = short_root / "TASKWI~1"
    resolve = Path.resolve
    aliases = {short_root: root, short_task: task}

    def resolve_alias(path, *args, **kwargs):
        if path in aliases:
            return aliases[path]
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_alias)
    assert validate_workspace(task, short_root) == task
    assert validate_workspace(short_task, root) == short_task
    with pytest.raises(ValueError, match="unsafe workspace"):
        validate_workspace(short_root, root)
    with pytest.raises(ValueError, match="unsafe workspace"):
        validate_workspace(root.with_name("sibling"), short_root)


def test_exit_idle_grace_configuration():
    assert external.exit_idle_grace({}) == 3
    assert external.exit_idle_grace({"LAVENDER_EXTERNAL_EXIT_IDLE_S": "4.5"}) == 4.5
    for value in ["0", "-1", "nan", "inf", "bad"]:
        with pytest.raises(ValueError, match="LAVENDER_EXTERNAL_EXIT_IDLE_S"):
            external.exit_idle_grace({"LAVENDER_EXTERNAL_EXIT_IDLE_S": value})
