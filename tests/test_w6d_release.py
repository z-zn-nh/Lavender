import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess

import pytest


@pytest.fixture
def release(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("release packaging targets Windows")
    source = Path(__file__).resolve().parents[1] / "scripts" / "build_windows_release.py"
    spec = importlib.util.spec_from_file_location("release", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "CLIENT", tmp_path / "client")
    monkeypatch.setattr(module, "check_checkout", lambda: "12345678" * 5)
    monkeypatch.setattr(module.shutil, "which", lambda name: "pnpm.cmd")
    (tmp_path / "client" / "src-tauri").mkdir(parents=True)
    (tmp_path / "client" / "src-tauri" / "tauri.conf.json").write_text('{"version":"0.1.0"}', encoding="ascii")
    for stub in (tmp_path / ".venv" / "Scripts" / "python.exe",
                 tmp_path / "client" / "node_modules" / ".bin" / "tauri.CMD"):
        stub.parent.mkdir(parents=True)
        stub.touch()
    return module


def test_red_release_gate_does_not_build(release, monkeypatch):
    def fail(argv, **kwargs):
        assert "pytest" in argv
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(release.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        release.build()
    assert not list(release.ROOT.glob(".release-*/release.json"))
    assert not list(release.ROOT.glob(".release-*/cargo"))


def test_release_isolated_outputs_and_manifest(release, monkeypatch):
    order = []

    def simulate(argv, *, env, **kwargs):
        assert "LAVENDER_E2E_PI" not in env
        if "tauri" in argv:
            ordering = Path(argv[argv.index("--config") + 1])
            config = json.loads(ordering.read_text(encoding="utf-8"))
            output = Path(env["CARGO_TARGET_DIR"]).parent
            assert config["build"] == {"frontendDist": str(output / "dist"), "beforeBuildCommand": ""}
            target = output / "cargo" / release.TARGET / "release"
            bundle = target / "bundle" / "nsis"
            bundle.mkdir(parents=True)
            (target / "client.exe").write_bytes(b"MZ-exe")
            (bundle / "Lavender_0.1.0_x64-setup.exe").write_bytes(b"MZ-installer")
        order.append(next(name for name in ("pytest", "test", "tsc", "vite", "tauri") if name in argv))

    monkeypatch.setenv("LAVENDER_E2E_PI", "1")
    monkeypatch.setattr(release.subprocess, "run", simulate)
    manifest = release.build()
    assert order == ["pytest", "test", "tsc", "vite", "tauri"]
    assert manifest.parent.parent == release.ROOT
    info = json.loads(manifest.read_text(encoding="utf-8"))
    assert info["commit"] == "12345678" * 5 and info["version"] == "0.1.0"
    assert sorted(info["artifacts"].values()) == sorted(hashlib.sha256(blob).hexdigest()
                                                       for blob in (b"MZ-exe", b"MZ-installer"))
