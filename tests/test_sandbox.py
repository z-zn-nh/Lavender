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

from lavender.models import Brief, DeliveredReport, FailedReport, Run, Task, Ticket
from lavender.tasks.processes import spawn_process
from lavender.tasks.runner import ScriptRunner
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker import external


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
    monkeypatch.setattr(processes.sys, "argv", ["processes.py", "job", "sandbox-exec", "task", "cli.exe"])
    monkeypatch.setitem(sys.modules, "sandbox", SimpleNamespace(run_windows_sandbox=Mock(return_value=code)))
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
    lines = ([b"LAVENDER_SANDBOX_READY\n"] if enabled else []) + [b"done\n", b""]
    process.stdout.readline = AsyncMock(side_effect=lines)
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
        env={"LAVENDER_EXTERNAL_CLIS": '{"fake":["fake"]}', "LAVENDER_EXTERNAL_SANDBOX": "1"})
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
    process.stdout.readline = AsyncMock(side_effect=[b"LAVENDER_SANDBOX_READY\n", b"stdout tail\n", b""])
    process.stdout.read = AsyncMock(return_value=b"")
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
        sandbox.run_windows_sandbox(["cli.exe"], tmp_path)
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
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(environ=inherited.copy()))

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
    assert sandbox.run_windows_sandbox(["cli.exe"], relative) == 0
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
            api.label_workspace(workspace, stack, prepare_temp=True)
    assert [file_dacl(api, path) for path in paths] == before
    assert (workspace / "nested" / "existing").read_text() == "original"
    (workspace / "core-write").write_text("core still has access")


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
                api.label_workspace(workspace, files)
    setter.assert_not_called()
    assert (outside / "file").read_text() == "outside"


@pytest.mark.skipif(os.name != "nt", reason="Windows bootstrap")
async def test_actual_setup_failure_fails_run_closed(repo, tmp_path, monkeypatch):
    task = repo.add(Task(conversation_id="sandbox", goal="g", kind="single_step"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="g",
                           context={"worker": {"kind": "external", "cli": "fake"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    workspace = tmp_path / "work" / "tasks" / task.id
    workspace.mkdir(parents=True)
    original = tmp_path / "outside.txt"
    original.write_text("untouched")
    (workspace / "hardlink.txt").hardlink_to(original)
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", json.dumps({"fake": [sys.executable, "-c",
        "from pathlib import Path; Path('started').write_text('unsafe')"]}))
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
            api.label_workspace(tmp_path, files, prepare_temp=True)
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
        # Close the descendant's pipe via a protocol error after the CLI exits.
        source += "print('x'*70000,flush=True)\n"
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
        handle = kernel.OpenProcess(0x1000, False, int((tmp_path / "child.pid").read_text()))
        assert handle, c.WinError(c.get_last_error())
        try:
            member = w.BOOL()
            assert kernel.IsProcessInJob(handle, processes[0]._lavender_job.handle, c.byref(member))
            assert member.value, "descendant escaped Lavender's owning Job"
        finally:
            kernel.CloseHandle(handle)
        if mode in {"cancel", "breakaway"}:
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        else:
            with pytest.raises(ValueError):
                await asyncio.wait_for(running, 10)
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
        WindowsAPI().label_workspace(other_low, stack)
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
