"""External event sources (TASK-28 D).

Only RSS is implemented (parse + injectable poll). GitHub notifications and
email are protocol-level stubs waiting on their connectors.
"""

from .base import Source
from .rss import Fetch, parse_feed, poll

__all__ = ["Fetch", "Source", "parse_feed", "poll"]
