"""Scraper drivers. Importing this package never imports Playwright."""

from .base import BaseScraper, Event, ScrapeError, SourceRunResult, run_sources
from .claude_browser import ClaudeBrowserDriver
from .playwright_js import PlaywrightJsDriver

__all__ = [
    "BaseScraper", "ClaudeBrowserDriver", "Event", "PlaywrightJsDriver", "ScrapeError",
    "SourceRunResult", "run_sources",
]
