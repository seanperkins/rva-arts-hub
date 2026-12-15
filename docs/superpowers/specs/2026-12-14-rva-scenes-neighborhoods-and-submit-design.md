# RVA Indie Arts Hub Expansion: 5 Native Scenes, Neighborhood Filter & Community Submissions

**Date:** 2026-12-14 (Rev 7 — resolves Round 6 grounder Connection: close response-stream ownership finding)
**Status:** Design spec Rev 7 for final debate sign-off
**Primary Repo:** `rva-arts-hub` (authoritative owner of `rva_calendar_core`; the 3 external vertical repos `rva-burlesque-calendar`, `rva-dance-calendar`, and `rva-figure-drawing-calendar` remain untouched; `personal-site` is updated via manifest sync at delivery)

---

## 1. Goal & Scope

Expand **RVA Indie Arts Hub** (`https://rva-arts-hub.netlify.app`) from 3 scenes to **8 Richmond indie arts scenes**, add a deterministic **Neighborhood filter** (shared across the web UI and dynamic `/calendar.ics` subscriptions), and add a zero-backend **Submit a Show / Venue** dialog backed by Netlify Forms plus a git-tracked human-moderated manual-events store:

1. **Five new native scenes inside `rva-arts-hub`** (under `scenes/<slug>/`), keeping the 3 external vertical repos untouched:
   - `film` — **Indie Film**
   - `comedy` — **Comedy & Improv**
   - `makers` — **Makers & Galleries**
   - `drag-circus` — **Drag & Circus** (kept separate from `burlesque` so existing `?scenes=burlesque` links and ICS feeds stay strictly burlesque; unfiltered `/calendar.ics` intentionally widens from 3 scenes to 8)
   - `lit` — **Spoken Word & Lit**
2. **Hybrid native scraping pipeline (`rva_calendar_core/drivers/feed_json.py` + `scripts/scrape_native.py`)**:
   - Deterministic stdlib `FeedJsonDriver` for live-verified structured JSON feeds (WordPress Tribe Events REST API and Squarespace Events `?format=json`), plus existing hardened `ClaudeBrowserDriver` (`agent-browser`) for all other venues.
   - Single-writer ownership per directory: `breezy` runs `scripts/update_native.py` inside a dedicated clone `/Users/breezy/sites/rva-arts-hub-native` committing ONLY `scenes/*/data/*`, while `.github/workflows/update-hub.yml` is the sole writer of `site/data/*`.
3. **Deterministic Neighborhood classification & filter (`?neighborhood=...`)**:
   - Hub-local `hub_lib/neighborhoods.py` assigns each event a canonical `neighborhood` slug (`""` when unclassified) during `scripts/aggregate.py` across 12 Richmond neighborhoods.
   - Shared across browser filtering, URL deep-linking, and `/calendar.ics?neighborhood=...` (added to `SUPPORTED_ICS_PARAMS` and `Netlify-Vary`).
4. **Community "Submit a Show / Venue" flow (Netlify Forms + `scenes/manual-events.json`)**:
   - Static `<form name="event-submission" data-netlify="true" netlify-honeypot="bot-field">` inside `<dialog id="submit-modal">` in `site/index.html`, submitted via AJAX `application/x-www-form-urlencoded` POST to `/` with strict CSP (`connect-src 'self'`, `form-action 'self'`).
   - Human-reviewed one-off community shows can be published via git-tracked `scenes/manual-events.json` ingested by `scripts/aggregate.py`; submissions never auto-publish.
5. **8-Scene Playbill UI & ergonomics**:
   - 8 WCAG AA (`>= 4.5:1`) risograph stamp colors in light and dark themes (verified programmatically in `tests/test_site_safety.py`).
   - Accessible `"All"` + 8 scene toggle chips (`All` `aria-pressed="true"` with individual chips `aria-pressed="false"` when all 8 are active, so 1 click solos a scene without ARIA toggle contradiction).

---

## 2. Ownership Boundaries, Scene Catalog & Native-Scene Architecture

### 2.1 `rva_calendar_core` Ownership & Vertical Compatibility

- **`rva_calendar_core` lives inside `rva-arts-hub` itself** (not a separate published package), so new `rva_calendar_core` primitives and their `rva-arts-hub` consumers ship atomically in the same repository commit (`main`). On `breezy`, `com.rva-arts-hub-core.sync.plist` runs daily at `07:45` local and executes `git -C /Users/breezy/sites/rva-arts-hub pull --ff-only`, keeping that checkout **strictly read-only** for the 3 external vertical repos (which import `rva_calendar_core` from `/Users/breezy/sites/rva-arts-hub` via `_core_bootstrap.py`). All new `rva_calendar_core` parameters default to exact existing behavior so external vertical repos require zero edits.
- **Hub-only code stays out of `rva_calendar_core`:**
  - `rva_calendar_core/schema.py:PROFILES` keeps only the 3 existing vertical profiles (`burlesque`, `dance`, `figure-drawing`). Native scenes construct and pass `Profile(slug, _ARTS_STATUSES, allow_empty=True, allow_empty_url=True)` instances from `scenes/registry.py` (which `get_profile(profile)` in `rva_calendar_core/schema.py:70-76` already accepts).
  - Neighborhood classification lives in hub-local `hub_lib/neighborhoods.py` (imported only by `scripts/aggregate.py` and tests), never inside `rva_calendar_core`.
  - Only generic, backwards-compatible primitives are added to `rva_calendar_core`:
    1. `rva_calendar_core/drivers/feed_json.py` (`FeedJsonDriver`).
    2. Optional `session: str | None = None` on `ClaudeBrowserDriver.__init__` (`rva_calendar_core/drivers/claude_browser.py:211-242`, defaulting to `None` so external verticals keep current behavior unchanged and may opt in later without repo edits). When set (validated against `^[a-zA-Z0-9_-]{1,64}$` and rejecting `"default"` case-insensitively — raising `ValueError` so a named session can never alias the vertical default daemon):
       - Injects `AGENT_BROWSER_SESSION=<session>` and `AGENT_BROWSER_IDLE_TIMEOUT_MS="600000"` into `browser_env`.
       - Routes the per-source cleanup helper `_close_browser(session=self.session)` (`claude_browser.py:211-216`) to `["agent-browser", "--session", session, "close"]` with `AGENT_BROWSER_SESSION=session` so per-source teardown NEVER closes the `"default"` daemon used by overlapping vertical scrapes! When `session is None`, `_close_browser()` keeps the exact existing `["agent-browser", "close"]` invocation (preserving `tests/test_drivers.py:121,145`).
    3. Optional `cache_path: Path | None = None` and `seed_venues_path: Path | None = None` on `Geocoder.__init__` (`rva_calendar_core/geocode.py:31-38`, both defaulting to `None` so existing per-`venues.json` behavior is unchanged; when `cache_path` is set, `Geocoder` caches normalized-key coordinates at `cache_path`, seeding missing entries read-only from `seed_venues_path` and writing nothing when `dry_run=True` or `geocoder=None`).
    4. Helper `is_fallback_expired(last_success_at, now_utc, max_age_days=MAX_FALLBACK_AGE_DAYS) -> bool` in `rva_calendar_core/cache.py` and optional `accounted_sources: set[str] | None = None` (default `None`) on `validate_events` / `_regression_errors` in `rva_calendar_core/validate.py`.
    5. Optional fields on `VerticalConfig` (`rva_calendar_core/pipeline.py:28-60`) with defaults matching current behavior verbatim:
       - `profile: str | Profile`
       - `data_subdir: str = "site/data"` (`data_dir` returns `Path(self.root) / self.data_subdir`)
       - `sources_file: str = "scripts/sources.json"` (`sources_path` returns `Path(self.root) / self.sources_file`)
       - `cache_dir_override: Path | None = None` (`cache_dir` returns `self.cache_dir_override or (Path(self.root) / ".cache")`)
       - `write_feeds: bool = True` (when `False`, `run_pipeline` skips `render_outputs` ICS/RSS generation and `uid_registry.json`, writing only `events.json`, `health.json`, `venues.json`, and cache)
       - `merge_mode: str | None = None` (`None` preserves existing `dance` / `figure-drawing` / `burlesque` dispatch; `"replace"` uses `replace_dedup` with accounted-source expiry handling described in §2.5)
       - `default_cache_ttl_hours: int = DEFAULT_TTL_HOURS` (defaults to `168` for verticals; native scenes set `36`).
- **Shared driver memoization seam:** `run_pipeline(config, sources, scrape, ...)` already accepts a `scrape` callable (`rva_calendar_core/pipeline.py:271-281`). `scripts/scrape_native.py` constructs **one** `FeedJsonDriver()` instance per CLI invocation and passes a closure `scrape=make_scene_scraper(scene_spec, feed_driver, browser_driver)` into each scene's `run_pipeline` call — achieving cross-scene feed memoization and shared per-run browser session isolation with zero module-global state and zero new `run_pipeline` driver parameters.
- **Existing 3 vertical repos require zero edits.**

### 2.2 Canonical Scene Registry (8 Scenes)

Defined in `scenes/registry.py` (Python single source of truth), mirrored in `site/filter-engine.mjs` (`SCENES`, `SCENE_IDS`) and `#submit-form` `<select name="scene">` in `site/index.html`, with automated 3-way parity tests:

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

### 2.3 Seed Sources per Native Scene (`scenes/<slug>/sources.json`)

Each source declares:
- `id`, `driver` (`"tribe_events"`, `"squarespace_json"`, or `"claude_browser"`), `location`, `address`, `defaultTags`, `cacheTtlHours` (`36` default for native scenes so every 48h scheduled run refreshes cleanly).
- **`url` vs `feedUrl`:** `url` is ALWAYS the **human-facing venue calendar page** (used for `sourceUrl`, `urljoin` base, and fallback `event["url"]` so visitors never land on raw JSON). Structured sources additionally set `feedUrl` to the machine JSON endpoint fetched by `FeedJsonDriver` (defaulting to `url` if omitted).
- Optional `allowedDomains` (ticket/event destination domains validated by `validate_events` and allowed in `ClaudeBrowserDriver` — strictly NOT fetched by `FeedJsonDriver`), and optional `includeKeywords` / `excludeKeywords` / `extraInstructions`.

Live JSON-shape verification on 2026-12-14 confirmed:
- `tribe_events`: `rvacomedy.com/wp-json/tribe/events/v1/events` (`events[]`, `next_rest_url`, `venue`, `cost`, `cost_details`) and `poemuseum.org/wp-json/tribe/events/v1/events` (`events[]`, `next_rest_url`, `venue`, `cost_details`).
- `squarespace_json`: `gallery5arts.org/calendar?format=json` (`upcoming[]`, `recordTypeLabel="event"`, epoch-ms `startDate`/`endDate`, `fullUrl`) and `firehousetheatre.org/events?format=json` (`upcoming[]`, `recordTypeLabel="event"`, epoch-ms `startDate`/`endDate`, `fullUrl`).
- Studio Two Three (`/calendar` has no `upcoming` collection; `/classes` is `recordTypeLabel="store-item"` without `startDate`), so Studio Two Three uses `claude_browser`.

1. **`scenes/film/sources.json` (`film` — Indie Film):**
   - `byrd-theatre` (`claude_browser`): `url`: `https://byrdtheatre.org/buy-movie-tickets-online/` — 2908 W Cary St, Richmond, VA 23221; `allowedDomains`: `["eventbrite.com", "agileticketing.net"]`
   - `vmfa-film` (`claude_browser`): `url`: `https://www.vmfa.museum/calendar/` — 200 N Arthur Ashe Blvd, Richmond, VA 23220; filter to film screenings & cinema talks
   - `ica-film` (`claude_browser`): `url`: `https://icavcu.org/events/` — 601 W Broad St, Richmond, VA 23220; filter to film/screening/cinema events
   - `james-river-film` (`claude_browser`): `url`: `https://www.jamesriverfilm.org/` — Richmond, VA; `allowedDomains`: `["byrdtheatre.org", "vmfa.museum", "eventbrite.com"]`
   - `gallery5-film` (`squarespace_json`): `url`: `https://gallery5arts.org/calendar`, `feedUrl`: `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["film", "movie", "screening", "cinema", "vhs", "short films"]`; `excludeKeywords`: `["burlesque"]`; `allowedDomains`: `["eventbrite.com"]`

2. **`scenes/comedy/sources.json` (`comedy` — Comedy & Improv):**
   - `coalition-theater` (`tribe_events`): `url`: `https://rvacomedy.com/upcoming/`, `feedUrl`: `https://rvacomedy.com/wp-json/tribe/events/v1/events` — 8 W Broad St, Richmond, VA 23220; `allowedDomains`: `["eventbrite.com", "crowdwork.com", "showclix.com"]`
   - `bridge9-theater` (`claude_browser`): `url`: `https://www.bridge9theater.com/` — Richmond, VA; `allowedDomains`: `["eventbrite.com", "crowdwork.com", "ticketleap.com"]`
   - `csz-richmond` (`claude_browser`): `url`: `https://www.cszrichmond.com/` — 8906 W Broad St, Henrico, VA 23294; `allowedDomains`: `["eventbrite.com", "crowdwork.com", "comedysportz.com"]`
   - `sandman-comedy` (`claude_browser`): `url`: `https://www.sandmancomedyclub.com/events/` — 401 E Grace St, Richmond, VA 23219; `allowedDomains`: `["etix.com", "eventbrite.com", "tixr.com", "seatengine.com"]`
   - `gallery5-comedy` (`squarespace_json`): `url`: `https://gallery5arts.org/calendar`, `feedUrl`: `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["comedy", "improv", "stand-up", "standup", "comedy open mic"]`; `excludeKeywords`: `["burlesque", "film", "movie", "screening", "cinema", "vhs", "short films"]`; `allowedDomains`: `["eventbrite.com"]`
   - `cultureworks-comedy` (`claude_browser`): `url`: `https://calendar.richmondcultureworks.org` — Richmond, VA; filter to comedy/improv shows; `allowedDomains`: `["eventbrite.com", "etix.com", "buytickets.at", "crowdwork.com"]`

3. **`scenes/makers/sources.json` (`makers` — Makers & Galleries):**
   - `studio-two-three` (`claude_browser`): `url`: `https://www.studiotwothree.org/calendar` — 109 W 15th St, Richmond, VA 23224; check calendar and linked classes/workshops; `allowedDomains`: `["eventbrite.com"]`
   - `scrap-rva` (`claude_browser`): `url`: `https://richmond.scrapcreativereuse.org/Events` — 322 W Brookland Park Blvd, Richmond, VA 23222; `allowedDomains`: `["eventbrite.com", "square.site"]`
   - `visarts-events` (`claude_browser`): `url`: `https://www.visarts.org/events/` — 1812 W Main St, Richmond, VA 23220; workshops, gallery openings, First Fridays, maker markets (excluding ongoing figure drawing sessions already in `figure-drawing`); `allowedDomains`: `["eventbrite.com"]`
   - `1708-gallery` (`claude_browser`): `url`: `https://www.1708gallery.org/` — 319 W Broad St, Richmond, VA 23220; `allowedDomains`: `["eventbrite.com"]`
   - `artworks-rva` (`claude_browser`): `url`: `https://artworksrva.com/` — 320 Hull St, Richmond, VA 23224; Fourth Friday openings & gallery exhibitions
   - `poe-museum-events` (`tribe_events`): `url`: `https://poemuseum.org/`, `feedUrl`: `https://poemuseum.org/wp-json/tribe/events/v1/events` — 1914 E Main St, Richmond, VA 23223; `includeKeywords`: `["unhappy hour", "craft", "workshop", "market", "gala", "exhibition", "art opening"]`; `excludeKeywords`: `["poetry", "reading", "book club", "book launch", "author", "lecture", "writing", "storytelling"]`; `allowedDomains`: `["eventbrite.com", "zeffy.com"]`
   - `gallery5-galleries` (`squarespace_json`): `url`: `https://gallery5arts.org/calendar`, `feedUrl`: `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["first friday", "first fridays", "exhibition", "art show", "art opening", "craft", "maker market", "zine", "workshop"]`; `excludeKeywords`: `["burlesque", "film", "movie", "screening", "cinema", "vhs", "short films", "comedy", "improv", "stand-up", "standup", "comedy open mic", "drag", "circus", "aerial", "variety", "poetry", "spoken word", "slam", "reading", "writer", "book launch", "storytelling"]`; `allowedDomains`: `["eventbrite.com"]`

4. **`scenes/drag-circus/sources.json` (`drag-circus` — Drag & Circus):**
   - `host-of-sparrows` (`claude_browser`): `url`: `https://www.hostofsparrows.com/` — 3000 Cutshaw Ave, Richmond, VA 23230; aerial & circus showcases; `allowedDomains`: `["eventbrite.com", "buytickets.at", "ticketspice.com", "zeffy.com"]`
   - `godfreys-rva` (`claude_browser`): `url`: `https://godfreysva.com/` — 308 E Grace St, Richmond, VA 23219; drag brunch & drag shows; `allowedDomains`: `["eventbrite.com", "exploretock.com", "opentable.com", "square.site"]`
   - `fallout-rva` (`claude_browser`): `url`: `https://www.falloutrva.com/` — 117 N 18th St, Richmond, VA 23223; drag, circus, and variety shows; `allowedDomains`: `["eventbrite.com", "etix.com", "ticketweb.com"]`
   - `outrva-drag` (`claude_browser`): `url`: `https://outrva.com/events` — Richmond, VA; drag, circus, aerial, and queer variety shows (excluding burlesque-only shows already in `burlesque`); `allowedDomains`: `["eventbrite.com", "etix.com", "buytickets.at", "zeffy.com", "godfreysva.com"]`
   - `gallery5-drag` (`squarespace_json`): `url`: `https://gallery5arts.org/calendar`, `feedUrl`: `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["drag", "circus", "aerial", "variety"]`; `excludeKeywords`: `["burlesque", "film", "movie", "screening", "cinema", "vhs", "short films", "comedy", "improv", "stand-up", "standup", "comedy open mic"]`; `allowedDomains`: `["eventbrite.com"]`
   - `firehouse-drag` (`squarespace_json`): `url`: `https://www.firehousetheatre.org/events`, `feedUrl`: `https://www.firehousetheatre.org/events?format=json` — 1609 W Broad St, Richmond, VA 23220; `includeKeywords`: `["drag", "circus", "aerial", "clown", "sideshow"]`; `excludeKeywords`: `["burlesque"]`; `allowedDomains`: `["ludus.com", "eventbrite.com"]`

5. **`scenes/lit/sources.json` (`lit` — Spoken Word & Lit):**
   - `fountain-bookstore` (`claude_browser`): `url`: `https://www.fountainbookstore.com/events` — 1312 E Cary St, Richmond, VA 23219; `allowedDomains`: `["eventbrite.com", "bookshop.org"]`
   - `shelf-life-books` (`claude_browser`): `url`: `https://shelflifebooksrva.com/events` — 2913 W Cary St, Richmond, VA 23221; `allowedDomains`: `["eventbrite.com", "bookshop.org"]`
   - `small-friend-books` (`claude_browser`): `url`: `https://www.smallfriend.org/events.html` — 1 N Lombardy St, Richmond, VA 23220; readings, zine launches, poetry nights; `allowedDomains`: `["eventbrite.com"]`
   - `poe-museum-lit` (`tribe_events`): `url`: `https://poemuseum.org/`, `feedUrl`: `https://poemuseum.org/wp-json/tribe/events/v1/events` — 1914 E Main St, Richmond, VA 23223; `includeKeywords`: `["poetry", "reading", "author", "book club", "book launch", "lecture", "writing", "storytelling"]`; `allowedDomains`: `["eventbrite.com", "zeffy.com"]`
   - `richmond-zine-fest` (`claude_browser`): `url`: `https://www.richmondzinefest.org/` — Richmond, VA; `allowedDomains`: `["eventbrite.com", "studiotwothree.org"]`
   - `gallery5-lit` (`squarespace_json`): `url`: `https://gallery5arts.org/calendar`, `feedUrl`: `https://gallery5arts.org/calendar?format=json` — 200 W Marshall St, Richmond, VA 23220; `includeKeywords`: `["poetry", "spoken word", "slam", "reading", "writer", "book launch", "storytelling"]`; `excludeKeywords`: `["burlesque", "film", "movie", "screening", "cinema", "vhs", "short films", "comedy", "improv", "stand-up", "standup", "comedy open mic", "drag", "circus", "aerial", "variety"]`; `allowedDomains`: `["eventbrite.com"]`

*(Zero-overlap precedence rule for shared multi-scene feeds: Gallery5 enforces strict precedence `film > comedy > drag-circus > lit > makers` — every lower-priority source's `excludeKeywords` is a superset of all higher-priority sources' `includeKeywords` plus `"burlesque"`, so any hybrid title like `"Cinema Variety"` routes to exactly one scene (`film`) with zero cross-scene duplication. Poe Museum enforces strict precedence `lit > makers` identically. Enforced structurally by a config-invariant test in `tests/test_feed_json.py` that loads all 5 `scenes/<slug>/sources.json` files and fails CI if any upstream `includeKeywords` entry is missing from any downstream `excludeKeywords`.)*

*(Residual security note on `ClaudeBrowserDriver`: multi-tenant ticketing hosts like `eventbrite.com`, `buytickets.at`, `zeffy.com`, and `square.site` remain allowed so Claude can follow venue ticket links for prices; `ClaudeBrowserDriver` mitigates this via `AGENT_BROWSER_CONTENT_BOUNDARIES=1`, `ACTION_POLICY` default-deny, untrusted-data prompt framing, `AGENT_BROWSER_SESSION` per-run isolation, and `validate_events` output checks.)*

### 2.4 Hybrid Structured Feed Driver (`rva_calendar_core/drivers/feed_json.py`)

Zero-dependency stdlib driver implementing `FeedJsonDriver`:

- **Dedicated direct `http.client.HTTPSConnection` fetch policy (zero `urllib` proxy/redirect-drain/socket-lifetime traps, strictly separate from ticket destination `allowedDomains`):**
  - Fetch target is `feed_url = source.get("feedUrl") or source["url"]`.
  - Allowed fetch host is strictly `extract_host(feed_url)` (stripping leading `www.`, permitting apex ↔ `www.` of that source's own host only; ticket platforms in `allowedDomains` are NEVER fetched by `FeedJsonDriver`).
  - Uses `http.client.HTTPSConnection` directly (never `urllib.request`), so environment proxy variables (`HTTP_PROXY`/`HTTPS_PROXY`) are NEVER consulted and connection/response lifetimes remain explicitly owned in `try: resp = conn.getresponse(); ... finally: if resp is not None: resp.close(); conn.close()`.
  - **Explicit bounded redirect loop (`MAX_REDIRECTS = 5`, zero intermediate body drain):** Handles `301`, `302`, `303`, `307`, `308` explicitly in a loop: on a redirect status, immediately closes BOTH `resp.close()` and `conn.close()` in `finally:` WITHOUT reading/draining the redirect response body (eliminating `urllib`'s unbounded `http_error_302` `fp.read()` and ensuring detached responses close the underlying socket immediately), resolves relative `Location` via `urljoin`, enforces `scheme == "https"` on **every** hop (no `https → http` downgrade), requires every hop's `extract_host` to equal `extract_host(feed_url)`, and aborts after `MAX_REDIRECTS = 5`.
  - **Connection-time global-unicast IP validation + TLS hostname verification:** Custom `_PinnedHTTPSConnection(http.client.HTTPSConnection)` subclass resolves `(host, port)` via `socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)` under the remaining per-source deadline, checks **every** returned address by family (`ip = ipaddress.ip_address(sockaddr[0]); if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None: ip = ip.ipv4_mapped` — never accessing `.ipv4_mapped` on an `IPv4Address`) and requires `ip.is_global and not (ip.is_multicast or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified)` (explicitly rejecting multicast since Python sets `is_global=True` on multicast!). On `connect()`, iterates through all validated addresses (dual-stack safe, matching `socket.create_connection` fallback) using the remaining deadline as the socket timeout, refreshes `sock.settimeout(remaining)` immediately before `ssl_ctx.wrap_socket(...)`, and wraps the connected socket with `ssl.create_default_context()` (`check_hostname=True`, `verify_mode=ssl.CERT_REQUIRED`, `server_hostname=host`).
  - **End-to-end deadline & response bounds (`_DeadlineSocket` + `io.RawIOBase`):** Enforces a true wall-clock monotonic deadline (`DEADLINE_SECONDS = 45`) across every single low-level I/O syscall (DNS, connect, TLS handshake, HTTP status/headers in `HTTPResponse.begin()`, and chunked/un-chunked response body reads):
    - **Bounded self-recovering DNS thread cap:** DNS resolution runs inside a `threading.Thread(..., daemon=True)` pushing its result into a `queue.Queue(maxsize=1)` awaited with `q.get(timeout=remaining)` (raising `ScrapeError` on timeout without blocking interpreter shutdown). A thread-safe per-driver in-flight counter caps active DNS worker threads at `MAX_STUCK_DNS_THREADS = 2` (incremented under a lock before thread start when `< MAX_STUCK_DNS_THREADS`, failing fast with `ScrapeError` if full, and decremented in the worker thread's `finally:` so the counter recovers automatically when a slow resolver returns).
    - **Ref-counted `_DeadlineSocket` + `_DeadlineRawIO(io.RawIOBase)` (survives `HTTPConnection.getresponse()` detach on `Connection: close`, zero `EBADF` / `_decref_socketios` hazards):** `_PinnedHTTPSConnection.connect()` wraps the verified `SSLSocket` in `_DeadlineSocket(sock, deadline)` holding an explicit reference count (`_refs = 1` for the connection) whose `recv`, `recv_into`, `send`, `sendall` compute `remaining = self._deadline - time.monotonic()`, raise `TimeoutError("fetch deadline exceeded")` if `<= 0`, and call `self._sock.settimeout(remaining)` BEFORE every low-level syscall. `_DeadlineSocket.makefile(mode="rb", buffering=...)` increments `_refs += 1` and returns `io.BufferedReader(_DeadlineRawIO(self))` (an `io.RawIOBase` implementing `readable() -> True`, `readinto()` delegating to `_DeadlineSocket.recv_into()`, and idempotent `close()` decrementing `_refs`). `_DeadlineSocket.close()` idempotently decrements `_refs`, closing the underlying `SSLSocket` ONLY when `_refs == 0`. Thus when `HTTPConnection.getresponse()` detaches and calls `self.close()` on `Connection: close` (`will_close=True`), the underlying TLS socket stays open for the entire body read and is closed cleanly when our `finally:` calls `resp.close()` and `conn.close()` on success, error, or redirect.
    - Cumulative body bytes are capped at `MAX_RESPONSE_BYTES = 5 * 1024 * 1024` during `resp.read(65536)` chunked reading (never trusting `Content-Length`), sending `Accept-Encoding: identity`, `Connection: close`, and an explicit `User-Agent`.
  - **Per-run fetch memoization:** One `FeedJsonDriver()` instance caches immutable raw response `bytes` by exact request URL in memory during a run (parsing JSON fresh per consumer so shared feeds like `gallery5arts.org/calendar?format=json` and `poemuseum.org/wp-json/tribe/events/v1/events` are fetched only once per `scrape_native.py` invocation and can never cross-mutate cached dicts).
  - **Fail-closed error handling:** Any `(OSError, TimeoutError, ValueError, TypeError, RecursionError, UnicodeDecodeError)` or unexpected payload shape (`payload` not a `dict`, `events` not a `list`, or Squarespace missing BOTH `"upcoming"` and `"items"`) raises `ScrapeError` so `run_pipeline` isolates that source via 14-day fallback (never treating a non-event JSON response as a clean empty scrape!).
- **Required provenance & shared parsing rules (BOTH `tribe_events` and `squarespace_json`):**
  - Every emitted row sets `"source": source["id"]`, `"sourceUrl": source["url"]` (human-facing page, never raw JSON), `"status": "confirmed"`, `"registrationStatus": "unknown"`, `"instructor": None`.
  - **Word-boundary keyword filtering (applied identically to BOTH parsers):** If `source.get("includeKeywords")` is non-empty, require at least one phrase matching `re.search(rf"\b{re.escape(kw)}\b", haystack, re.I)` across `title + " " + description + " " + " ".join(tags)`. If `source.get("excludeKeywords")` is non-empty, drop the item if any phrase matches via the same word-boundary regex.
  - **URL resolution & priority (identical across both parsers):**
    1. All candidate URLs are resolved via `urljoin(source["url"], raw)` and **re-checked** with `is_safe_http_url(u) and host_allowed(extract_host(u), allowed_hosts)` (rejecting protocol-relative `//evil.example/x`, non-HTTP schemes, and disallowed hosts).
    2. Priority order: (a) first safe allowed URL extracted from event HTML body whose host matches `TICKETING_DOMAINS` (imported from `rva_calendar_core.merge`), (b) event's own canonical `url` / resolved `fullUrl` if safe & allowed, (c) `source["url"]` (human-facing calendar URL).
  - **Cost parsing:** Extracts explicit dollar prices (`$15`, `$20 adv / $25 door`) or whole-word `"Free"`/`"No cover"` (excluding non-ticket discount phrases like `$5 off`), emitting both `cost` (`""` if unknown) and `costValue` (lowest finite non-negative float or `None`).
- **`tribe_events` specifics:**
  - Appends `start_date=<today in America/New_York>&per_page=50` to `feed_url`; follows `next_rest_url` ONLY if `https` and exact `extract_host(next_rest_url) == extract_host(feed_url)`, up to `MAX_PAGES = 5`.
  - Guards `venue = item.get("venue") if isinstance(item.get("venue"), dict) else {}` and `cost_details = item.get("cost_details") if isinstance(item.get("cost_details"), dict) else {}`.
  - Parses `start_date` / `end_date` (`YYYY-MM-DD HH:MM:SS`) into `date` (`YYYY-MM-DD`), `startTime` (`HH:MM`), `endDate` (when multi-day), `endTime` (`HH:MM`); omits `startTime`/`endTime` when `item.get("all_day")` is truthy.
  - Unescapes all text fields with `clean_text` (stripping HTML tags from `excerpt`/`description`).
- **`squarespace_json` specifics:**
  - Requires `"upcoming" in payload or "items" in payload` (otherwise raises `ScrapeError`); selects `payload["upcoming"]` if `"upcoming" in payload` else `payload["items"]` (an explicit `"upcoming": []` yields `[]`, never falling back to past `items`).
  - Skips any item lacking integer/float epoch-ms `startDate`. Converts `startDate` / `endDate` (epoch ms) into `America/New_York` (`date`, `startTime`, `endDate`, `endTime`), emitting `endTime` only when strictly after `startDate` (or on a later `endDate`).
  - Uses `item.get("location")` address fields when present, falling back to `source["location"]` / `source["address"]`.

### 2.5 Native Scene Runner, `aggregate.py`, `scenes/manual-events.json` & Single-Writer `breezy` Sync

- **`scenes/registry.py`:**
  - Exports `NATIVE_SCENES` (`film`, `comedy`, `makers`, `drag-circus`, `lit`) with `VerticalConfig(profile=Profile(slug, _ARTS_STATUSES, True, True), root=REPO_ROOT / "scenes" / slug, data_subdir="data", sources_file="sources.json", cache_dir_override=REPO_ROOT / ".cache" / "native" / slug, write_feeds=False, merge_mode="replace", default_cache_ttl_hours=36, ...)`.
  - Exports `ALL_SCENES` (all 8 canonical scene slugs, labels, short names) and the shared native `ClaudeBrowserDriver` prompt template carrying the ticket-page price lookup, `agent-browser get attr @eN href` + `open` + `wait --load networkidle` + `snapshot`, direct-ticket-URL preference, and graceful secondary-page fallback rules.
- **14-day expiry & valid-empty publishing under `merge_mode="replace"` (`rva_calendar_core/cache.py`, `validate.py`, `pipeline.py`):**
  - `rva_calendar_core/cache.py` adds `is_fallback_expired(last_success_at, now_utc, max_age_days=MAX_FALLBACK_AGE_DAYS) -> bool`, returning `True` ONLY when `parse_timestamp(last_success_at)` is non-`None` AND `now_utc - recorded > timedelta(days=max_age_days)` (distinguishing proven age-expired fallbacks from missing `lastSuccessAt` or recent snapshots with no active rows).
  - `rva_calendar_core/validate.py` adds optional `accounted_sources: set[str] | None = None` to `validate_events` / `_regression_errors`, excluding rows whose `row.get("source") in accounted_sources` from both `before` and `after` active-event counts before evaluating the `before -> 0` and `>50%` drop guards.
  - Under `merge_mode="replace"`, `run_pipeline` passes `accounted_sources` containing ONLY sources whose current run either (a) succeeded cleanly with 0 rows (`health_status[sid] == "empty"` and `error is None`), or (b) failed after its recorded fallback timestamp exceeded `MAX_FALLBACK_AGE_DAYS` (`health_status[sid] == "failed"` and `is_fallback_expired(recorded, now_utc)`).
  - Result: both **partial accounted expiry** (e.g., 4 prior rows drop to 1 healthy row because a 3-event source expired past 14 days) AND **all-empty accounted expiry** (even alongside another failed source that never had rows) publish cleanly, while any unexplained drop from a healthy `"ok"` source (`4 -> 1`) or from a failed source with missing/recent `lastSuccessAt` STILL trips the regression guard and leaves existing data untouched. Existing verticals (`merge_mode=None`) pass `accounted_sources=None` with zero behavioral change.
- **`scripts/scrape_native.py`:**
  - CLI: `--scene <slug|all>` (default `all`), `--sources <comma-list>`, `--structured-only`, `--browser-session <name>`, `--force`, `--allow-regression`, `--stats`, `--clear-cache`, `--dry-run` (clones config into a `TemporaryDirectory` with `geocoder=None`, writing nothing to `scenes/*/data/` or `.cache/`).
  - **Per-run `agent-browser` daemon isolation:** Accepts `--browser-session <name>` strictly matching `^rva-native-[a-zA-Z0-9_-]{1,52}$` (rejecting `"default"`, bare `"rva-native"`, and arbitrary names with exit code 2; defaulting to `f"rva-native-{os.getpid()}-{secrets.token_hex(4)}"` for ad-hoc CLI runs), passes `session=session_name` to `ClaudeBrowserDriver` (so both `browser_env` and per-source `_close_browser()` target ONLY `--session <session_name>`, never touching `"default"`), and in a `finally:` block runs `agent-browser --session <session_name> close` (best-effort with bounded timeout, ignoring non-zero if no browser was launched).
  - **Per-scene crash isolation:** Iterating `--scene all` catches unexpected per-scene exceptions, logs to stderr, continues remaining scenes, and exits non-zero only if every targeted scene failed.
  - **Safe partial runs (`--structured-only` / `--sources`):**
    - `--scene all --sources id1,id2` resolves each ID across the 5 native scenes (raising `ValueError` on unknown IDs) and runs only scenes containing at least one selected ID.
    - `--structured-only` selects only `driver in ("tribe_events", "squarespace_json")` sources per scene; scenes with 0 structured sources are skipped cleanly (never passing an empty `only_sources` set).
    - For skipped sources under `only_sources`, `run_pipeline` preserves both `"ok"` and non-expired `"cached-fallback"` prior rows and preserves their `health.json` entries (subject only to normal expiration/dedup inside `replace_dedup`, pinned with unit tests).
  - Uses one shared `Geocoder(cache_path=REPO_ROOT / ".cache" / "native" / "geocode.json", seed_venues_path=REPO_ROOT / "site" / "data" / "venues.json")` (omitted in `--dry-run`).
- **`scenes/manual-events.json` schema & ingest contract:**
  - Git-tracked JSON file `{"events": [...]}` (shipped initially as `{"events": []}`) for human-moderated one-off community shows across any of the 8 scenes.
  - Row schema: `scene` (required, one of the 8 canonical slugs), `title` (required), `date` (required `YYYY-MM-DD`), `location` (required), `address` (required), plus optional `startTime`, `endDate`, `endTime`, `cost`, `costValue`, `url`, `description`, `tags`, `neighborhood` (validated against `NEIGHBORHOOD_IDS` as an explicit Step 0 override in `classify_neighborhood`), `lat`/`lng` (optional Richmond-metro floats merged into `site/data/venues.json` under `venueKey` so one-off venues appear on the Leaflet map without CI geocoding), `source` (defaults to `"manual"`), `sourceUrl` (defaults to `"https://rva-arts-hub.netlify.app/"`), and optional `dance`-scene fields (`danceStyles`, `eventType`, `level`, `status`).
  - **Dance-scene manual enrichment (preserving legacy `dance` validator contract):** Before invoking `PROFILES["dance"]` in `scripts/aggregate.py`, manual rows with `scene == "dance"` require explicit `startTime` (`HH:MM`, never fabricated) and enrich omitted dance-only fields with schema-valid defaults (`url = row.get("url") or row.get("sourceUrl")`, `description = row.get("description") or row.get("title")`, `danceStyles = row.get("danceStyles") or ["other"]`, `eventType = row.get("eventType") or "social"`, `level = row.get("level") or "all-levels"`, `status = row.get("status") or "confirmed"`). `rva_calendar_core`'s `PROFILES["dance"]` and validator contract remain untouched.
  - **Ingest & isolation in `scripts/aggregate.py`:**
    - Unreadable/malformed `scenes/manual-events.json` logs a warning and degrades gracefully to `[]` at runtime (while strict CI tests validate the committed file).
    - Expired rows (`not is_active_at(e, day_start)`) are dropped automatically without error.
    - Each row is validated per-row against its target scene's `Profile` object (`source_allowed_domains=None` so one-off venues work, while `is_safe_http_url` still strictly requires `http(s)` URLs); invalid rows warn and skip individually without aborting any scene.
    - Valid manual events merge **within their own scene** via per-scene `dedup_and_merge` (never merging across distinct scenes, so legitimate same-venue/same-time events in different scenes never collide!).
- **`scripts/aggregate.py` updates:**
  - Reads existing 3 `VERTICALS` (`burlesque`, `dance`, `figure-drawing`) per `--mode` (`local`/`remote`/`auto`), reads the 5 `NATIVE_SCENES` from `REPO_ROOT / "scenes" / slug / "data"`, passing each native scene's `Profile` object (from `scenes/registry.py`) into `validate_events`.
  - **Bootstrap vs empty vs failed semantics (preserving the all-failed guard):**
    - Missing `scenes/<slug>/data/events.json` at bootstrap is treated as uninitialized (`status="empty"`, `events=[]`, `sources=[]`) and does NOT count as a healthy scene for the all-failed guard (`scripts/aggregate.py:376-378` still aborts without writing if all 3 external verticals fail and zero native data files exist).
    - Missing per-scene `venues.json` or `health.json` degrades gracefully.
    - If a native scene's `health.json` shows all configured sources `"failed"` and `events` is empty, `aggregate.py` reports scene `status="failed"`.
    - `site/app.mjs` Source Health view renders `"empty"` as an informational neutral badge (`No upcoming events`, not an error), and `aggregate.py` always emits valid 0-event `calendar-<scene>.ics` and `feed-<scene>.xml` for all 8 scenes.
  - Updates `HUB_DESCRIPTION` in `scripts/aggregate.py` AND the hardcoded 3-scene description in `netlify/lib/ics-render.mjs:130` to `"Indie arts events across Richmond, VA."` (tested in `tests/test_dynamic_ics.mjs`).
- **Single-writer `breezy` updater (`scripts/update_native.py`) & `.github/workflows/update-hub.yml`:**
  - **Strict directory ownership, interrupted-run recovery & fenced publish/rollback:**
    - `breezy` runs `scripts/update_native.py` (Python entrypoint — NOT a bash script calling a short-lived Python lock helper!) inside a dedicated clone `/Users/breezy/sites/rva-arts-hub-native` (leaving `/Users/breezy/sites/rva-arts-hub` 100% read-only for `com.rva-arts-hub-core.sync` and the 3 vertical repos). Both the LaunchAgent plist (`WorkingDirectory=/Users/breezy/sites/rva-arts-hub-native`) and `scripts/update_native.py` (`REPO_ROOT = Path(__file__).resolve().parent.parent; os.chdir(REPO_ROOT)`) anchor paths to the dedicated clone root.
    - Holds `with PipelineLock(REPO_ROOT / ".cache/native-update.lock", stale_seconds=10800) as lock:` (exact `stale_seconds` keyword from `rva_calendar_core/lock.py:31`, held by the live Python process for the full pull → scrape → stage → fenced commit/push lifecycle).
    - **Per-owner unique browser session lifecycle & orphan reaping:** Each updater run mints its own unique session name `run_session = f"rva-native-{os.getpid()}-{secrets.token_hex(4)}"` and records it in `.cache/native/active-session.json` inside `lock.run_fenced(...)`. On startup inside `PipelineLock`, if `.cache/native/active-session.json` holds a prior session name matching `^rva-native-[a-zA-Z0-9_-]{1,52}$`, `update_native.py` runs best-effort `agent-browser --session <prior> close` to reap any daemon orphaned by a prior hard kill/power loss before writing `run_session`. Because every lock owner has a distinct session name, an expired prior owner's `finally:` closing its own `run_session` can NEVER interfere with a successor owner's session! `update_native.py` launches `scrape_native.py --browser-session <run_session>` in its own process group (`start_new_session=True`), terminates the process group (`os.killpg` SIGTERM → grace → SIGKILL) on the 7200s timeout, closes ONLY its own `<run_session>` in `finally:`, and clears `.cache/native/active-session.json` ONLY inside `lock.run_fenced(...)` (plus `AGENT_BROWSER_IDLE_TIMEOUT_MS="600000"` as defense in depth for any detached child).
    - **Explicit stale stage-dir reaping (`.cache/` is gitignored):** On startup inside the lock, explicitly deletes any stale `.cache/native/stage-*` directories via Python `shutil.rmtree` (not `git clean -fd`, which skips `.gitignore`d `.cache/`).
    - Sets `GIT_TERMINAL_PROMPT=0` on all git subprocesses; preflight asserts branch is `main`, runs `git fetch origin main`, and checks `git status --porcelain` plus `origin/main..HEAD`:
      - If any dirty/untracked paths or unpushed commits are **strictly confined** to `scenes/(film|comedy|makers|drag-circus|lit)/data/(events|health|venues)\.json`, and any unpushed local commit subject starts with `"Update native scene data "`, treat them as leftovers from an abruptly killed prior updater run and recover cleanly via `lock.run_fenced(...)` running `git reset --hard origin/main && git clean -fd -- scenes/*/data`.
      - If ANY dirty/untracked path or unpushed commit touches paths outside `scenes/*/data/` (e.g., an unexpected manual edit in the dedicated clone), fail loud and exit non-zero without clobbering.
    - Runs `git pull --ff-only origin main` and records `base_sha`.
    - Runs `scrape_native.py --browser-session <run_session>` across all 5 native scenes under a hard subprocess wall-clock timeout of `7200` seconds (2h, strictly below `stale_seconds=10800`). If `git status --porcelain -- scenes/*/data` is empty, exits `0` cleanly.
    - Copies generated files matching `^scenes/(film|comedy|makers|drag-circus|lit)/data/(events|health|venues)\.json$` to `.cache/native/stage-<pid>`, checking `stat.S_ISREG(os.lstat(path).st_mode)` (aborting on any symlink) and copying with `shutil.copyfile`.
    - Executes the publish phase inside `lock.run_fenced(...)` (`rva_calendar_core/lock.py:85-91`, guaranteeing lock token ownership is re-verified under flock before modifying the checkout/committing/pushing): runs `git fetch origin main`, verifies `git diff --name-only <base_sha>..origin/main -- scenes/*/data` is empty (aborting cleanly if upstream concurrently edited native data), runs `git reset --hard origin/main` + `git clean -fd -- scenes/*/data` (advancing working tree cleanly over any `site/data` commit with zero reverse diffs!), copies staged files back, stages only existing staged paths, verifies every staged entry in `git diff --cached --raw` is mode `100644` and matches the strict regex, guards with `git diff --cached --quiet`, commits `"Update native scene data YYYY-MM-DD"`, and runs `git push origin main` (never `--force`, never auto-rebase).
    - **Fenced rollback (never clobbers a new lock owner):** In `try/finally`: deletes ONLY this run's `.cache/native/stage-<pid>` via `shutil.rmtree`, and on any exception (other than `LockHeldError`) attempts checkout cleanup ONLY inside `lock.run_fenced(...)` (catching `LockHeldError` and exiting cleanly without touching the working tree if lock ownership was lost after `stale_seconds`).
  - **Schedule:** Mon, Wed, Fri at **`03:00` local** (`America/New_York`) — 4h 45m before `07:45` core sync and 5h before `08:00` vertical scrapes, with `cacheTtlHours: 36` so every Mon/Wed/Fri run refreshes cleanly.
  - **`.github/workflows/update-hub.yml`, `deploy.yml` & `_deploy-pages.yml`:**
    - `update-hub.yml` triggers on daily cron (`0 14 * * *`), `workflow_dispatch`, and `push` to `main` with `paths: ['scenes/*/data/**', 'scenes/manual-events.json']` (guarding `if: github.actor != 'github-actions[bot]'` and `github.ref == 'refs/heads/main'`).
    - Adds `concurrency: { group: "update-hub", cancel-in-progress: false }`, checks out `ref: main` (latest `main`), and wraps `git push origin HEAD:main` in a bounded 3-attempt retry loop (`git fetch origin main && git reset --hard origin/main`, re-running `aggregate.py --mode remote` before recommitting on non-ff push) for eventual recovery under concurrent pushes (if all 3 attempts fail under continuous branch movement, the workflow exits non-zero and the next push, daily schedule, or manual dispatch catches up).
    - **Intentional Pages latest-`main` policy (removing dead caller `ref` inputs):** `.github/workflows/_deploy-pages.yml` removes `inputs.ref` and unconditionally checks out `ref: main` inside its serialized `concurrency: { group: "pages", cancel-in-progress: false }` workflow. Both callers (`deploy.yml` and `update-hub.yml`) guard `if: github.ref == 'refs/heads/main'` (so manual `workflow_dispatch` from a non-`main` branch cannot silently publish `main`) and drop the obsolete `commit_sha` output / `with: { ref: ... }` arguments. `tests/test_site_safety.py:238-264` is updated from the old caller-`ref` assertions to assert latest-`main` checkout, `pages` concurrency serialization, `main`-ref guards on both callers, and `update-hub.yml` concurrency + retry structure.

---

## 3. Deterministic Neighborhood Classification & Filter

### 3.1 Canonical Neighborhood Registry (12 Neighborhoods)

Defined in hub-local `hub_lib/neighborhoods.py`, mirrored verbatim in `site/filter-engine.mjs` (`NEIGHBORHOODS`, `NEIGHBORHOOD_IDS`) and `#submit-form` `<select name="neighborhood">` in `site/index.html`, verified by 3-way parity tests:

| Slug | Display Label |
|---|---|
| `arts-district` | Arts District & Downtown |
| `scotts-addition` | Scott's Addition |
| `the-fan` | The Fan |
| `museum-district` | Museum District |
| `carytown` | Carytown |
| `manchester` | Manchester |
| `shockoe` | Shockoe Bottom & Slip |
| `church-hill` | Church Hill & East End |
| `northside` | Northside & Lakeside |
| `near-west-end` | Near West End |
| `southside` | Southside & Forest Hill |
| `greater-rva` | Greater RVA |

### 3.2 Deterministic Classification Algorithm (`classify_neighborhood`)

Run in `scripts/aggregate.py` after `ingest_venues` produces the merged coordinate table. Every event in `site/data/events.json` receives `"neighborhood": "<slug>"` (or `""` when unclassified):

0. **Explicit manual override:** If `event.get("neighborhood")` is already a valid slug in `NEIGHBORHOOD_IDS` (e.g., from `scenes/manual-events.json`), keep it.
1. **Street-only landmark & known-venue lookup (exact normalized match):**
   - Extracts street-only key (normalized text before the first comma, e.g., `"200 w marshall st"`) plus normalized `location` name.
   - Explicit mappings for all seed and border venues:
     - `arts-district`: Gallery5 (`200 w marshall st`), Firehouse Theatre (`1609 w broad st`), Coalition Theater (`8 w broad st`), ICA (`601 w broad st`), 1708 Gallery (`319 w broad st`), Sandman (`401 e grace st`), Godfrey's (`308 e grace st`), Ember (`309 e broad st`), Basement (`300 e broad st`), Greater Richmond Convention Center (`403 n 3rd st`)
     - `scotts-addition`: Strangeways Brewing (`3110 w leigh st`), Veil Brewing (`1509b belleville st`), Blue Bee Cider (`4811 bethlehem rd`), Hardywood (`2410 ownby ln`), Richmond Triangle Players (`1300 altamont ave`)
     - `museum-district`: VMFA (`200 n arthur ashe blvd`), Host of Sparrows (`3000 cutshaw ave`)
     - `the-fan`: VisArts (`1812 w main st`), Small Friend (`1 n lombardy st`)
     - `carytown`: Byrd Theatre (`2908 w cary st`), Shelf Life Books (`2913 w cary st`), Révéler (`3108 w cary st`), Babe's of Carytown (`3166 w cary st`)
     - `manchester`: Basic City (`212 w 6th st`), Crescent Collective (`1800 decatur st`), Studio Two Three (`109 w 15th st`), Art Works (`320 hull st`)
     - `shockoe`: Poe Museum (`1914 e main st`), Fountain Bookstore (`1312 e cary st`), DreamHaus (`110 n 18th st`), Fallout (`117 n 18th st`), Grandstaff & Stein (`2113 e main st`)
     - `northside`: Scrap RVA (`322 w brookland park blvd`)
2. **Coarse/city-only address guard (prevents downtown centroid poisoning):**
   - If the event matched no Step 1 landmark AND its address has no street number (no digit in the street portion, e.g., `""`, `"Richmond, VA"`, `"TBA"`, `"Online"`, `"Various"`): **skip Step 3 polygons** and proceed only to Step 4 explicit text check (returning `""` for bare `"Richmond, VA"`).
3. **Inner-city Richmond polygon partition (11 polygons, tested in deterministic order):**
   - Uses geocoded `(lat, lng)` from `venues[event["venueKey"]]` with standard ray-casting + inclusive boundary-edge handling.
   - The 11 inner-city polygons (`arts-district`, `scotts-addition`, `the-fan`, `museum-district`, `carytown`, `manchester`, `shockoe`, `church-hill`, `northside`, `near-west-end`, `southside`) partition the central Richmond test grid (`[37.50..37.59, -77.52..-77.40]`, verified in `tests/test_neighborhoods.py` against all seed venues, known boundary streets, and outer metro coordinates).
4. **Word-boundary address text & unambiguous outer-RVA fallback:**
   - Word-boundary regex over `address + " " + location`: apostrophe-insensitive `\bscotts?\s+addition\b`, `\bcarytown\b`, `\bshockoe\b`, `\bmanchester\b`, `\bchurch\s+hill\b`, `\bthe\s+fan\b` (never bare `"fan"`), `\barts\s+district\b`, `\bjackson\s+ward\b`, `\bmuseum\s+district\b`, `\bbrookland\s+park\b`, `\bforest\s+hill\b`.
   - Outer municipalities (`\b(henrico|glen\s+allen|short\s+pump|midlothian|chesterfield|mechanicsville|ashland|bon\s+air|sandston|petersburg|chester|colonial\s+heights)\b`) and unambiguous outer ZIPs (`23060`, `23112`, `23113`, `23114`, `23226`, `23228`, `23229`, `23233`, `23235`, `23236`, `23238`, `23294`) → `"greater-rva"`. (Ambiguous multi-neighborhood urban ZIPs `23219`/`23220`/`23221`/`23223`/`23230` are NOT mapped by ZIP alone.)
5. **Outer metro coordinate fallback:**
   - Only if a street-numbered address has valid `(lat, lng)` outside the 11 city polygons AND inside the Greater RVA metro box (`37.25 <= lat <= 37.80` and `-77.75 <= lng <= -77.15`), return `"greater-rva"`. Otherwise return `""`.

### 3.3 Shared Browser & `/calendar.ics` Filter Contract (`?neighborhood=...`)

- **Parameter & `Netlify-Vary`:**
  - `SUPPORTED_ICS_PARAMS` in `site/filter-engine.mjs`:
    `["scenes", "scene", "neighborhood", "maxCost", "cost", "venue", "tag", "q", "event", "download"]`
  - `netlify/functions/calendar-ics.mjs` derives `Netlify-Vary` directly from `SUPPORTED_ICS_PARAMS`.
  - Downstream audit: `netlify/lib/ics-render.mjs:130` updates its hardcoded 3-scene calendar description to `"Indie arts events across Richmond, VA."`; `netlify/functions/calendar-ics.mjs`, `scripts/gh-pages-redirect/redirect.js`, and `.github/workflows/update-hub.yml` contain no hardcoded 3-scene lists.
- **Parsing (`parseQueryState`):**
  - Strictly case-sensitive key `neighborhood` AND strictly lowercase exact-matched slug values after `.trim()` (mirroring `scenes` — non-canonical casing like `Carytown` is ignored, never echoed by `buildCanonicalQuery`).
  - Enforces a raw length cap `MAX_NEIGHBORHOOD_CHARS = 240` BEFORE `.split(",")` (mirroring `MAX_TAG_CHARS`), comma-merges repeated `neighborhood` params, filters to `NEIGHBORHOOD_IDS`, and deduplicates in canonical `NEIGHBORHOOD_IDS` order.
- **Filtering (`filterEvents`):**
  - Defaults `neighborhoods = []` so direct callers like `filterEvents([event], { q })` work unchanged.
  - When `neighborhoods.length > 0`, includes only events where `neighborhoods.includes(event.neighborhood || "")`.
  - Single-event `?event=<key>` lookups in `/calendar.ics` continue bypassing collection filters (including `neighborhood`).
- **Frontend wiring (`site/app.mjs`):**
  - Wires `neighborhoods` through ALL paths: `defaultFilters()`, `readUrl()`, `syncUrl()` (`history.replaceState` + `popstate` restore), `updateFilterInputs()`, `renderFilters()`, `reset-filters` visibility, `renderTicket()` (feed query/count/summary), and `showOnMap(event)` (clears `filters.neighborhoods` when hiding the target event).
  - **`<select id="neighborhood">` single-vs-multi contract:**
    - Populated with `"All neighborhoods"` (`value=""`) plus every neighborhood present in active-scene events (`<Label> (<count>)`).
    - When `filters.neighborhoods.length > 1` (deep-linked multi-neighborhood URL, regardless of match count): injects **one** synthetic combined `<option value="<slug1>,<slug2>"><Label 1> + <Label 2></option>` and selects it.
    - When `filters.neighborhoods.length === 1` and that slug has 0 matches in active scenes: injects one synthetic `<option value="<slug>"><Label> (0)</option>` and selects it.
    - Changing `<select id="neighborhood">` to `""` sets `filters.neighborhoods = []`; changing to a single slug sets `[val]`; keeping the combined option preserves the multi-neighborhood array.
  - Event cards & Event Detail modal render neighborhood labels via `textContent` only (zero HTML sinks).

---

## 4. Community "Submit a Show / Venue" Flow (Netlify Forms)

### 4.1 Static HTML Markup (`site/index.html`) & CSS (`site/style.css`)

- Trigger buttons:
  - `.masthead-top`: `<button type="button" id="open-submit" class="button">Submit a show</button>`
  - `<footer>`: `<button type="button" id="footer-submit" class="button ghost">Submit a show or venue</button>`
- Static `<dialog id="submit-modal" aria-labelledby="submit-title">` directly in `site/index.html` containing `<form id="submit-form" name="event-submission" method="POST" data-netlify="true" netlify-honeypot="bot-field">` (omitting a duplicate static hidden `form-name` input; JS sets `params.set("form-name", "event-submission")` explicitly on submit, and non-JS form posts get Netlify's build-injected `form-name`):
  - Honeypot `<p class="hp-field" aria-hidden="true"><label>Leave this blank <input type="text" name="bot-field" tabindex="-1" autocomplete="off"></label></p>`, visually hidden via `.hp-field` in `site/style.css` (`position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip-path: inset(50%); border: 0;`) — asserted in `tests/test_site_safety.py`.
  - First visible text input is `title` (`required maxlength="140"`, used as Netlify UI submission summary title), followed by `submissionType` (`Single show / event`, `Recurring venue / calendar`), `scene` (exact 8 canonical scene options + `other`), `date`, `startTime`, `venue`, `neighborhood` (`""` Not sure + exact 12 canonical neighborhood options), `cost`, `url` (`type="url" maxlength="500"`), `notes` (`<textarea maxlength="1000">`, used as Netlify summary body), and `email` (optional).
  - Hidden `<input type="hidden" name="subject" value="RVA Indie Arts submission (%{submissionId})">` for email notifications (documented as client-settable, treated as untrusted display text).
- **CSP hardening (`site/index.html`):** Add `form-action 'self'` to `<meta http-equiv="Content-Security-Policy">` and assert it in `tests/test_site_safety.py`.

### 4.2 Client Submission & Moderation Policy (`site/app.mjs`)

- Intercepts `submit` on `#submit-form` with an `inFlight` boolean guard:
  - Validates `title.trim()` is non-empty and, if `url.trim()` is non-empty, `isSafeHttpUrl(url.trim())` is `true` (showing an inline error in `#submit-status` via `textContent`).
  - On non-Netlify preview origins (`file:` or `*.github.io`), displays a plain message pointing to `https://rva-arts-hub.netlify.app/`.
  - Builds `const params = new URLSearchParams(new FormData(form)); params.set("form-name", "event-submission");` and posts via `fetch("/", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: params.toString() })`.
  - Disables the submit button while in flight and **always re-enables it in `finally`** so a visitor can submit a second item without reloading.
  - On `res.ok`: resets form and displays `"Thanks! Your submission was sent for review."` in `#submit-status`. On error: keeps inputs intact and shows a retry message.
- **Spam & moderation guardrails:** Netlify Akismet provides spam filtering behind the honeypot (quota exhaustion remains a documented residual risk of free public forms). Submissions **never auto-publish**; maintainers review titles and external URLs before adding approved one-off shows to `scenes/manual-events.json` or adding new recurring venues to `scenes/<slug>/sources.json`.

---

## 5. 8-Scene Playbill UI Ergonomics

- **Scene chip strip (`#scene-chips`):**
  - Renders an **`All`** chip followed by the 8 scene chips (`Burlesque`, `Social Dance`, `Figure Drawing`, `Indie Film`, `Comedy & Improv`, `Makers & Galleries`, `Drag & Circus`, `Spoken Word & Lit`), each with its live event count and WCAG AA risograph stamp color via CSS classes/variables in `site/style.css` (zero inline `style` attributes).
  - **Accessible toggle & solo semantics:**
    - When all 8 scenes are active: **`All`** has `aria-pressed="true"` and all 8 individual chips have `aria-pressed="false"`.
    - Clicking any unpressed scene chip sets `aria-pressed="true"` on that chip and `aria-pressed="false"` on **`All`** (1-click soloing when coming from `All`, or adding when already in a subset).
    - Clicking a pressed scene chip toggles it to `aria-pressed="false"`; when 0 individual chips remain pressed, when all 8 individual chips become pressed, or when **`All`** is clicked, state normalizes back to the canonical `All` state (`All` `aria-pressed="true"`, all 8 chips `aria-pressed="false"`, `scenes` param dropped from the URL).
  - Filter edits update the URL via `history.replaceState` (`syncUrl()`) and restore cleanly on `popstate` (`readUrl()`).
- **Metadata & SEO:** Updates `<meta name="description">`, masthead `.dek`, `HUB_DESCRIPTION` in `scripts/aggregate.py`, `netlify/lib/ics-render.mjs`, `AGENTS.md`, and `.site/project.md` (synced into `personal-site` at delivery).

---

## 6. Testing, Verification & Rollout

### 6.1 Automated Tests
- **Python (`python3 -m unittest discover -s tests -v`):**
  - `tests/test_neighborhoods.py`: Step 0 manual override, Step 1 landmark overrides (including Host of Sparrows, Strangeways, all `23220` landmarks), central Richmond grid (`[37.50..37.59, -77.52..-77.40]`) + boundary edges + outer metro points, coarse `"Richmond, VA"` returning `""`, word-boundary text (`"Tiffany"` not matching `the-fan`, `"Scotts Addition"` matching `scotts-addition`), outer municipality/ZIP fallbacks, and exact parity with `site/filter-engine.mjs`.
  - `tests/test_feed_json.py`: `FeedJsonDriver` Tribe Events pagination + `"venue": []` + `"cost_details": []` + same-day/multi-day/all-day `HH:MM` parsing + `source`/`sourceUrl` provenance (using human `url`, not `feedUrl`); Squarespace `"upcoming": []` truthiness + missing both `upcoming`/`items` → `ScrapeError` + epoch-ms ET conversion + ticket-link priority + `//evil.example/x` `urljoin` rejection; word-boundary `includeKeywords`/`excludeKeywords` across both drivers with Gallery5 `"Cinema Variety"` + structural config-invariant disjointness test across all 5 `scenes/<slug>/sources.json` files (Gallery5 + Poe Museum); per-run immutable-bytes URL cache; real `HTTPConnection.getresponse()` happy-path test with `_DeadlineSocket` + `Connection: close` framing + >16 KiB body beyond initial buffer asserting full read AND underlying socket close after `resp.close()` + `conn.close()`; approved same-host HTTPS redirect verified to close both `resp` and `conn` (and underlying socket) without draining an oversized redirect body; SSRF/deadline guards (accepted IPv4-only, accepted IPv6-only, mixed-family rejection, IPv4-mapped IPv6 rejection, multicast IPv4/IPv6 rejection, non-HTTPS, `https→http` redirect downgrade, off-host redirect, off-host `next_rest_url`, multi-address fallback, env `HTTPS_PROXY` ignored, TLS hostname verification, bounded `read(MAX+1)` size cap, `_DeadlineSocket` + `_DeadlineRawIO` wall-clock enforcement on BOTH slow-drip headers and slow-drip chunked body, daemon-thread DNS timeout + `MAX_STUCK_DNS_THREADS` fail-fast cap + counter recovery after delayed return, malformed/deeply-nested JSON → `ScrapeError`).
  - `tests/test_native_scenes.py`: `scenes/registry.py` and all 5 `scenes/<slug>/sources.json` schema/domain validity; `ClaudeBrowserDriver(session=...)` `AGENT_BROWSER_SESSION` + `AGENT_BROWSER_IDLE_TIMEOUT_MS` injection, rejection of reserved `"default"` (and `scrape_native.py --browser-session` rejecting `"default"` and bare `"rva-native"`), per-source `_close_browser` targeting `--session <name>` (never default) vs default `session=None` preserving bare `agent-browser close`, plus `update_native.py` per-owner unique session minting, prior-session reaping, process-group timeout kill, and expired-owner isolation (old owner closing its own unique session never affects successor's session); `merge_mode="replace"` partial accounted expiry (`4 -> 1` when 3 come from an age-expired source), all-empty accounted expiry alongside a failed source that never had rows, and regression rejection for unexplained drops (`4 -> 1` from `"ok"`, `4 -> 0` from failed source with missing/recent `lastSuccessAt`); `--structured-only` preserving `"ok"` + `"cached-fallback"` browser events and `health.json`; `--dry-run` non-writing proof; `Geocoder(cache_path=..., seed_venues_path=...)` normalized seeding + isolation; per-scene exception isolation in `--scene all`; `scenes/manual-events.json` schema/geo/expiry/per-row-isolation + explicit `is_safe_http_url` & non-overwriting `lat`/`lng` check + valid `dance` manual-event fixture + per-scene (never cross-scene) dedup; `update_native.py` interrupted-run recovery + stale `.cache/native/stage-*` reaping, non-data dirty-tree refusal, symlink rejection via `os.lstat`, fenced publish AND fenced rollback (`LockHeldError` never resets/cleans new owner's checkout), and clean reset across push/no-op/error paths; and `aggregate.py` bootstrap-absence vs all-failed guard + 8-scene ICS/RSS emission.
  - `tests/test_site_safety.py`: programmatic WCAG `>= 4.5:1` contrast check for all 16 `--stamp-*` colors in `site/style.css`, `.hp-field` CSS rule presence, CSP `form-action 'self'`, static Netlify Form markup (`data-netlify="true"`, `netlify-honeypot="bot-field"`), 3-way parity of `#submit-form` `<select>` options against Python `SCENES`/`NEIGHBORHOODS`, updated `WorkflowTest` assertions for `_deploy-pages.yml` latest-`main` checkout + `main`-ref guards on `deploy.yml`/`update-hub.yml` + `update-hub.yml` concurrency/retry, and existing zero-inline-script/zero-HTML-sink invariants.
- **Node (`node --test tests/*.mjs`):**
  - `tests/test_dynamic_ics.mjs`: `?neighborhood=` strict case-sensitive key + exact lowercase slug matching, `MAX_NEIGHBORHOOD_CHARS = 240` cap before split, `buildCanonicalQuery` never echoing non-canonical values, `Netlify-Vary` including `neighborhood`, `/calendar.ics?neighborhood=arts-district,scotts-addition` HTTP test, updated 8-scene `X-WR-CALDESC` assertion, `?event=` bypassing `neighborhood`, legacy `?scenes=burlesque` regression test, and cross-language parity with Python `SCENES` and `NEIGHBORHOODS`.
- **Syntax checks:** Fail-fast `node --check` loop on all 5 JS/MJS files.

### 6.2 Rollout & Live Verification Order
1. **Preflight:** Verify `netlify.toml` has no `skip_processing = true` or catch-all POST rewrite, verify `breezy` LaunchAgent PATH (`python@3.12`, `agent-browser 0.45.0`, `claude`), and enable Netlify Form Detection via `netlify-project-services-updater` (`operation: "update-forms"`, `forms: "enabled"`) on site `537a3fb1-87e9-41a4-a47d-ae0c96c18f54` (dashboard fallback: Netlify UI → Forms → Enable form detection + configure email notification).
2. **Build & cold diff verification:** Implement all tracks in parallel swarm worktrees, integrate onto `main`, and pass the cold cross-vendor diff verification panel (`swarm verdicts` exit `0`).
3. **Live native scrape & `breezy` provisioning:** Clone `/Users/breezy/sites/rva-arts-hub-native`, run `scripts/scrape_native.py` live across all 5 native scenes, push `scenes/*/data/*` so `update-hub.yml` aggregates `site/data/*` (verifying bot-triggered Netlify auto-deploy!), and bootstrap/kickstart-verify `/Users/breezy/Library/LaunchAgents/com.rva-arts-hub.native-scenes.plist` (Mon/Wed/Fri 03:00 local).
4. **Live production verification on `https://rva-arts-hub.netlify.app`:**
   - Verify all 8 scenes + neighborhood filter on `/` and `/calendar.ics?neighborhood=arts-district,scotts-addition` (`200`, `Netlify-Vary` includes `neighborhood`).
   - Verify Netlify Forms registers `event-submission`, submit a live end-to-end test POST from `/` verifying the stored submission appears via Netlify Forms API with expected title/notes (checking spam state), then delete the test submission.
5. **Portfolio sync:** Update `rva-arts-hub/.site/project.md` and sync into `personal-site` (`npm test && npm run check && npm run build`).
