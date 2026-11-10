"""Conservative plain-text formatting for chat, never for tools or memory."""

import re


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


def chat_text(user_text: str, chinese: str, english: str) -> str:
    """Localize deterministic fallbacks without another model request."""
    return chinese if re.search(r"[\u3400-\u9fff]", user_text) else english
