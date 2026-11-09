"""Prepare Codex state and launch it inside Lavender's Windows Low IL Job.

Invoked by absolute path with python -I. No Lavender imports or cwd imports.
Only config.toml and auth.json are seeded; never copy sessions, caches or skills.
"""

import os
from pathlib import Path
import shutil
import runpy
import subprocess
import sys


def _run() -> int:
    source = Path(os.environ.get("LAVENDER_CODEX_SEED_HOME")
                  or os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    target = Path.cwd() / ".lavender-cli-tmp" / "codex"
    try:
        target.mkdir(parents=True, exist_ok=True)
        for name in ("config.toml", "auth.json"):
            seed = source / name
            destination = target / name
            if seed.is_file():
                # Low IL applies to copies too: an external Medium target cannot
                # be modified through a task-controlled link. No ACL changes.
                shutil.copyfile(seed, destination)
            else:
                destination.unlink(missing_ok=True)
    except OSError:
        print("Lavender: cannot seed task-local Codex config/auth; check seed access", file=sys.stderr)
        return 1
    environment = {**os.environ, "CODEX_HOME": str(target)}
    argv = sys.argv[1:]
    if not argv:
        return 1
    if argv[0].lower().endswith((".cmd", ".bat")):
        if any(any(ch in arg for ch in '&|<>^%!"\r\n') for arg in argv):
            print("Lavender: unsafe Codex batch argument", file=sys.stderr)
            return 1
        command = " ".join('"' + arg + '"' for arg in argv)
        return subprocess.call(command, shell=True, env=environment)
    return subprocess.call(argv, env=environment)


def main() -> int:
    cleanup = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tasks" / "runtime_state.py"))[
        "cleanup_cli_state"]
    try:
        return _run()
    finally:
        cleanup(Path.cwd())


if __name__ == "__main__":
    raise SystemExit(main())
