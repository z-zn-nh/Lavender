"""External event sources. The scheduler drives RSS, GitHub, local directory and mail polls."""

from .base import Source
from .rss import Fetch, parse_feed, poll

__all__ = ["Fetch", "Source", "parse_feed", "poll"]
