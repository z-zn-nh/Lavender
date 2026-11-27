"""Build a Windows release from a clean committed checkout without launching Lavender."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "client"
TARGET = "x86_64-pc-windows-msvc"


def check_checkout() -> str:
    commit = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT,
                                     encoding="ascii").strip()
    subprocess.run(["git", "diff", "--quiet", "--ignore-cr-at-eol", commit, "--"], cwd=ROOT, check=True)
    return commit


def build() -> Path:
    if os.name != "nt":
        raise ValueError("Windows is required for the desktop release")
    try:
        commit = check_checkout()
    except subprocess.CalledProcessError as exc:
        raise ValueError("Release requires a clean tracked checkout (including the index)") from exc
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    pnpm = shutil.which("pnpm.cmd")
    if not python.is_file() or pnpm is None or not (CLIENT / "node_modules" / ".bin" / "tauri.CMD").is_file():
        raise ValueError("Install the locked Python and client dependencies, pnpm, and the Windows Rust/Tauri toolchain")

    output = Path(tempfile.mkdtemp(prefix=f".release-{commit[:8]}-", dir=ROOT))
    print(f"Building {commit} in {output}", flush=True)
    scratch = output / "tmp"
    scratch.mkdir()
    cargo_target = output / "cargo"
    dist = output / "dist"
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("LAVENDER_")}
    env.update(TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch), CARGO_TARGET_DIR=str(cargo_target),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")

    def run(*argv: str, cwd: Path) -> None:
        subprocess.run(argv, cwd=cwd, env=env, check=True)

    run(str(python), "-B", "-m", "pytest", "-q", "-o", f"cache_dir={output / 'pytest-cache'}",
        f"--basetemp={output / 'pytest'}", cwd=ROOT)
    run(pnpm, "test", cwd=CLIENT)
    run(pnpm, "exec", "tsc", "--noEmit", cwd=CLIENT)
    # Equivalent to the Vite half of `pnpm build`, but never replaces client/dist.
    run(pnpm, "exec", "vite", "build", "--outDir", str(dist), cwd=CLIENT)
    override = output / "tauri.release.json"
    override.write_text(json.dumps({"build": {"frontendDist": str(dist), "beforeBuildCommand": ""}}),
                        encoding="utf-8")
    run(pnpm, "exec", "tauri", "build", "--ci", "--target", TARGET, "--bundles", "nsis",
        "--config", str(override), "--", "--locked", cwd=CLIENT)

    if check_checkout() != commit:
        raise ValueError("Checkout changed during the build; discard these outputs")
    version = json.loads((CLIENT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))["version"]
    release = cargo_target / TARGET / "release"
    executable = release / "client.exe"
    installer, = (release / "bundle" / "nsis").glob(f"*_{version}_x64-setup.exe")
    metadata = {"commit": commit, "version": version, "target": TARGET, "artifacts": {}}
    for path in (executable, installer):
        with path.open("rb") as artifact:
            if artifact.read(2) != b"MZ":
                raise ValueError(f"Invalid Windows artifact: {path}")
            artifact.seek(0)
            metadata["artifacts"][path.relative_to(output).as_posix()] = hashlib.file_digest(artifact, "sha256").hexdigest()
    manifest = output / "release.json"
    manifest.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    try:
        print(build())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Release stopped: {exc}") from None
