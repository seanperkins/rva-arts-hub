# RVA Indie Arts Hub Expansion: 5 Native Scenes, Neighborhood Filter & Community Submissions

**Date:** 2026-12-14 (Rev 1)
**Status:** Design spec ready for debate panel
**Primary Repo:** `rva-arts-hub` (existing 3 vertical repos `rva-burlesque-calendar`, `rva-dance-calendar`, `rva-figure-drawing-calendar` remain untouched; `personal-site` updated via manifest sync at delivery)

---

## 1. Goal & Scope

Expand **RVA Indie Arts Hub** (`https://rva-arts-hub.netlify.app`) from 3 scenes to **8 Richmond indie arts scenes**, add a deterministic **Neighborhood filter** (shared across the web UI and dynamic `/calendar.ics` subscriptions), and add a zero-backend **Submit a Show / Venue** dialog powered by Netlify Forms:

1. **Five new native scenes inside `rva-arts-hub`** (under `scenes/<slug>/`), keeping the existing 3 vertical repos untouched:
   - `film` — **Indie Film**
   - `comedy` — **Comedy & Improv**
   - `makers` — **Makers & Galleries**
   - `drag-circus` — **Drag & Circus** (kept separate from `burlesque` so existing `?scenes=burlesque` links and ICS feeds stay strictly burlesque)
   - `lit` — **Spoken Word & Lit**
2. **Hybrid native scraping pipeline (`rva_calendar_core` + `scripts/scrape_native.py`)**:
   - Deterministic stdlib `FeedJsonDriver` for venues with live structured JSON feeds (WordPress Tribe Events REST API and Squarespace `?format=json`), plus existing hardened `ClaudeBrowserDriver` (`agent-browser 0.45.0`) for all other venues.
   - Single `breezy` LaunchAgent (`com.rva-arts-hub.native-scenes.plist`) for scheduled native-scene refreshes.
3. **Deterministic Neighborhood classification & filter (`?neighborhood=...`)**:
   - Assigned at aggregation time in `rva_calendar_core/neighborhoods.py` from explicit venue rules, geocoded `(lat, lng)` polygons, and ZIP/city fallbacks across 12 canonical Richmond neighborhoods.
   - Shared across browser filtering, URL deep-linking, and `/calendar.ics?neighborhood=...` (added to `SUPPORTED_ICS_PARAMS` and `Netlify-Vary`).
4. **Community "Submit a Show / Venue" dialog (Netlify Forms)**:
   - Static `<form name="event-submission" data-netlify="true" netlify-honeypot="bot-field">` inside `<dialog id="submit-modal">` in `site/index.html`, submitted via AJAX `application/x-www-form-urlencoded` POST to `/` with full CSP compliance.
5. **8-Scene Playbill UI & ergonomics**:
   - 8 WCAG AA (`>= 4.5:1`) risograph stamp colors in light and dark themes (verified programmatically in tests).
   - Click-to-solo + `"All"` reset behavior on the 8-scene chip strip so filtering to 1–2 scenes takes one click instead of unchecking 6–7 chips.

---

## 2. Scene Catalog & Native-Scene Architecture

### 2.1 Canonical Scene Registry (8 Scenes)

Shared identically between Python (`rva_calendar_core/schema.py`, `scenes/registry.py`, `scripts/aggregate.py`) and JS (`site/filter-engine.mjs`):

| Slug | Label | Short | Kind | Light Stamp (`#fff` ink) | Dark Stamp (`#fff` ink) |
|---|---|---|---|---|---|
| `burlesque` | Burlesque | `Burl` | External vertical | `#9e1b3b` (7.9:1) | `#c93357` (5.1:1) |
| `dance` | Social Dance | `Dance` | External vertical | `#552ea6` (9.0:1) | `#7c56d9` (5.0:1) |
| `figure-drawing` | Figure Drawing | `Draw` | External vertical | `#154ca8` (8.0:1) | `#3273dc` (4.5:1) |
| `film` | Indie Film | `Film` | Native (`scenes/film`) | `#145c57` (7.8:1) | `#1a736b` (5.7:1) |
| `comedy` | Comedy & Improv | `Comedy` | Native (`scenes/comedy`) | `#9c3f00` (6.7:1) | `#b84b00` (5.2:1) |
| `makers` | Makers & Galleries | `Makers` | Native (`scenes/makers`) | `#275e1c` (7.8:1) | `#2f7521` (5.7:1) |
| `drag-circus` | Drag & Circus | `Drag` | Native (`scenes/drag-circus`) | `#851b77` (8.7:1) | `#a32993` (6.4:1) |
| `lit` | Spoken Word & Lit | `Lit` | Native (`scenes/lit`) | `#5c4314` (9.3:1) | `#75571c` (6.7:1) |

- Every new native scene registers a `Profile(slug, _ARTS_STATUSES, allow_empty=True, allow_empty_url=True)` in `rva_calendar_core/schema.py:PROFILES`.
- `tests/test_site_safety.py` programmatically computes WCAG relative luminance contrast for every `--stamp-<slug>` in `:root` and `:root[data-theme="dark"]` against `--on-stamp` (`#fff`) and asserts `>= 4.5`.

### 2.2 Seed Sources per Native Scene (`scenes/<slug>/sources.json`)

All source URLs below were verified live on 2026-12-14. Each source declares `id`, `url`, `driver` (`"tribe_events"`, `"squarespace_json"`, or `"claude_browser"`), `location`, `address`, `defaultTags`, `cacheTtlHours` (default `72`), optional `allowedDomains` (including ticketing platforms for price lookup and direct ticket URLs), and optional `includeKeywords` / `excludeKeywords` / `extraInstructions`.

1. **`scenes/film/sources.json` (`film` — Indie Film):**
   - `byrd-theatre` (`claude_browser`): `https://byrdtheatre.org/buy-movie-tickets-online/` — 2908 W Cary St, Richmond, VA 23221 (Carytown); `allowedDomains`: `["byrdtheatre.org", "eventbrite.com", "agileticketing.net"]`
   - `vmfa-film` (`claude_browser`): `https://www.vmfa.museum/calendar/` — 200 N Arthur Ashe Blvd, Richmond, VA 23220 (Museum District); filter to film screenings & cinema talks
   - `ica-film` (`claude_browser`): `https://icavcu.org/events/` — 601 W Broad St, Richmond, VA 23220 (Arts District); filter to film/screening/cinema events
   - `james-river-film` (`claude_browser`): `https://www.jamesriverfilm.org/` — Richmond, VA; `allowedDomains`: `["byrdtheatre.org", "vmfa.museum", "eventbrite.com"]`
   - `gallery5-film` (`squarespace_json`): `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["film", "movie", "screening", "cinema", "vhs", "short films"]`; `allowedDomains`: `["eventbrite.com"]`

2. **`scenes/comedy/sources.json` (`comedy` — Comedy & Improv):**
   - `coalition-theater` (`tribe_events`): `https://rvacomedy.com/wp-json/tribe/events/v1/events` — 8 W Broad St, Richmond, VA 23220 (Arts District); `allowedDomains`: `["rvacomedy.com", "eventbrite.com", "crowdwork.com", "showclix.com"]`
   - `bridge9-theater` (`claude_browser`): `https://www.bridge9theater.com/` — Richmond, VA; `allowedDomains`: `["eventbrite.com", "crowdwork.com", "ticketleap.com"]`
   - `csz-richmond` (`claude_browser`): `https://www.cszrichmond.com/` — 8906 W Broad St, Henrico, VA 23294; `allowedDomains`: `["eventbrite.com", "crowdwork.com", "comedysportz.com"]`
   - `sandman-comedy` (`claude_browser`): `https://www.sandmancomedyclub.com/events/` — 401 E Grace St, Richmond, VA 23219 (Arts District); `allowedDomains`: `["etix.com", "eventbrite.com", "tixr.com", "seatengine.com"]`
   - `gallery5-comedy` (`squarespace_json`): `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["comedy", "improv", "stand-up", "standup", "open mic", "storytelling"]`; `allowedDomains`: `["eventbrite.com"]`
   - `cultureworks-comedy` (`claude_browser`): `https://calendar.richmondcultureworks.org` — Richmond, VA; filter to comedy/improv/storytelling; `allowedDomains`: `["eventbrite.com", "etix.com", "buytickets.at", "crowdwork.com"]`

3. **`scenes/makers/sources.json` (`makers` — Makers & Galleries):**
   - `studio-two-three-calendar` (`squarespace_json`): `https://www.studiotwothree.org/calendar?format=json` — 109 W 15th St, Richmond, VA 23224 (Manchester); `allowedDomains`: `["studiotwothree.org", "eventbrite.com"]`
   - `studio-two-three-classes` (`squarespace_json`): `https://www.studiotwothree.org/classes?format=json` — 109 W 15th St, Richmond, VA 23224 (Manchester); `allowedDomains`: `["studiotwothree.org", "eventbrite.com"]`
   - `scrap-rva` (`claude_browser`): `https://richmond.scrapcreativereuse.org/Events` — 322 W Brookland Park Blvd, Richmond, VA 23222 (Northside); `allowedDomains`: `["eventbrite.com", "square.site"]`
   - `visarts-events` (`claude_browser`): `https://www.visarts.org/events/` — 1812 W Main St, Richmond, VA 23220 (The Fan); filter to workshops, gallery openings, First Fridays, maker markets (excluding ongoing multi-week figure drawing courses already in `figure-drawing`); `allowedDomains`: `["eventbrite.com"]`
   - `1708-gallery` (`claude_browser`): `https://www.1708gallery.org/` — 319 W Broad St, Richmond, VA 23220 (Arts District); `allowedDomains`: `["eventbrite.com"]`
   - `artworks-rva` (`claude_browser`): `https://artworksrva.com/` — 320 Hull St, Richmond, VA 23224 (Manchester); Fourth Friday openings & gallery events
   - `poe-museum-events` (`tribe_events`): `https://poemuseum.org/wp-json/tribe/events/v1/events` — 1914 E Main St, Richmond, VA 23223 (Shockoe Bottom); `includeKeywords`: `["unhappy hour", "craft", "workshop", "art", "market", "gala", "tour", "gallery"]`; `allowedDomains`: `["poemuseum.org", "eventbrite.com", "zeffy.com"]`
   - `gallery5-galleries` (`squarespace_json`): `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["first friday", "exhibition", "gallery", "art show", "craft", "market", "zine", "workshop"]`; `allowedDomains`: `["eventbrite.com"]`

4. **`scenes/drag-circus/sources.json` (`drag-circus` — Drag & Circus):**
   - `host-of-sparrows` (`claude_browser`): `https://www.hostofsparrows.com/` — 3000 Cutshaw Ave, Richmond, VA 23230 (Scott's Addition); aerial & circus showcases; `allowedDomains`: `["eventbrite.com", "buytickets.at", "ticketspice.com", "zeffy.com"]`
   - `godfreys-rva` (`claude_browser`): `https://godfreysva.com/` — 308 E Grace St, Richmond, VA 23219 (Arts District); drag brunch & drag shows; `allowedDomains`: `["eventbrite.com", "exploretock.com", "opentable.com", "square.site"]`
   - `fallout-rva` (`claude_browser`): `https://www.falloutrva.com/` — 117 N 18th St, Richmond, VA 23223 (Shockoe Bottom); drag, fetish-art, and variety shows; `allowedDomains`: `["eventbrite.com", "etix.com", "ticketweb.com"]`
   - `outrva-drag` (`claude_browser`): `https://outrva.com/events` — Richmond, VA; filter to drag, circus, aerial, and queer variety shows (excluding burlesque-only shows already in `burlesque`); `allowedDomains`: `["eventbrite.com", "etix.com", "buytickets.at", "zeffy.com", "godfreysva.com"]`
   - `gallery5-drag` (`squarespace_json`): `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["drag", "circus", "aerial", "variety"]`; `excludeKeywords`: `["burlesque"]`; `allowedDomains`: `["eventbrite.com"]`
   - `firehouse-drag` (`squarespace_json`): `https://www.firehousetheatre.org/events?format=json` — 1609 W Broad St, Richmond, VA 23220 (Arts District); `includeKeywords`: `["drag", "circus", "aerial", "clown", "sideshow"]`; `excludeKeywords`: `["burlesque"]`; `allowedDomains`: `["ludus.com", "eventbrite.com"]`

5. **`scenes/lit/sources.json` (`lit` — Spoken Word & Lit):**
   - `fountain-bookstore` (`claude_browser`): `https://www.fountainbookstore.com/events` — 1312 E Cary St, Richmond, VA 23219 (Shockoe); `allowedDomains`: `["eventbrite.com", "bookshop.org"]`
   - `shelf-life-books` (`claude_browser`): `https://shelflifebooksrva.com/events` — 2913 W Cary St, Richmond, VA 23221 (Carytown); `allowedDomains`: `["eventbrite.com", "bookshop.org"]`
   - `small-friend-books` (`claude_browser`): `https://www.smallfriend.org/events.html` — 1 N Lombardy St, Richmond, VA 23220 (The Fan); readings, zine launches, poetry nights; `allowedDomains`: `["eventbrite.com"]`
   - `poe-museum-lit` (`tribe_events`): `https://poemuseum.org/wp-json/tribe/events/v1/events` — 1914 E Main St, Richmond, VA 23223 (Shockoe Bottom); `includeKeywords`: `["poetry", "reading", "author", "book", "lecture", "talk", "lit", "writing", "poe", "story"]`; `allowedDomains`: `["poemuseum.org", "eventbrite.com"]`
   - `richmond-zine-fest` (`claude_browser`): `https://www.richmondzinefest.org/` — Richmond, VA; `allowedDomains`: `["eventbrite.com", "studiotwothree.org"]`
   - `gallery5-lit` (`squarespace_json`): `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["poetry", "spoken word", "slam", "reading", "writer", "book", "storytelling"]`; `allowedDomains`: `["eventbrite.com"]`

*(Note: `squarespace_json` sources never hit Eventbrite at fetch time — they emit the Squarespace event's canonical URL and any price found in the Squarespace body/excerpt; `ClaudeBrowserDriver` sources use the same ticket-page price lookup & direct-ticket-URL rules proven in `rva-burlesque-calendar`.)*

### 2.3 Hybrid Structured Feed Driver (`rva_calendar_core/drivers/feed_json.py`)

Zero-dependency stdlib driver implementing `FeedJsonDriver.scrape(source: dict) -> list[dict]`:

- **Network safety (SSRF & DoS bounds):**
  - HTTPS-only (`urlsplit(url).scheme.lower() == "https"`).
  - Custom `HTTPRedirectHandler` rejecting any redirect whose host is not permitted by `build_source_allowed_domains([source])` (exact same fail-closed allowlist contract as `ClaudeBrowserDriver` and `PlaywrightJsDriver`).
  - `TIMEOUT_SECONDS = 15`, `MAX_RESPONSE_BYTES = 5 * 1024 * 1024`, capped at `MAX_PAGES = 5` for Tribe Events pagination.
  - Rejects private/loopback/link-local literal IPs and non-http(s) URLs.
- **`tribe_events` parser:**
  - Fetches `source["url"]` with `start_date=<today in America/New_York>&per_page=50` (following `next_rest_url` only while on an allowed HTTPS host, up to 5 pages).
  - Maps each item in `payload["events"]`:
    - `title`: HTML-unescaped `clean_text(item["title"])`.
    - `date`, `startTime`, `endDate`, `endTime`: parsed from `start_date` / `end_date` (`YYYY-MM-DD HH:MM:SS`, `all_day` omits times).
    - `location`, `address`: from `item["venue"]` (`venue`, `address`, `city`, `state`, `zip`) falling back to `source["location"]` / `source["address"]`.
    - `cost`, `costValue`: from `item["cost"]` / `item["cost_details"]["values"]` (minimum finite non-negative float; `"Free"` → `0.0`).
    - `url`: `item["url"]` if safe & allowed, else `source["url"]`.
    - `description`: stripped HTML text from `excerpt` or `description` (truncated cleanly at 600 chars).
    - `tags`: `defaultTags` + normalized category/tag slugs (max 8).
- **`squarespace_json` parser:**
  - Fetches `source["url"]` (e.g. `?format=json`).
  - Reads `payload.get("upcoming") or payload.get("items") or []`.
  - Converts epoch-ms `startDate` / `endDate` into `America/New_York` (`date`, `startTime`, `endDate`, `endTime`).
  - Builds `url` by resolving `item["fullUrl"]` against `source["url"]` origin; extracts direct allowed ticket link from `body` HTML if present (preferring `TICKETING_DOMAINS` allowed by `source["allowedDomains"]`!).
  - Extracts price string from `body`/`excerpt` text via deterministic dollar/free regex when present.
  - Applies `includeKeywords` (case-insensitive substring/word match across `title + description + tags`; if configured and none match, skip) and `excludeKeywords` (if configured and any match, skip) so shared venues like Gallery5 or Firehouse only emit film/comedy/makers/drag/lit events into their respective scene without polluting other scenes!
- **Per-source failure isolation:** Raises `ScrapeError` on network/HTTP/parse errors so `run_pipeline` falls back to 14-day cache cleanly without affecting other sources.

### 2.4 Native Scene Runner (`scripts/scrape_native.py`) & `breezy` Scheduling

- **`scenes/registry.py`:** Defines `NATIVE_SCENES: dict[str, NativeSceneSpec]` (slug, label, short, `VerticalConfig` pointing `root` to `REPO_ROOT / "scenes" / slug`, scene-specific `prompt_rules`, `venue_aliases`).
  - **Important path hygiene:** `VerticalConfig` for native scenes uses `data_dir = scenes/<slug>/data` (overriding the default `site/data` via a `data_subdir: str = "site/data"` field on `VerticalConfig` — defaulting to `"site/data"` so existing 3 vertical repos remain 100% backwards-compatible!), `sources_path = scenes/<slug>/sources.json`, and `cache_dir = .cache/native/<slug>` (gitignored under existing `.cache/`!).
- **`scripts/scrape_native.py`:**
  - CLI: `--scene <slug|all>` (default `all`), `--sources <comma-list>`, `--structured-only` (runs only `tribe_events` and `squarespace_json` sources; skips `claude_browser` sources cleanly via `only_sources`), `--force`, `--allow-regression`, `--stats`, `--clear-cache`.
  - Dispatches each source to `FeedJsonDriver` or scene-configured `ClaudeBrowserDriver`, calls `rva_calendar_core.run_pipeline(...)` (which runs `PipelineLock`, `ScraperCache`, `dedup_and_merge`, `validate_events`, `Geocoder`, atomic writes of `events.json`, `health.json`, `venues.json` — setting `write_feeds = False` on `VerticalConfig` so native scenes don't duplicate static ICS/RSS inside `scenes/<slug>/data/` since `aggregate.py` builds all per-scene ICS/RSS in `site/data/`!).
- **`scripts/aggregate.py` updates:**
  - Keeps existing `VERTICALS` (`burlesque`, `dance`, `figure-drawing`) reading remote GitHub Pages (in `--mode remote` / CI) or sibling checkouts (in `--mode local`).
  - Adds `NATIVE_SCENES` (`film`, `comedy`, `makers`, `drag-circus`, `lit`) always reading from `REPO_ROOT / "scenes" / slug / "data"` (ignoring `--mode remote` because native scene data is committed right inside `rva-arts-hub`!).
  - If a native scene's `scenes/<slug>/data/events.json` does not exist yet or has 0 upcoming events, degrades gracefully (`status = "empty"`, zero crash) while preserving all other scenes.
  - Computes `event["neighborhood"]` for EVERY event across all 8 scenes using the merged `venues` coordinates + event address/location (see §3).
  - Emits `calendar-<scene>.ics` and `feed-<scene>.xml` for all 8 scenes in `site/data/`.
- **`breezy` LaunchAgent (`scripts/update-native.sh` + `/Users/breezy/Library/LaunchAgents/com.rva-arts-hub.native-scenes.plist`):**
  - Schedule: Tue, Thu, Sat at `08:30` local (`America/New_York`) — 45 min after `07:45` `com.rva-arts-hub-core.sync`, 30 min after `08:00` vertical scrapers, and well before `update-hub.yml` (`14:00 UTC`).
  - Flow inside `scripts/update-native.sh`:
    1. Acquire exclusive lock `.cache/native-update.lock` (`PipelineLock` / `mkdir` lock).
    2. `git pull --ff-only origin main` (abort cleanly if dirty or non-ff).
    3. `python3 scripts/scrape_native.py` (all 5 native scenes; per-source failures isolate via 14-day fallback).
    4. `python3 scripts/aggregate.py --mode remote` (re-aggregates all 8 scenes including latest remote burlesque/dance/figure-drawing + freshly scraped native scenes).
    5. Stage ONLY `scenes/*/data` and `site/data`; if diff is non-empty, commit `"Update native scenes and hub events YYYY-MM-DD"` and `git push origin main` (triggers Netlify Git auto-deploy + GitHub Pages data sync).

---

## 3. Deterministic Neighborhood Classification & Filter

### 3.1 Canonical Neighborhood Registry (12 Neighborhoods)

Defined in `rva_calendar_core/neighborhoods.py` and mirrored verbatim in `site/filter-engine.mjs` (`NEIGHBORHOODS`, `NEIGHBORHOOD_IDS`), with a cross-language parity test asserting exact key/label equality:

| Slug | Display Label | Coverage Examples |
|---|---|---|
| `arts-district` | Arts District & Downtown | Broad St Arts District, Monroe Ward, Grace St, Jackson Ward (Gallery5, Firehouse, Coalition, ICA, 1708, Sandman, Godfrey's, Ember, Basement) |
| `scotts-addition` | Scott's Addition | Boulevard/Leigh/Cutshaw/Belleville corridor (Strangeways, Veil, Host of Sparrows, Blue Bee, Hardywood/Ownby Ln) |
| `the-fan` | The Fan | Main/Monument/Floyd/Lombardy corridor (VisArts, Small Friend) |
| `museum-district` | Museum District | Arthur Ashe Blvd to I-195, Broad to Cary (VMFA, VMHC) |
| `carytown` | Carytown | W Cary St shopping corridor, Ellwood–Nansemond (Byrd Theatre, Shelf Life Books, Révéler, Babe's) |
| `manchester` | Manchester | Hull St / Decatur / 6th–15th South of James (Basic City, Crescent Collective, Studio Two Three, Art Works) |
| `shockoe` | Shockoe Bottom & Slip | 12th–21st St, Cary/Main/Dock (Poe Museum, Fountain Bookstore, DreamHaus, Fallout, Grandstaff & Stein) |
| `church-hill` | Church Hill & East End | East of 21st St, Broad/Marshall/Chimborazo |
| `northside` | Northside & Lakeside | Brookland Park, Chamberlayne, North Ave, Lakeside, Ginter Park (Scrap RVA, Lewis Ginter) |
| `near-west-end` | Near West End | Willow Lawn, Libbie/Grove, Westhampton, Staples Mill / Broad west of I-195 |
| `southside` | Southside & Forest Hill | Forest Hill, Westover Hills, Semmes, Midlothian Tpk inside city |
| `greater-rva` | Greater RVA | Henrico, Short Pump, Glen Allen, Midlothian, Chesterfield, Mechanicsville, Ashland, etc. (CSz, Dance Space, West End Ballroom, Arthur Murray) |

### 3.2 Deterministic Classification Algorithm (`classify_neighborhood`)

Run in `scripts/aggregate.py` after `ingest_venues` produces the merged coordinate table:

1. **Known-venue exact map** (normalized venue name / street key) for landmark venues sitting on boundary streets (e.g., `200 w marshall st` → `arts-district`, `1609 w broad st` → `arts-district`, `109 w 15th st` → `manchester`, `1812 w main st` → `the-fan`, `3108 w cary st` → `carytown`, `322 w brookland park blvd` → `northside`).
2. **Point-in-polygon check** on geocoded `(lat, lng)` from `venues[event["venueKey"]]` using non-overlapping Richmond neighborhood polygons (ordered specific-inner-city neighborhoods first, then `greater-rva` outer metro bounding box covering `[37.25..37.80, -77.75..-77.15]`).
3. **Address / ZIP / city fallback** when coordinates are missing:
   - Explicit neighborhood text in address/location (`"scott's addition"`, `"carytown"`, `"shockoe"`, `"manchester"`, `"church hill"`, `"fan"`, `"arts district"`, `"jackson ward"`, `"brookland park"`).
   - Outer RVA municipalities (`"henrico"`, `"glen allen"`, `"short pump"`, `"midlothian"`, `"chesterfield"`, `"mechanicsville"`, `"ashland"`, `"bon air"`, `"sandston"`, `"petersburg"`) → `greater-rva`.
   - ZIP fallback for street addresses: `23219` → `arts-district`, `23221` → `carytown`, `23222`/`23227` → `northside`, `23223` → `shockoe`, `23224` → `manchester`, `23225` → `southside`, `23230` → `scotts-addition`, `23220` → `the-fan`, `23226`/`23229`/`23228`/`23233`/`23294`/`23060`/`23112`/`23113`/`23114` → `greater-rva`.
4. **Unclassified:** Returns `""` (omitted from `event["neighborhood"]` or stored as `""`; never guessed wildly).

### 3.3 Shared Browser & `/calendar.ics` Filter Contract (`?neighborhood=...`)

- **Parameter:** `neighborhood` (strictly case-sensitive), added to `SUPPORTED_ICS_PARAMS` in `site/filter-engine.mjs`:
  ```js
  export const SUPPORTED_ICS_PARAMS = [
    "scenes", "scene", "neighborhood", "maxCost", "cost", "venue", "tag", "q", "event", "download",
  ];
  ```
  - Automatically updates `Netlify-Vary` header in `netlify/functions/calendar-ics.mjs` (which builds `"query=" + SUPPORTED_ICS_PARAMS.join("|")`).
- **Parsing (`parseQueryState`):**
  - Comma-merged across repeated `neighborhood` params, lowercased/trimmed, filtered to valid `NEIGHBORHOOD_IDS`, deduplicated preserving canonical `NEIGHBORHOOD_IDS` order (max 12 values; empty/all-invalid → no neighborhood filter).
- **Filtering (`filterEvents`):**
  - When `state.neighborhoods.length > 0`, includes only events where `state.neighborhoods.includes(event.neighborhood)`.
- **Canonical URL (`buildCanonicalQuery`):**
  - Emits `neighborhood=<slug1>,<slug2>` when non-empty (for both page URLs and `/calendar.ics` URLs), included in `MAX_QUERY_BYTES = 2048` budget enforcement.
- **UI (`site/index.html` + `site/app.mjs`):**
  - Adds `<select id="neighborhood">` in `.filter-grid` (`All neighborhoods`), populated from events matching active scenes with live counts (`Scott's Addition (14)`). Preserves multi-neighborhood URLs (`?neighborhood=the-fan,carytown`) via a synthetic active option (identical to `#tag`).
  - `showOnMap(event)` relaxes `filters.neighborhoods` if the target event's neighborhood doesn't match the current filter.
  - Event cards & Event Detail modal display the neighborhood label alongside venue/address (e.g., `Arts District & Downtown · Gallery5 · 200 W Marshall St`).

---

## 4. Community "Submit a Show / Venue" Flow (Netlify Forms)

### 4.1 Static HTML Markup (`site/index.html`)

- Trigger buttons:
  - `.masthead-top`: `<button type="button" id="open-submit" class="button">Submit a show</button>` next to Dark mode toggle.
  - `<footer>`: inline button `"Know a show or venue we missed? Submit it."` opening the same dialog.
- Static `<dialog id="submit-modal" aria-labelledby="submit-title">` directly in `site/index.html` (parsed at deploy time by Netlify Form Detection — zero hidden-skeleton drift):
  ```html
  <dialog id="submit-modal" aria-labelledby="submit-title">
    <div class="modal-header">
      <h2 id="submit-title">Submit a show or venue</h2>
      <button type="button" class="button" id="close-submit">Close</button>
    </div>
    <p class="note">Send a Richmond indie arts event or a recurring venue calendar we should track. Reviewed before publishing.</p>
    <form id="submit-form" name="event-submission" method="POST" data-netlify="true" netlify-honeypot="bot-field">
      <input type="hidden" name="form-name" value="event-submission">
      <input type="hidden" name="subject" value="RVA Indie Arts submission (%{submissionId})">
      <p class="hp-field" aria-hidden="true">
        <label>Leave this blank <input type="text" name="bot-field" tabindex="-1" autocomplete="off"></label>
      </p>
      ...
    </form>
    <p class="note" id="submit-status" role="status" aria-live="polite"></p>
  </dialog>
  ```
- **Fields (matching field-order rule so Netlify UI summary shows title & notes):**
  - `title` (`<input type="text" required maxlength="140">`, Event or venue name — first visible text field so Netlify summary uses it!)
  - `submissionType` (`<select>`: `Single show / event`, `Recurring venue / calendar`)
  - `scene` (`<select>`: all 8 scene labels + `Other`)
  - `date` (`<input type="date">`, optional for venue submissions)
  - `startTime` (`<input type="time">`, optional)
  - `venue` (`<input type="text" maxlength="120">`, optional)
  - `neighborhood` (`<select>`: `Not sure` + all 12 neighborhoods)
  - `cost` (`<input type="text" maxlength="60" placeholder="e.g. Free, $15, $20 adv">`)
  - `url` (`<input type="url" maxlength="500" placeholder="https://...">`, ticket or calendar link)
  - `notes` (`<textarea rows="3" maxlength="1000">`, description / details)
  - `email` (`<input type="email" maxlength="200">`, optional, sets Reply-To in Netlify notifications)
  - Submit button (`type="submit"`) + status element (`#submit-status`).

### 4.2 Client Submission & CSP Safety (`site/app.mjs`)

- Intercepts `submit` on `#submit-form`:
  - Rejects client-side if `title` is blank or if non-empty `url` fails `isSafeHttpUrl(url)` (showing an inline validation message in `#submit-status`).
  - If opened on `file:` or `*.github.io` (non-Netlify preview), shows a clear note directing the visitor to `https://rva-arts-hub.netlify.app/`.
  - Sends `fetch("/", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(new FormData(form)).toString() })`.
  - Uses `connect-src 'self'` (already permitted by CSP), zero inline JS/CSS, zero HTML string sinks.
  - On `res.ok`: resets form, displays `"Thanks! Your submission was sent for review."`, keeps modal readable until user closes.
  - On failure: re-enables button without clearing form inputs and displays `"Could not send submission right now. Please try again."`.
- **Netlify platform enablement:** Enable Form Detection on Netlify site `537a3fb1-87e9-41a4-a47d-ae0c96c18f54` via `netlify-project-services-updater` (`operation: "update-forms"`, `forms: "enabled"`) **before** pushing/deploying the form commit, then verify the `event-submission` form appears under active forms after deploy.

---

## 5. 8-Scene Playbill UI Ergonomics

- **Scene chip strip (`#scene-chips`):**
  - Renders an **`All`** chip (active when all 8 scenes are selected) followed by the 8 scene chips (`Burlesque`, `Social Dance`, `Figure Drawing`, `Indie Film`, `Comedy & Improv`, `Makers & Galleries`, `Drag & Circus`, `Spoken Word & Lit`), each with its live event count and WCAG AA risograph stamp color.
  - **One-click soloing:**
    - When all 8 scenes are active, clicking a single scene chip selects **only that scene** (1 click to focus on e.g. *Indie Film*).
    - When a subset (< 8) is active, clicking an inactive chip adds it and clicking an active chip removes it; removing the final active chip (or clicking **`All`**) restores all 8 scenes.
  - Scene chips wrap cleanly on desktop and mobile; map legend dynamically renders all 8 scene colors.
- **Filter grid:** Adapts cleanly to 7 controls (`Neighborhood`, `Price`, `[Custom max]`, `Venue`, `Style / Tag`, `When`, `Search`) with responsive `auto-fit` grid columns.
- **Metadata & SEO:** Updates `<meta name="description">`, masthead `.dek`, `HUB_DESCRIPTION` in `scripts/aggregate.py`, and `.site/project.md` (syncing into `personal-site` upon completion).

---

## 6. Testing, Verification & Rollout

### 6.1 Automated Tests
- **Python (`python3 -m unittest discover -s tests -v`):**
  - `tests/test_neighborhoods.py`: known landmark overrides, polygon classification for all 12 Richmond neighborhoods, ZIP/city fallbacks, unclassified fallback, and parity with `site/filter-engine.mjs`.
  - `tests/test_feed_json.py`: `FeedJsonDriver` Tribe Events pagination + parsing, Squarespace JSON parsing + epoch-ms ET conversion + ticket-link extraction + `includeKeywords`/`excludeKeywords`, SSRF protections (non-HTTPS rejected, off-domain redirect rejected, private IP rejected, oversized response rejected).
  - `tests/test_native_scenes.py`: `scenes/registry.py` and all 5 `scenes/<slug>/sources.json` schema/domain/profile validity, `scrape_native.py --structured-only` dry-run with stubbed HTTP responses, `aggregate.py` ingesting 3 vertical + 5 native scenes and assigning `event.neighborhood` + generating all 8 per-scene ICS/RSS files.
  - `tests/test_site_safety.py`: WCAG AA `>= 4.5:1` contrast verification for all 8 light & dark `--stamp-*` colors, static Netlify Form markup verification (`data-netlify="true"`, `netlify-honeypot="bot-field"`, `form-name`, no inline JS/styles), updated CSP/DOM safety checks.
- **Node (`node --test tests/*.mjs`):**
  - `tests/test_dynamic_ics.mjs`: `neighborhood` param parsing (case-sensitivity, comma-merging, invalid slug filtering, canonical order), filtering parity, `buildCanonicalQuery` byte-budget enforcement with `neighborhood`, `Netlify-Vary` header includes `neighborhood`, `/calendar.ics?neighborhood=arts-district,scotts-addition` HTTP test, cross-language parity with Python `SCENES` and `NEIGHBORHOODS` registries.
- **Syntax checks:** Fail-fast `node --check` loop on all 5 JS/MJS files.

### 6.2 Rollout & Live Verification Order
1. Enable Netlify Form Detection on `rva-arts-hub` (`537a3fb1-87e9-41a4-a47d-ae0c96c18f54`).
2. Land all code & test tracks on `main` (verified by cold cross-vendor diff panel with unanimous PASS).
3. Run live `scripts/scrape_native.py` on `breezy` across all 5 new scenes (verifying `FeedJsonDriver` + `ClaudeBrowserDriver` + `Geocoder` populate real upcoming RVA events with neighborhoods, prices, and direct ticket links), run `scripts/aggregate.py --mode remote`, commit & push fresh `scenes/*/data` and `site/data`.
4. Provision and kickstart-verify `/Users/breezy/Library/LaunchAgents/com.rva-arts-hub.native-scenes.plist` on `breezy`.
5. Verify live `https://rva-arts-hub.netlify.app`:
   - All 8 scenes + neighborhood filter live on `/` and `/calendar.ics?neighborhood=...` (`Netlify-Vary` includes `neighborhood`).
   - Netlify active forms API lists `event-submission`.
6. Update `.site/project.md` and sync into `personal-site` (`npm test && npm run check && npm run build`).
