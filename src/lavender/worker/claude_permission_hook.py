"""Claude Code PreToolUse hook that routes file approval to Lavender Core."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import time
from uuid import uuid4

MAX_FRAME = 64 * 1024


def _reply(decision: str, *, message: str | None = None, path: str | None = None) -> None:
    output = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision}}
    if message:
        output["hookSpecificOutput"]["permissionDecisionReason"] = message
    if path:
        output["hookSpecificOutput"]["updatedInput"] = {"file_path": path}
    sys.stdout.write(json.dumps(output) + "\n")
    sys.stdout.flush()


def run(root: Path, *, stdin=None) -> int:
    stdin = sys.stdin if stdin is None else stdin
    try:
        raw = stdin.readline(MAX_FRAME + 1)
        if len(raw) > MAX_FRAME:
            _reply("deny", message="Oversized permission request")
            return 0
        event = json.loads(raw)
        if (not isinstance(event, dict) or event.get("hook_event_name") != "PreToolUse"
                or event.get("tool_name") != "Read"):
            _reply("deny", message="Only file reads in the registered folder can be approved")
            return 0
        tool_input = event.get("tool_input")
        file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
        candidate = Path(file_path) if isinstance(file_path, str) else None
        if candidate is None or not candidate.is_absolute():
            _reply("deny", message="Invalid read path")
            return 0
        token = uuid4().hex
        inbox, outbox = root / "inbox", root / "outbox"
        request = inbox / f"{token}.json"
        response = outbox / f"{token}.json"
        temp = request.with_name(f".{request.name}.{uuid4().hex}.tmp")
        temp.write_text(json.dumps({"token": token, "file_path": str(candidate),
                                    "session_id": event.get("session_id")}, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, request)
        deadline = time.monotonic() + 590
        while time.monotonic() < deadline:
            try:
                info = response.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FRAME:
                    _reply("deny", message="Invalid Core approval response")
                    return 0
                decision = json.loads(response.read_text(encoding="utf-8"))
                response.unlink(missing_ok=True)
                if not isinstance(decision, dict) or decision.get("behavior") not in {"allow", "deny"}:
                    _reply("deny", message="Invalid Core approval response")
                    return 0
                if decision["behavior"] != "allow":
                    _reply("deny", message=str(decision.get("message") or "Denied by user"))
                else:
                    updated = decision.get("updatedInput")
                    path = updated.get("file_path") if isinstance(updated, dict) else None
                    if not isinstance(path, str) or not Path(path).is_absolute():
                        _reply("deny", message="Invalid Core-approved path")
                    else:
                        _reply("allow", path=path)
                return 0
            except FileNotFoundError:
                time.sleep(0.05)
            except (OSError, UnicodeError, ValueError):
                _reply("deny", message="Invalid Core approval response")
                return 0
        _reply("deny", message="Approval timed out")
    except Exception:
        _reply("deny", message="Invalid permission request")
    return 0


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    sys.stdin.reconfigure(encoding="utf-8")
    return run(Path(sys.argv[1]))


if __name__ == "__main__":
    raise SystemExit(main())
