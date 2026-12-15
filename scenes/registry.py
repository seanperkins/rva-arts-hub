"""Canonical scene metadata and native scraping configuration."""

from pathlib import Path

from rva_calendar_core.drivers.claude_browser import SCRAPE_PROMPT
from rva_calendar_core.ics import HUB_DOMAIN
from rva_calendar_core.pipeline import VerticalConfig
from rva_calendar_core.schema import Profile

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_URL = "https://rva-arts-hub.netlify.app/"

ALL_SCENES = (
    {"id": "burlesque", "label": "Burlesque", "short": "Burl", "kind": "vertical"},
    {"id": "dance", "label": "Social Dance", "short": "Dance", "kind": "vertical"},
    {"id": "figure-drawing", "label": "Figure Drawing", "short": "Draw", "kind": "vertical"},
    {"id": "film", "label": "Indie Film", "short": "Film", "kind": "native"},
    {"id": "comedy", "label": "Comedy & Improv", "short": "Comedy", "kind": "native"},
    {"id": "makers", "label": "Makers & Galleries", "short": "Makers", "kind": "native"},
    {"id": "drag-circus", "label": "Drag & Circus", "short": "Drag", "kind": "native"},
    {"id": "lit", "label": "Spoken Word & Lit", "short": "Lit", "kind": "native"},
)
SCENE_IDS = tuple(scene["id"] for scene in ALL_SCENES)
NATIVE_SCENES = {scene["id"]: scene for scene in ALL_SCENES if scene["kind"] == "native"}
NATIVE_SCENE_IDS = tuple(NATIVE_SCENES)
_ARTS_STATUSES = frozenset({"confirmed", "tentative", "cancelled"})
NATIVE_PROFILES: dict[str, Profile] = {
    slug: Profile(slug, _ARTS_STATUSES, allow_empty=True, allow_empty_url=True)
    for slug in NATIVE_SCENE_IDS
}


def make_native_config(
    slug: str, repo_root: Path = REPO_ROOT, cache_root: Path | None = None,
) -> VerticalConfig:
    label = NATIVE_SCENES[slug]["label"]
    return VerticalConfig(
        profile=NATIVE_PROFILES[slug],
        root=repo_root / "scenes" / slug,
        uid_domain=HUB_DOMAIN,
        prodid="-//RVA Indie Arts Hub//Calendar//EN",
        calendar_name=f"RVA {label}",
        calendar_description=f"{label} events in Richmond, VA.",
        site_url=SITE_URL,
        feed_url=f"{SITE_URL}feed-{slug}.xml",
        data_subdir="data",
        sources_file="sources.json",
        cache_dir_override=(cache_root or repo_root / ".cache" / "native") / slug,
        write_feeds=False,
        merge_mode="replace",
        default_cache_ttl_hours=36,
    )


def native_prompt_template(scene_slug: str) -> str:
    label = NATIVE_SCENES[scene_slug]["label"]
    return SCRAPE_PROMPT + f"""
Only include events in the {label} scene. Exclude burlesque-only shows and
ongoing figure-drawing sessions covered by their own calendars.

When the listing omits a price, check its event details or public ticket page.
Use `agent-browser get attr @eN href` on the relevant link, resolve relative URLs
against the current page, and open the HTTP(S) URL if it is on an allowed host.
Run `agent-browser open <url>`, `agent-browser wait --load networkidle`, and
`agent-browser snapshot`. Do not enter a checkout, login, or payment details.
Prefer a verified direct ticket URL over an event detail or venue calendar URL.
Use visible price text for cost and the lowest visible general admission price
for costValue. Use 0 only when admission is explicitly free.
If the secondary page is unavailable, keep the verified listing and usable
event URL. Leave cost empty and costValue null if no price was visible, and
continue with the remaining events. Include endDate if a multi-day listing
gives one, and leave unknown times blank.
"""
