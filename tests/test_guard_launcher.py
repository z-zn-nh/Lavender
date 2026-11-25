import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell launcher")
LAUNCHER = Path(__file__).resolve().parents[1] / "start-lavender-guard.ps1"
POWERSHELL = ["powershell.exe", "-NoProfile", "-NonInteractive"]


@pytest.mark.parametrize("layout", ["defaults", "overrides", "extended"])
def test_guard_launcher_uses_daily_log_and_returns_native_exit_code(tmp_path, layout):
    script = tmp_path / "script directory" / LAUNCHER.name
    script.parent.mkdir()
    shutil.copyfile(LAUNCHER, script)
    caller = tmp_path / "caller directory"
    caller.mkdir()
    env = os.environ.copy()
    env.update(TEMP=str(tmp_path), TMP=str(tmp_path))
    for name in ("LAVENDER_REPO_ROOT", "LAVENDER_VENV", "LAVENDER_LOG_DIR", "LAVENDER_USAGE_GUARD"):
        env.pop(name, None)
    quota = ''
    if layout != "defaults":
        quota = '{"task_requests":123}'
        repo = tmp_path / "repo override"
        repo.mkdir()
        venv = tmp_path / "venv override"
        logs = tmp_path / "nested" / "log override"
        prefix = "\\\\?\\" if layout == "extended" else ""
        env.update(LAVENDER_REPO_ROOT=prefix + str(repo), LAVENDER_VENV=prefix + str(venv),
                   LAVENDER_LOG_DIR=prefix + str(logs), LAVENDER_USAGE_GUARD=quota)
    else:
        repo = script.parent
        venv = repo / ".venv"
        logs = repo / "logs"

    # A native stub that reports its launch context and never loads Python.
    python = venv / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    source = tmp_path / "Stub.cs"
    source.write_text('''using System;
public class Stub {
    public static int Main(string[] args) {
        Console.WriteLine(Environment.CurrentDirectory);
        Console.WriteLine(string.Join(" ", args));
        Console.WriteLine("quota=" + Environment.GetEnvironmentVariable("LAVENDER_USAGE_GUARD"));
        Console.Error.WriteLine("stub stderr");
        return 23;
    }
}
''', encoding="ascii")
    build_env = dict(env, STUB_SOURCE=str(source), STUB_EXE=str(python))
    build = subprocess.run([*POWERSHELL, "-Command",
                            "Add-Type -Path $env:STUB_SOURCE -OutputAssembly $env:STUB_EXE "
                            "-OutputType ConsoleApplication -ErrorAction Stop"],
                           cwd=caller, env=build_env, capture_output=True, timeout=30)
    assert build.returncode == 0, (build.stdout, build.stderr)

    command = [*POWERSHELL, "-ExecutionPolicy", "Bypass", "-File", str(script)]
    before = date.today()
    first = subprocess.run(command, cwd=caller, env=env, capture_output=True, timeout=20)
    assert first.returncode == 23, (first.stdout, first.stderr)
    log, = logs.glob("core-*.log")
    assert log.name in {f"core-{day:%Y%m%d}.log" for day in (before, date.today())}
    first_content = log.read_text(encoding="utf-8-sig")
    assert set(first_content.splitlines()) == {str(repo), "-u -m lavender.server", f"quota={quota}", "stub stderr"}
    assert not (caller / "logs").exists()
    if layout != "defaults":
        assert not (repo / "logs").exists()

    second = subprocess.run(command, cwd=caller, env=env, capture_output=True, timeout=20)
    assert second.returncode == 23, (second.stdout, second.stderr)
    if log.name == f"core-{date.today():%Y%m%d}.log":
        appended = log.read_text(encoding="utf-8-sig")
        assert appended.startswith(first_content)
        assert len(appended) > len(first_content)


def test_guard_launcher_normalizes_extended_unc_without_accessing_network(tmp_path):
    env = dict(os.environ, STUB_LAUNCHER=str(LAUNCHER), STUB_UNC=r"\\?\UNC\host\share\logs",
               TEMP=str(tmp_path), TMP=str(tmp_path))
    # Load just the path functions from the AST, not the launcher body.
    command = (
        "$tokens=$null; $errors=$null; "
        "$ast=[System.Management.Automation.Language.Parser]::ParseFile("
        "$env:STUB_LAUNCHER,[ref]$tokens,[ref]$errors); "
        "if ($errors) { exit 1 }; "
        "foreach ($statement in $ast.EndBlock.Statements) { "
        "if ($statement -is [System.Management.Automation.Language.FunctionDefinitionAst]) { "
        ". ([scriptblock]::Create($statement.Extent.Text)) } }; "
        "Get-LaunchPath 'STUB_UNC' ''"
    )
    result = subprocess.run([*POWERSHELL, "-Command", command], cwd=tmp_path,
                            env=env, capture_output=True, timeout=20)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.decode().strip() == r"\\host\share\logs"


def test_guard_launcher_reports_long_log_path_before_trying_to_launch(tmp_path):
    script = tmp_path / LAUNCHER.name
    shutil.copyfile(LAUNCHER, script)
    env = dict(os.environ, LAVENDER_REPO_ROOT=str(tmp_path), LAVENDER_VENV=str(tmp_path / "missing"),
               LAVENDER_LOG_DIR="\\\\?\\" + str(tmp_path / ("x" * (250 - len(str(tmp_path)) - 1))),
               TEMP=str(tmp_path), TMP=str(tmp_path))
    command = [*POWERSHELL, "-ExecutionPolicy", "Bypass", "-File", str(script)]
    result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, timeout=20)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert b"LAVENDER_LOG_DIR (daily log) is too long for Windows PowerShell 5.1" in result.stderr
