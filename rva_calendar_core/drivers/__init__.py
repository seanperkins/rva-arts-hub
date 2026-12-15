"""Scraper drivers. Importing this package never imports Playwright."""

from .base import BaseScraper, Event, ScrapeError, SourceRunResult, run_sources
from .claude_browser import ClaudeBrowserDriver
from .feed_json import FeedJsonDriver
from .playwright_js import PlaywrightJsDriver

__all__ = [
    "BaseScraper", "ClaudeBrowserDriver", "Event", "FeedJsonDriver", "PlaywrightJsDriver", "ScrapeError",
    "SourceRunResult", "run_sources",
]
