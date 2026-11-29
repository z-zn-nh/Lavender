"""Small output scrubber for obvious credentials; not a general DLP boundary."""

import json
import re

SECRET_KEY = re.compile(r"(?:access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|"
                        r"token|api[_-]?key|secret|password|authorization|cookie|OPENAI_API_KEY)", re.I)
ASSIGNMENT = re.compile(
    rf"(?<![\w-])(?P<prefix>[\"']?{SECRET_KEY.pattern}[\"']?\s*[:=]\s*)"
    # Quoted values include spaces/punctuation until the matching quote or EOF.
    r'''(?P<value>(?P<escaped_open>\\(?P<escaped_quote>["']))[\s\S]*?'''
    r'''(?:(?P<escaped_close>\\?(?P=escaped_quote))|$)|"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)|'''
    r"(?:(?:Bearer|Basic)[ \t]+)?(?:\[REDACTED\]|[^\s\"',;}\]]+))", re.I)
BEARER = re.compile(r"(?i)\bBearer[ \t]+(?!\[REDACTED\])[^\s\"'\\,;}\]]+")
KEY = re.compile(r"(?<![\w/\\.-])sk-[A-Za-z0-9_-]{16,}(?![\w.-])")
TEXT_FIELDS = frozenset({"message", "summary", "question", "reason"})


def redact(text: str) -> str:
    def hide_assignment(match):
        value = match["value"]
        hidden = "[REDACTED]"
        if match["escaped_open"]:
            hidden = match["escaped_open"] + hidden + (match["escaped_close"] or "")
        elif value[0] in "\"'":
            # Preserve quotes (including an unfinished quoted value) and consume
            # escaped quotes/spaces so no suffix of the credential survives.
            hidden = value[0] + hidden + (value[0] if len(value) > 1 and value[-1] == value[0] else "")
        return match["prefix"] + hidden

    text = ASSIGNMENT.sub(hide_assignment, text)
    text = BEARER.sub("Bearer [REDACTED]", text)
    return KEY.sub("[REDACTED]", text)


def redact_summary(text: str, limit: int = 200) -> str:
    """Compact a ledger or prompt preview without truncating credentials before scrubbing them."""
    limit = max(1, limit)
    clean = " ".join(redact(text).split())
    return clean if len(clean) <= limit else clean[:limit - 1].rstrip() + "…"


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
        # Credential keys are sensitive in logs AND protocol payloads. Other
        # values remain data unless explicitly designated as free text.
        return prefix + json.dumps(_log_values(value), ensure_ascii=False)
    except (ValueError, TypeError):
        return redact(text)


def redact_output(text: str) -> str:
    return "".join(redact_line(line.rstrip("\r\n")) + ("\n" if line.endswith("\n") else "")
                   for line in text.splitlines(keepends=True))
