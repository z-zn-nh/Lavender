"""Seed and launch Pi RPC inside Lavender's Windows Low-integrity Job.

Run by absolute path with python -I. No Lavender or workspace imports.
"""

import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys

AGENT_SUBDIR = Path(".lavender-cli-tmp") / "pi-agent"
SEED_FILES = ("settings.json", "models.json", "auth.json", "models-store.json")
SEED_FAILED = "Lavender: cannot seed task-local Pi RPC config/auth; check seed access"


def seed_agent(workspace: Path, environment: dict[str, str]) -> None:
    configured = environment.pop("LAVENDER_PI_SEED_HOME", None) or environment.get("PI_CODING_AGENT_DIR")
    source = Path(configured).expanduser() if configured else Path.home() / ".pi" / "agent"
    if not source.is_absolute() or source.resolve().is_relative_to(workspace):
        raise ValueError("Pi seed directory must be absolute and outside the task workspace")
    # The sandbox has already created and labeled the parent. Never reuse a
    # pre-existing agent dir or overwrite any pre-existing file inside it.
    agent = workspace / AGENT_SUBDIR
    agent.mkdir()
    for name in SEED_FILES:
        try:
            seed = (source / name).open("rb")
        except FileNotFoundError:
            continue
        with seed, (agent / name).open("xb") as destination:
            shutil.copyfileobj(seed, destination)
    environment["PI_CODING_AGENT_DIR"] = str(agent)


def main() -> int:
    mode, *argv = sys.argv[1:]
    environment = dict(os.environ)
    try:
        seed_agent(Path.cwd().resolve(), environment)
    except (OSError, ValueError, RuntimeError):
        # Never emit file contents or paths from a seed failure.
        print(SEED_FAILED, file=sys.stderr, flush=True)
        return 1
    try:
        code = subprocess.call(argv[0] if mode == "shell" else argv, shell=mode == "shell",
                               env=environment, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr)
    except OSError:
        print("Lavender: cannot launch Pi RPC", file=sys.stderr, flush=True)
        return 1
    # Python's SystemExit takes a signed C int. Preserve the full Win32 DWORD.
    return ctypes.c_int32(code).value


if __name__ == "__main__":
    raise SystemExit(main())
