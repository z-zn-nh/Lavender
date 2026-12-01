import json

import pytest

from lavender.models import Budget, Ticket
from lavender.models.common import Permissions
from lavender.worker import pi_rpc
from lavender.worker.pi_thread_auth import PiThreadAuthError, validate_api_key_route


@pytest.mark.parametrize("provider", ["anthropic", "openai", "openai-codex"])
async def test_subscription_oauth_is_rejected_before_pi_launch(tmp_path, monkeypatch, provider):
    workspace, agent = tmp_path / "workspace", tmp_path / "agent"
    workspace.mkdir()
    agent.mkdir()
    source = agent / "auth.json"
    data = json.dumps({provider: {"type": "oauth", "access": "fixture-secret"}})
    source.write_text(data, encoding="utf-8")
    (agent / "settings.json").write_text(json.dumps({"defaultProvider": provider}), encoding="utf-8")
    ticket = Ticket(goal="reply", verify=[], budget=Budget(), permissions=Permissions(), context={
        "pi_thread_role": "reviewer", "pi_thread_cwd": str(workspace.resolve()),
    })
    path = tmp_path / "ticket.json"
    path.write_text(ticket.model_dump_json(), encoding="utf-8")
    monkeypatch.chdir(workspace)

    async def forbidden(*args, **kwargs):
        pytest.fail("subscription OAuth must not launch Pi")

    monkeypatch.setattr(pi_rpc, "_run", forbidden)
    result = await pi_rpc.pi_rpc_main([str(path)], env={"PI_CODING_AGENT_DIR": str(agent)}, write=lambda _: None)
    assert result.status == "failed" and not result.retryable
    assert "subscription OAuth" in result.reason and "fixture-secret" not in result.reason
    assert source.read_text(encoding="utf-8") == data


def test_api_key_can_be_explicit_but_is_not_loaded_from_pi_login(tmp_path):
    (tmp_path / "auth.json").write_text('{"anthropic":{"type":"api_key","key":"fixture"}}', encoding="utf-8")
    with pytest.raises(PiThreadAuthError, match="explicitly configured API key"):
        validate_api_key_route(tmp_path, {}, "anthropic", "")
    assert validate_api_key_route(tmp_path, {"ANTHROPIC_API_KEY": "fixture"}, "anthropic", "") == "anthropic"
    with pytest.raises(PiThreadAuthError, match="explicitly configured API key"):
        validate_api_key_route(tmp_path, {"ANTHROPIC_API_KEY": "sk-ant-oat-fixture"}, "anthropic", "")
