"""Small output scrubber for obvious credentials; not a general DLP boundary."""

import json
import re

SECRET_KEY = re.compile(r"(?:access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|"
                        r"api[_-]?key|authorization|OPENAI_API_KEY)", re.I)
ASSIGNMENT = re.compile(
    r"(?i)(\b(?:access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|"
    r"api[_-]?key|OPENAI_API_KEY)[\"']?\s*[:=]\s*[\"']?)([^\s\"',;}]+)")
BEARER = re.compile(r"(?i)\bBearer[ \t]+(?!\[REDACTED\])[^\s\"'\\,;}\]]+")
KEY = re.compile(r"(?<![\w/\\.-])sk-[A-Za-z0-9_-]{16,}(?![\w.-])")
TEXT_FIELDS = frozenset({"message", "summary", "question", "reason"})


def redact(text: str) -> str:
    text = ASSIGNMENT.sub(r"\1[REDACTED]", text)
    text = BEARER.sub("Bearer [REDACTED]", text)
    return KEY.sub("[REDACTED]", text)


def _log_values(value):
    if isinstance(value, dict):
        return {key: "[REDACTED]" if SECRET_KEY.fullmatch(key)
                else redact(item) if key in TEXT_FIELDS and isinstance(item, str) else _log_values(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_log_values(item) for item in value]
    return value


def redact_line(text: str) -> str:
    prefix = "LAVENDER_REPORT " if text.startswith("LAVENDER_REPORT ") else ""
    try:
        value = json.loads(text[len(prefix):])
        if isinstance(value, dict) and (prefix or value.get("type") in {"progress", "report", "usage", "side_effect"}):
            # Protocol identifiers, paths, usage, and opaque details are data.
            # Only designated free-text fields may be scrubbed.
            value = {key: redact(item) if key in TEXT_FIELDS and isinstance(item, str) else item
                     for key, item in value.items()}
        else:
            value = _log_values(value)
        return prefix + json.dumps(value, ensure_ascii=False)
    except (ValueError, TypeError):
        return redact(text)


def redact_output(text: str) -> str:
    return "".join(redact_line(line.rstrip("\r\n")) + ("\n" if line.endswith("\n") else "")
                   for line in text.splitlines(keepends=True))
