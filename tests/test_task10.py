"""Claude/pi state isolation using synthetic credentials and Python stubs only."""

import asyncio
import json
import os
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from lavender.models import DeliveredReport
from lavender.tasks.runtime_state import cleanup_cli_state
from lavender.worker import cli_state, external
from test_external import ticket


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.mark.parametrize("source_kind", ["default", "configured", "seed", "legacy", "custom_oauth"])
def test_claude_auth_locations_and_minimal_config(tmp_path, monkeypatch, source_kind):
    home, target = tmp_path / "home", tmp_path / "task/.lavender-cli-tmp/claude"
    target.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    env = {}
    if source_kind in {"default", "legacy"}:
        source = home / ".claude"
        config = source / ".config.json" if source_kind == "legacy" else home / ".claude.json"
    else:
        source = tmp_path / "seed"
        env["CLAUDE_CONFIG_DIR" if source_kind == "configured" else "LAVENDER_CLAUDE_SEED_HOME"] = str(source)
        config = source / ".claude.json"
    if source_kind == "seed":
        env["CLAUDE_CONFIG_DIR"] = str(tmp_path / "ignored")
    if source_kind == "custom_oauth":
        env["CLAUDE_CODE_CUSTOM_OAUTH_URL"] = "https://fixture.invalid"
        config = source / ".claude-custom-oauth.json"
    account = {"primaryApiKey": "fixture", "oauthAccount": {"accountUuid": "fixture"},
               "projects": {"private-path": {}}, "mcpServers": {"do-not-copy": {}}}
    put(config, account)
    put(source / ".credentials.json", {"claudeAiOauth": {"accessToken": "fixture"}, "mcpOAuth": {}})
    put(source / "settings.json", {"model": "fixture-model", "env": {
        "ANTHROPIC_AUTH_TOKEN": "fixture", "ANTHROPIC_BASE_URL": "https://fixture.invalid",
        "CLAUDE_CONFIG_DIR": "outside", "UNRELATED": "ignored",
    }, "hooks": {"do-not-run": []}, "enabledPlugins": {"do-not-copy": True}})
    cli_state.seed_claude(target, env)
    assert env["CLAUDE_CONFIG_DIR"] == str(target)
    assert env["CLAUDE_CODE_TMPDIR"] == str(target.parent)
    main_name = ".claude-custom-oauth.json" if source_kind == "custom_oauth" else ".claude.json"
    assert cli_state.read_object(target / main_name) == {key: account[key] for key in ("primaryApiKey", "oauthAccount")}
    assert cli_state.read_object(target / ".credentials.json") == {"claudeAiOauth": {"accessToken": "fixture"}}
    assert cli_state.read_object(target / "settings.json") == {"model": "fixture-model", "env": {
        "ANTHROPIC_AUTH_TOKEN": "fixture", "ANTHROPIC_BASE_URL": "https://fixture.invalid"}}
    assert cli_state.read_object(config) == account
    assert {p.name for p in target.iterdir()} == {main_name, ".credentials.json", "settings.json"}


@pytest.mark.parametrize("source_kind", ["default", "configured", "seed"])
def test_pi_auth_locations_and_minimal_config(tmp_path, monkeypatch, source_kind):
    home, target = tmp_path / "home", tmp_path / "task/.lavender-cli-tmp/pi"
    target.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    env = {}
    source = home / ".pi/agent" if source_kind == "default" else tmp_path / "seed"
    if source_kind != "default":
        env["PI_CODING_AGENT_DIR" if source_kind == "configured" else "LAVENDER_PI_SEED_HOME"] = str(source)
    if source_kind == "seed":
        env["PI_CODING_AGENT_DIR"] = str(tmp_path / "ignored")
    auth = {"fixture": {"type": "api_key", "key": "fixture"}}
    models = {"providers": {"fixture": {"baseUrl": "https://fixture.invalid"}}}
    put(source / "auth.json", auth)
    put(source / "models.json", models)
    put(source / "settings.json", {"defaultProvider": "fixture", "defaultModel": "test",
                                  "packages": ["do-not-install"], "extensions": ["do-not-run"]})
    put(source / "sessions/private.json", {"ignored": True})
    cli_state.seed_pi(target, env)
    assert env["PI_CODING_AGENT_DIR"] == str(target)
    assert cli_state.read_object(target / "auth.json") == auth
    assert cli_state.read_object(target / "models.json") == models
    assert cli_state.read_object(target / "settings.json") == {"defaultProvider": "fixture", "defaultModel": "test"}
    assert {p.name for p in target.iterdir()} == {"auth.json", "models.json", "settings.json"}
    assert cli_state.read_object(source / "auth.json") == auth


@pytest.mark.parametrize("name", ["claude", "pi"])
@pytest.mark.parametrize("sandbox,override", [(False, False), (True, False), (True, True)])
async def test_state_helper_only_with_windows_sandbox(tmp_path, monkeypatch, name, sandbox, override):
    path = tmp_path / "ticket.json"
    path.write_text(ticket().model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(external, "resolve", lambda argv: list(argv))
    run = AsyncMock(return_value=DeliveredReport(summary="fixture"))
    monkeypatch.setattr(external, "run_cli", run)
    env = {"LAVENDER_EXTERNAL_SANDBOX": str(int(sandbox))}
    custom = ["custom.exe", "fixture"]
    if override:
        env["LAVENDER_EXTERNAL_CLIS"] = json.dumps({name: custom})
    await external.external_main([name, str(path)], write=lambda _: None, env=env)
    argv = run.call_args.args[0]
    wrapped = sandbox and os.name == "nt"
    assert any(arg.endswith("cli_state.py") for arg in argv) == wrapped
    assert ("acceptEdits" in argv) == (wrapped and name == "claude" and not override)
    if wrapped:
        assert argv[:2] == [sys.executable, "-I"] and argv[3] == name
    if override:
        assert argv[-len(custom):] == custom


@pytest.mark.parametrize("name", ["claude", "pi"])
def test_seed_failure_is_private_and_does_not_launch(tmp_path, monkeypatch, capsys, name):
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "settings.json").write_text('{"secret": "fixture-sensitive-value" invalid}')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(f"LAVENDER_{name.upper()}_SEED_HOME", str(seed))
    monkeypatch.setattr(sys, "argv", ["cli_state.py", name, "unused.exe"])
    launch = Mock()
    monkeypatch.setattr(cli_state.subprocess, "call", launch)
    assert cli_state.main() == 1
    launch.assert_not_called()
    output = capsys.readouterr()
    assert not output.out and "cannot seed task-local" in output.err
    assert "fixture-sensitive-value" not in output.err
    assert cleanup_cli_state(tmp_path)


@pytest.mark.parametrize("name", ["claude", "pi"])
@pytest.mark.parametrize("exit_code", [0, 7])
@pytest.mark.skipif(os.name != "nt", reason="Windows Low IL state helper")
async def test_cli_seed_copy_and_cleanup_inside_sandbox(tmp_path, monkeypatch, name, exit_code):
    seed, task = tmp_path / "seed", tmp_path / "tasks/task"
    task.mkdir(parents=True)
    auth_file, variable = (".credentials.json", "CLAUDE_CONFIG_DIR") if name == "claude" else ("auth.json", "PI_CODING_AGENT_DIR")
    put(seed / auth_file, {"claudeAiOauth": {"accessToken": "fixture"}} if name == "claude" else
        {"fixture": {"type": "api_key", "key": "fixture"}})
    original = (seed / auth_file).read_bytes()
    monkeypatch.setenv(f"LAVENDER_{name.upper()}_SEED_HOME", str(seed))
    monkeypatch.chdir(task)
    stub = tmp_path / "stub.py"
    stub.write_text(
        "import os,pathlib,sys\nsys.stdin.read()\n"
        f"state=pathlib.Path(os.environ[{variable!r}])\n"
        f"assert state == pathlib.Path.cwd()/'.lavender-cli-tmp'/{name!r}\n"
        f"assert (state/{auth_file!r}).is_file()\n"
        "(state/'local-state').write_text('working')\n"
        f"try: pathlib.Path({str(seed / auth_file)!r}).write_text('changed')\n"
        "except PermissionError: pass\n"
        "else: raise AssertionError('seed writable')\n"
        "pathlib.Path('hello.txt').write_text('hi')\n"
        f"sys.exit({exit_code})\n", encoding="utf-8")
    path = tmp_path / "ticket.json"
    path.write_text(ticket().model_dump_json(), encoding="utf-8")
    report = await asyncio.wait_for(external.external_main([name, str(path)], write=lambda _: None, env={
        "LAVENDER_EXTERNAL_SANDBOX": "1", "LAVENDER_TASKS_ROOT": str(task.parent),
        "LAVENDER_EXTERNAL_CLIS": json.dumps({name: [sys.executable, "-I", str(stub)]}),
    }), 30)
    assert report.status == ("delivered" if exit_code == 0 else "failed"), report
    assert (task / "hello.txt").read_bytes() == b"hi"
    assert not (task / ".lavender-cli-tmp").exists()
    assert (seed / auth_file).read_bytes() == original
