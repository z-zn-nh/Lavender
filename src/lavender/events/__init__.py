"""TASK-28 D: event pipeline — dedupe, rules, flash judge, then act.

External text (RSS, mail, GitHub) is always untrusted data, never
instructions. Code rules run first; the Flash model only judges events that
passed the rules. Nothing polls in the background: RSS polling is triggered
manually via ``POST /sources/rss/poll``.
"""

from .judge import FlashJudge, Judge, PassJudge, judge_from_env, parse_verdict
from .models import SourceEvent, SourceEventRecord
from .pipeline import ingest
from .rules import match

__all__ = [
    "FlashJudge", "Judge", "PassJudge", "SourceEvent", "SourceEventRecord",
    "ingest", "judge_from_env", "match", "parse_verdict",
]
