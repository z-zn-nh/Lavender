"""Seed Claude/pi inside the Windows Low IL Job, invoked by absolute path with -I.

Only auth and model/provider configuration belongs here. Cleanup is owned by the
adapter/core after the entire process tree drains, just as for codex_state.py.
See docs/TASK-10.md for the version-specific source paths and copied fields.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


CLAUDE_ENV = {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL", "CLAUDE_CODE_OAUTH_TOKEN",
}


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


def seed_claude(target: Path, environment: dict[str, str]) -> None:
    configured = environment.get("LAVENDER_CLAUDE_SEED_HOME") or environment.get("CLAUDE_CONFIG_DIR")
    source = Path(configured) if configured else Path.home() / ".claude"
    # 2.1.81 prefers the legacy .config.json. Otherwise its main config is
    # inside CLAUDE_CONFIG_DIR, or directly in the home directory by default.
    suffix = "-custom-oauth" if environment.get("CLAUDE_CODE_CUSTOM_OAUTH_URL") else ""
    config_name = f".claude{suffix}.json"
    config = source / ".config.json"
    if not config.exists():
        config = (source if configured else Path.home()) / config_name
    account = read_object(config)
    write_object(target / config_name, {key: account[key] for key in (
        "primaryApiKey", "oauthAccount", "customApiKeyResponses",
    ) if key in account})
    credentials = read_object(source / ".credentials.json")
    write_object(target / ".credentials.json", {key: credentials[key] for key in (
        "claudeAiOauth",
    ) if key in credentials})
    settings = read_object(source / "settings.json")
    env = settings.get("env", {})
    if not isinstance(env, dict):
        raise ValueError("expected an env object")
    selected = {key: settings[key] for key in ("model",) if key in settings}
    selected["env"] = {key: value for key, value in env.items() if key in CLAUDE_ENV}
    write_object(target / "settings.json", selected)
    environment["CLAUDE_CONFIG_DIR"] = str(target)
    environment["CLAUDE_CODE_TMPDIR"] = str(target.parent)


def seed_pi(target: Path, environment: dict[str, str]) -> None:
    source = Path(environment.get("LAVENDER_PI_SEED_HOME")
                  or environment.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent").expanduser()
    # Auth is keyed by provider; models.json contains custom provider definitions.
    # Copy data only, never the packages/extensions/sessions from the agent dir.
    for name in ("auth.json", "models.json"):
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
    if len(args) < 2 or args[0] not in {"claude", "pi"}:
        return 1
    name, *argv = args
    batch = argv[0].lower().endswith((".cmd", ".bat"))
    if batch and any(any(ch in arg for ch in '&|<>^%!"\r\n') for arg in argv):
        print("Lavender: unsafe CLI batch argument", file=sys.stderr)
        return 1
    environment = dict(os.environ)
    target = Path.cwd() / ".lavender-cli-tmp" / name
    try:
        target.mkdir(parents=True, exist_ok=True)
        (seed_claude if name == "claude" else seed_pi)(target, environment)
    except (OSError, ValueError, TypeError):
        # JSON/parser errors may contain credentials. Never echo their content.
        print(f"Lavender: cannot seed task-local {name} config/auth; check seed access and format",
              file=sys.stderr)
        return 1
    try:
        if batch:
            command = " ".join('"' + arg + '"' for arg in argv)
            return subprocess.call(command, shell=True, env=environment)
        return subprocess.call(argv, env=environment)
    except OSError:
        print(f"Lavender: cannot launch {name}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
