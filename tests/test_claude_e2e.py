"""One real Claude run; opt in with LAVENDER_E2E_CLAUDE=1. See docs/TASK-10.md."""

import os

import pytest

from cli_e2e import real_cli_smoke


@pytest.mark.skipif(os.environ.get("LAVENDER_E2E_CLAUDE") != "1",
                    reason="set LAVENDER_E2E_CLAUDE=1 for one paid real Claude run")
async def test_real_claude_task_under_sandbox(monkeypatch):
    await real_cli_smoke("claude", monkeypatch)
