"""Small output scrubber for obvious credentials; not a general DLP boundary."""

import json
import re

SECRET_KEY = re.compile(r"(?:access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|"
                        r"api[_-]?key|authorization|OPENAI_API_KEY)", re.I)
ASSIGNMENT = re.compile(
    r"(?i)(\b(?:access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|"
    r"api[_-]?key|OPENAI_API_KEY)[\"']?\s*[:=]\s*[\"']?)([^\s\"',;}]+)")
BEARER = re.compile(r"(?i)\bBearer[ \t]+(?!\[REDACTED\])[^\s\"'\\,;}\]]+")
KEY = re.compile(r"\bsk-[A-Za-z0-9_-]+")


def redact(text: str) -> str:
    text = ASSIGNMENT.sub(r"\1[REDACTED]", text)
    text = BEARER.sub("Bearer [REDACTED]", text)
    return KEY.sub("[REDACTED]", text)


def _values(value):
    if isinstance(value, dict):
        return {key: "[REDACTED]" if SECRET_KEY.fullmatch(key) else _values(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_values(item) for item in value]
    return redact(value) if isinstance(value, str) else value


def redact_line(text: str) -> str:
    prefix = "LAVENDER_REPORT " if text.startswith("LAVENDER_REPORT ") else ""
    try:
        return prefix + json.dumps(_values(json.loads(text[len(prefix):])), ensure_ascii=False)
    except (ValueError, TypeError):
        return redact(text)


def redact_output(text: str) -> str:
    return "".join(redact_line(line.rstrip("\r\n")) + ("\n" if line.endswith("\n") else "")
                   for line in text.splitlines(keepends=True))
