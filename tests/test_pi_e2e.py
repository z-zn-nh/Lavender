"""One real pi run; opt in with LAVENDER_E2E_PI=1. See docs/TASK-10.md."""

import os

import pytest

from cli_e2e import real_cli_smoke


@pytest.mark.skipif(os.environ.get("LAVENDER_E2E_PI") != "1",
                    reason="set LAVENDER_E2E_PI=1 for one paid real pi run")
async def test_real_pi_task_under_sandbox(monkeypatch):
    await real_cli_smoke("pi", monkeypatch)
