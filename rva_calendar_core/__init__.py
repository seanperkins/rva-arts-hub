"""Shared calendar core for the RVA indie arts calendars.

Stdlib only. Playwright is imported lazily by the JS extractor driver.
"""

from .ics import FeedSpec, assign_canonical_uids, render_feeds, render_ics
from .merge import dance_merge, replace_dedup, tentative_promote
from .pipeline import VerticalConfig, clear_cache, merge_snapshots, render_outputs, run_pipeline
from .rss import render_rss
from .schema import (
    PROFILES, is_safe_http_url, is_tentative, normalize_event, normalize_venue_key,
    occurrence_discriminator, resolve_effective_window,
)
from .validate import ValidationResult, build_source_allowed_domains, validate_events

__version__ = "0.1.0"

__all__ = [
    "PROFILES", "FeedSpec", "ValidationResult", "VerticalConfig", "assign_canonical_uids",
    "build_source_allowed_domains", "clear_cache", "dance_merge", "is_safe_http_url", "is_tentative",
    "merge_snapshots", "normalize_event", "normalize_venue_key", "occurrence_discriminator",
    "render_feeds", "render_ics", "render_outputs", "render_rss", "replace_dedup",
    "resolve_effective_window", "run_pipeline", "tentative_promote", "validate_events",
]
