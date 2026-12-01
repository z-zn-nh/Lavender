"""Seed Pi configuration for sandboxed generic CLI tasks."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def write_object(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def seed_pi(target: Path, environment: dict[str, str]) -> None:
    source = Path(environment.get("LAVENDER_PI_SEED_HOME")
                  or environment.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent").expanduser()
    if not source.is_absolute() or source.resolve().is_relative_to(Path.cwd().resolve()):
        raise ValueError("Pi seed directory must be absolute and outside the task workspace")
    target.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(source / "auth.json", target / "auth.json")
    except FileNotFoundError:
        (target / "auth.json").unlink(missing_ok=True)
    for name in ("models.json",):
        try:
            shutil.copyfile(source / name, target / name)
        except FileNotFoundError:
            if (source / name).exists():
                raise
            (target / name).unlink(missing_ok=True)
    settings = read_object(source / "settings.json")
    write_object(target / "settings.json", {key: settings[key] for key in (
        "defaultProvider", "defaultModel", "defaultThinkingLevel",
    ) if key in settings})
    environment["PI_CODING_AGENT_DIR"] = str(target)


def main() -> int:
    args = sys.argv[1:]
    if len(args) < 2 or args[0] != "pi":
        return 1
    _, *argv = args
    batch = argv[0].lower().endswith((".cmd", ".bat"))
    if batch and any(any(ch in arg for ch in '&|<>^%!"\r\n') for arg in argv):
        print("Lavender: unsafe CLI batch argument", file=sys.stderr)
        return 1
    environment = dict(os.environ)
    target = Path.cwd() / ".lavender-cli-tmp" / "pi"
    try:
        seed_pi(target, environment)
    except (OSError, ValueError, TypeError):
        print("Lavender: cannot seed task-local Pi configuration; check seed access and format", file=sys.stderr)
        return 1
    try:
        if batch:
            command = " ".join('"' + arg + '"' for arg in argv)
            return subprocess.call(command, shell=True, env=environment)
        return subprocess.call(argv, env=environment)
    except OSError:
        print("Lavender: cannot launch pi", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
