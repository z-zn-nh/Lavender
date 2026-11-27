import json
import subprocess
import sys

import pytest


@pytest.mark.parametrize("module", ["external", "pi_rpc"])
def test_adapter_starts_in_fresh_interpreter(tmp_path, module):
    completed = subprocess.run(
        [sys.executable, "-B", "-I", "-X", "utf8", "-m", f"lavender.worker.{module}"],
        cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=20,
    )
    assert completed.returncode == 1, completed.stderr
    report = json.loads(completed.stdout)
    assert report["type"] == "report"
    assert report["status"] == "failed"
    assert "usage:" in report["reason"]
