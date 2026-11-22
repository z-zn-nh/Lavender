"""Conservative plain-text formatting for chat, never for tools or memory."""

import re
from zoneinfo import ZoneInfo

from lavender.constants import USAGE_TIMEZONE
from lavender.model.budget import BudgetBlocked
from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused


_LITERAL_REQUEST = re.compile(
    r"原样|逐字|源码|代码|脚本|命令|正则|markdown|"
    r"\b(?:code|script|command|regex|regexp|verbatim|literal|source)\b",
    re.IGNORECASE,
)
_INLINE = re.compile(r"(?<!`)`([^`\r\n]{1,80})`(?!`)")
_BOLD = re.compile(r"(?<![A-Za-z0-9_*])\*\*(\S(?:[^*\r\n]*?\S)?)\*\*(?![A-Za-z0-9_*])")
_MARKUP = re.compile(_INLINE.pattern + "|" + _BOLD.pattern)
_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?$")
_BULLET = re.compile(r"^ {0,3}(?:[-+*]|\d+[.)])[ \t]+(?=[^\W\d_]|\*\*|`)")


def plain_reply(text: str, user_text: str = "") -> str:
    """Strip clear prose markup; preserve requested literals and code contents.

    Literal/code requests deliberately pass through: a guess about formatting
    must not change source, shell syntax, or text the user wants reproduced.
    Fenced and indented code is protected even in ordinary conversation.
    """
    if _LITERAL_REQUEST.search(user_text):
        return text
    lines = []
    fence = None
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        marker = re.fullmatch(r" {0,3}(`{3,}|~{3,})([A-Za-z0-9_.+#-]*)[ \t]*", body)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            else:
                lines.append(line)
            continue
        if marker:
            fence = marker[1]
            continue
        if body.startswith(("    ", "\t")):
            lines.append(line)
            continue
        body = _HEADING.sub(r"\1", body)
        body = _BULLET.sub("", body)
        # Match the outer wrapper first; keep literal ** inside inline code.
        body = _MARKUP.sub(lambda match: match[1] if match[1] is not None
                           else _INLINE.sub(r"\1", match[2]), body)
        lines.append(body + ending)
    return "".join(lines)


_RESET_SPAN_RE = re.compile(
    r"(?:resets?|reset(?:\s+after)?|try\s+again)\s+(?:in|after)\s+((?:\d+\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m)(?![A-Za-z])\s*)+)",
    re.IGNORECASE,
)


def _format_reset_duration(raw: str) -> str | None:
    match = _RESET_SPAN_RE.search(raw)
    if not match:
        return None
    span = match.group(1)
    days = re.search(r"(\d+)\s*(?:days?|d)(?![A-Za-z])", span, re.IGNORECASE)
    hours = re.search(r"(\d+)\s*(?:hours?|hrs?|h)(?![A-Za-z])", span, re.IGNORECASE)
    minutes = re.search(r"(\d+)\s*(?:minutes?|mins?|m)(?![A-Za-z])", span, re.IGNORECASE)
    parts: list[str] = []
    if days:
        parts.append(f"{int(days.group(1))} 天")
    if hours:
        parts.append(f"{int(hours.group(1))} 小时")
    if minutes and not days:
        parts.append(f"{int(minutes.group(1))} 分钟")
    if not parts:
        return None
    return f"约 {' '.join(parts)}后恢复"


def format_router_error(exc: BaseException) -> str:
    """Surface local admission decisions separately from real supplier failures."""
    if isinstance(exc, BudgetBlocked):
        if exc.reset_at is not None:
            reset = exc.reset_at.astimezone(ZoneInfo(USAGE_TIMEZONE))
            return f"已达到美元用量上限，本次没有发送模型请求。额度将在 {reset:%m 月 %d 日 %H:%M}（北京时间）重置。"
        return "已启用美元用量上限，但无法核实本次费用上界，因此没有发送模型请求。"
    if isinstance(exc, ProviderWaitCancelled):
        return "已取消这次模型排队，没有发送排队中的请求。"
    if isinstance(exc, TaskUsagePaused):
        return "这项任务因用量异常已暂停，请在用量卡片上选择继续或停止。"
    raw = str(exc)
    status = getattr(exc, "status", None)
    is_429 = status == 429 or str(status) == "429" or re.search(r"\b429\b", raw) is not None
    lower = raw.lower()
    has_cap = "inference_cap_error" in lower
    has_quota_word = any(word in lower for word in ("limit", "quota")) or "额度" in raw
    if (is_429 and (has_cap or has_quota_word)) or has_cap:
        reset_hint = _format_reset_duration(raw)
        if reset_hint:
            return f"当前模型额度已用完，{reset_hint}。"
        return "当前模型额度已用完，请稍后再试。"
    return "刚才出了点问题，这次没处理完。你可以稍后再试。"


def chat_text(user_text: str, chinese: str, english: str) -> str:
    """Localize deterministic fallbacks without another model request."""
    return chinese if re.search(r"[\u3400-\u9fff]", user_text) else english
