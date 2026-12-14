# Dynamic Filtered ICS, Richmond Playbill Redesign, Deep-Linking & Dance Scraper Repair

**Date:** 2026-12-14
**Status:** Design approved; ready for spec debate
**Primary Repos:** `rva-arts-hub` (Netlify Hub + shared core), `rva-dance-calendar` (Playwright scraper repair + `breezy` scheduling), `rva-burlesque-calendar` & `rva-figure-drawing-calendar` (Hub banner URL update + `breezy` alignment), `personal-site` (manifest sync)

---

## 1. Goal & Scope

Make **RVA Indie Arts Hub** (`https://rva-arts-hub.netlify.app`) a complete, iconic single calendar for Richmond's indie arts scenes (Burlesque, Social Dance, Figure Drawing) with:

1. **Dynamic live-filtered `.ics` calendar subscriptions** served from a Netlify Function at `/calendar.ics` on the same origin as the Hub (e.g. `/calendar.ics?scenes=figure-drawing&maxCost=20`, `/calendar.ics?scenes=burlesque&venue=Gallery5`, `/calendar.ics?scenes=dance&tag=salsa`).
2. **Inline Subscribe UX right beside the filters** — always visible across List, Calendar, and Map views, updating live as filters change, with one-click `Subscribe` (`webcal://`), `Copy ICS URL`, `Copy view link`, and `RSS`.
3. **Expanded filters** — Scenes, Max Price (`Any`, `Free`, `Under $10`, `Under $20`, `Under $35`, custom `$`), Venue dropdown, Style/Tag dropdown, UI-only `When` window (`Tonight`, `This weekend`, `Next 7 days`, `This month`), and full-text Search (`q`).
4. **Full view & event deep-linking** — URL query params persist `?view=list|calendar|map|health`, `?month=YYYY-MM`, `?day=YYYY-MM-DD`, all active filters, and `?event=<uid>` (which opens a focused Event Detail `<dialog>` modal over the active view with `Copy event link`, `Download .ics`, `Add to Google Calendar`, and external venue link).
5. **Iconic visual redesign (Style 1 — Richmond Playbill / Risograph Broadsheet)** — warm newsprint paper (`#f6f0e4`), editorial serif masthead (`Fraunces`), crisp mono metadata (`IBM Plex Mono`), clean body (`Instrument Sans`), date-rail day blocks, risograph scene badges, perforated ticket-stub Subscribe strip, and a WCAG AA dark-mode toggle.
6. **GitHub Pages compatibility & redirect** — `seanperkins.github.io/rva-arts-hub/` redirects browser visits to `https://rva-arts-hub.netlify.app/` preserving query strings while continuing to serve `/data/*`. Legacy vertical site banners update to point to `https://rva-arts-hub.netlify.app/?scenes=<scene>`.
7. **Repair & re-schedule `rva-dance-calendar` on `breezy`** — diagnose and repair all 11 Playwright extractors against live venue pages, publish fresh December 2026+ dance events, and set up `breezy` (Python 3.12+ venv + Playwright Chromium + `rva-arts-hub` core + `rva-dance-calendar` + `com.rva-dance.update.plist` + pull latest burlesque & figure-drawing checkouts).

---

## 2. Architecture & Hosting

### 2.1 Netlify Deployment (`rva-arts-hub`)
- **Site hostname:** `https://rva-arts-hub.netlify.app` (connected to `seanperkins/rva-arts-hub` `main`, so daily `update-hub.yml` data commits trigger automatic redeploys).
- **`netlify.toml`** at repo root:
  ```toml
  "$schema" = "https://open-api.netlify.com/netlify.schema.json"

  [build]
    publish = "site"

  [functions]
    directory = "netlify/functions"
    node_bundler = "esbuild"
    included_files = ["site/data/events.json"]
  ```
  *(Zero build step and zero `node_modules` required: `site/` is static vanilla HTML/CSS/ESM, and Netlify's `esbuild` bundles `.mjs` functions directly.)*
- **GitHub Pages backward compatibility:**
  - `.github/workflows/_deploy-pages.yml` stages a `pages-dist/` directory containing `site/data/*` verbatim plus `scripts/gh-pages-redirect/index.html` and `scripts/gh-pages-redirect/redirect.js`.
  - Visiting `https://seanperkins.github.io/rva-arts-hub/?scenes=dance` immediately redirects via `redirect.js` (`window.location.replace("https://rva-arts-hub.netlify.app/" + location.search + location.hash)`) with a `<noscript>` `<meta http-equiv="refresh">` and visible link fallback.
  - Requests to `https://seanperkins.github.io/rva-arts-hub/data/*` continue serving static JSON/ICS/RSS with HTTP 200.
- **`HUB_SITE_URL` in `scripts/aggregate.py`:** Updated from `https://seanperkins.github.io/rva-arts-hub/` to `https://rva-arts-hub.netlify.app/` so RSS `<link>` and Atom `self` URLs point to the canonical Netlify host.

### 2.2 Canonical Event UIDs in `site/data/events.json`
- In `scripts/aggregate.py`:
  - Run `assign_canonical_uids(events, domain=HUB_DOMAIN, mode="hub", now_utc=now_utc, future_only=True)` **before** serializing `site/data/events.json` (and persist a lightweight `.cache/uid-registry.json` or deterministic assignment — wait: `aggregate.py` currently uses deterministic `hub` mode without external registry; keeping `assign_canonical_uids` on the sorted `events` list gives deterministic UIDs matching `calendar.ics` byte-for-byte!).
  - Attach `event["uid"] = uid` onto each feed-eligible event object in `events.json` (matching by exact object identity/index in `events` so duplicates disambiguate identically).
  - Non-feed-eligible events (TBA or tentative) keep `uid = None` (or omitted) and retain their deterministic `event["id"]`.
  - Every event's deep-link key (`eventKey(event)`) is `event.uid || event.id`. Query lookup `?event=<key>` matches `event.uid === key || event.id === key`.

---

## 3. Shared Filter & Dynamic ICS Contract

### 3.1 Single Shared Module (`site/filter-engine.mjs`)
To guarantee that the Hub UI event count and `/calendar.ics?...` return the **exact same events**, a single zero-dependency ES module (`site/filter-engine.mjs`) provides filter parsing, cost evaluation, venue/tag extraction, URL state building, and event matching. A companion zero-dependency ES module (`site/ics-render.mjs`) renders RFC 5545 `.ics` payloads.

- **Consumers:**
  - Browser: `<script type="module" src="app.js">` imports `./filter-engine.mjs` directly (`'self'` under CSP; zero inline scripts).
  - Netlify Function: `netlify/functions/calendar-ics.mjs` imports `../../site/filter-engine.mjs` and `../../site/ics-render.mjs` (bundled by `esbuild`).
  - Unit tests: `node --test tests/test_dynamic_ics.mjs` imports both modules directly.

### 3.2 Query Parameter Specification

| Parameter | Domain / Format | UI Behavior | `/calendar.ics` Behavior |
|---|---|---|---|
| `scenes` (alias `scene`) | Comma-separated subset of `burlesque`, `dance`, `figure-drawing` | Filters to selected scenes (omitted or invalid -> all scenes) | Same |
| `maxCost` | Non-negative number (`0` = Free, `10`, `20`, `35`, any `0 <= n <= 10000`) | Includes events with known `effectiveCost(e) <= maxCost` | Same |
| `cost` | `all`, `free`, `paid` (legacy alias; overridden if `maxCost` is set) | `free` -> `effectiveCost(e) === 0`; `paid` -> `effectiveCost(e) > 0` or paid text | Same |
| `venue` | Venue name string (case-insensitive trimmed match against normalized `location`, max 120 chars) | Exact case-insensitive match on event `location` (normalized whitespace) | Same |
| `tag` | Comma-separated tags (case-insensitive, OR-match across `tags`, `danceStyles`, `eventType`, `level`, max 10 tags) | Matches if event carries at least one listed tag | Same |
| `q` | Free text (trimmed, max 100 chars) | Case-insensitive substring across title, location, address, description, instructor, scene label, tags | Same |
| `event` | Single event `uid` or `id` (max 200 chars) | Opens Event Detail `<dialog>` over current view (even if other filters hide it) | Returns a single-event `.ics` containing **only** that event (ignores other filters; returns 404 if not found or TBA/tentative) |
| `when` | `all`, `tonight`, `weekend`, `week`, `month` | Filters on-page List/Calendar/Map views | **Explicitly ignored** so subscriptions stay evergreen |
| `view` | `list`, `calendar`, `map`, `health` | Selects active tab | Ignored |
| `month` | `YYYY-MM` | Selects calendar grid month | Ignored |
| `day` | `YYYY-MM-DD` | Selects active calendar day detail | Ignored |

### 3.3 Deterministic Cost Parsing (`effectiveCost(event)`)
1. If `typeof event.costValue === "number" && Number.isFinite(event.costValue) && event.costValue >= 0`, return `event.costValue`.
2. Otherwise inspect `String(event.cost || "").trim()`:
   - If empty or matches `see website|tba|unknown|varies|price not shown` without any dollar amount -> return `null` (unknown cost).
   - If matches `/\bfree\b/i` (and not `"free with $X cover"` where a `$` amount is required — specifically `^\s*free\b` or no `$` figure present) -> return `0`.
   - Extract all non-negative dollar amounts matching `/\$\s*(\d+(?:\.\d{1,2})?)/g`. If present, return the **minimum** dollar amount (e.g. `"$10–$20"` -> `10`, `"$15 suggested"` -> `15`, `"$300 (8-week series)"` -> `300`), since that is the lowest ticket/entry price to attend.
   - Otherwise return `null`.
3. When `maxCost` is active:
   - `maxCost === 0` matches events where `effectiveCost(e) === 0`.
   - `maxCost > 0` matches events where `effectiveCost(e) !== null && effectiveCost(e) <= maxCost` (events with unknown cost are **excluded** so *"under $20"* never leaks a $300 class or unknown-price gala!).

### 3.4 Netlify Function (`netlify/functions/calendar-ics.mjs`)
- **Route:** `export const config = { path: "/calendar.ics", method: ["GET", "HEAD"] };`
- **Data source:** Reads `site/data/events.json` bundled via `included_files = ["site/data/events.json"]`, resolving `path.resolve(process.cwd(), "site/data/events.json")` first (standard Netlify Lambda `/var/task` layout) with fallback to `fileURLToPath(new URL("../../site/data/events.json", import.meta.url))` (local/test), parsed once and memoized per isolate (zero per-request disk I/O or network fetch).
- **Eligibility & pruning:** Matches `rva_calendar_core/ics.py`:
  - Excludes `dateTBA === true`, `status === "tentative"`, `tentative === true`, missing/invalid `date`, and events that have already ended relative to current Richmond time (`America/New_York`) — **except** when `?event=<uid>` explicitly requests a specific event present in `events.json` (so single-event downloads still work on the day of an event).
- **RFC 5545 rendering (`site/ics-render.mjs`):**
  - Shared pure JS module implementing:
    - `VTIMEZONE` for `America/New_York` (exact match to `rva_calendar_core/ics.py`)
    - Deterministic `DTSTAMP` derived from `events.json`'s `lastUpdated`
    - `UID` from `event.uid` (falling back to deterministic hub UID if ever absent)
    - `DTSTART` / `DTEND`: all-day `VALUE=DATE` (`endDate + 1 day`), timed `TZID=America/New_York` with UTC `Z` fallback on ambiguous fall-back DST hours (computing exact America/New_York offset via `Intl.DateTimeFormat` and verifying DST transition behavior in unit tests!)
    - C0 / Unicode line-separator stripping (`\u0085`, `\u2028`, `\u2029`), RFC 5545 escaping (`\\`, `\;`, `\,`, `\n`), CRLF line endings, and **75-octet UTF-8 folding** without splitting multi-byte code points
    - `STATUS:CANCELLED` + `[CANCELLED]` summary prefix for cancelled events; `STATUS:TENTATIVE` for projected recurring events
    - Dynamic `X-WR-CALNAME` describing the active filters (e.g. `RVA Indie Arts — Figure Drawing, Under $20`, `RVA Indie Arts — Burlesque, Gallery5`, or `RVA Indie Arts Hub` when unfiltered), capped at 120 chars and RFC-escaped.
    - Safe `URL` property only for `http:`/`https:` URLs (and control-char stripped).
- **HTTP Headers & Security:**
  - `Content-Type: text/calendar; charset=utf-8`
  - `Content-Disposition: inline; filename="rva-indie-arts.ics"` (or `attachment; filename="<safe-slug>.ics"` when `?download=1` is passed by the single-event Download `.ics` button)
  - `Cache-Control: public, max-age=300`
  - `Netlify-CDN-Cache-Control: public, durable, s-maxage=900, stale-while-revalidate=3600` (automatically invalidated on every Netlify deploy)
  - `Netlify-Vary: query=scenes|scene|maxCost|cost|venue|tag|q|event|download` (explicitly included on **every** response so Netlify's CDN keys cache entries strictly on the 9 supported query params and ignores arbitrary cache-busting params like `utm_*` or `when`)
  - `X-Content-Type-Options: nosniff`
  - Reject oversized query strings (`> 2048` chars) with `400 Bad Request` (`text/plain`, `Cache-Control: no-store`, same `Netlify-Vary` header).
  - `HEAD` requests return status + headers with empty body.
  - Note on `?event=<uid>`: returns `404 Not Found` (`text/plain`, `Cache-Control: public, max-age=60`, same `Netlify-Vary` header) if UID is not found or not ICS-eligible (TBA/tentative).

---

## 4. Frontend UX, Playbill Visual Design & Deep-Linking

### 4.1 Visual Direction — Style 1: Richmond Playbill / Risograph Broadsheet
- **Palette (Light default — WCAG AA 4.5:1+ verified):**
  - Outer ground: `#ede4d3` (subtle halftone dot texture via CSS `radial-gradient`)
  - Broadsheet paper: `#f6f0e4`
  - Card surface: `#fcf9f2`
  - Primary ink: `#191512`, Secondary ink: `#5a5149`, Hairline: `#d4c8b6`
  - Scene ink stamps: Burlesque `#9e1b3b`, Social Dance `#552ea6`, Figure Drawing `#154ca8` (all `#fff` text >= 6.5:1 contrast)
- **Dark mode (`[data-theme="dark"]` — WCAG AA 4.5:1+ verified):**
  - Outer ground: `#12100e`, Broadsheet: `#1a1714`, Card: `#221e1a`, Ink: `#f4ede2`, Muted: `#beb4a6`, Hairline: `#3b342d`, Scene badges shifted for dark contrast (`#c93357`, `#7c56d9`, `#3273dc` with `#fff` or `#14100d` high-contrast text).
- **Typography:** `Fraunces` (editorial display headings), `Instrument Sans` (UI/body), `IBM Plex Mono` (dates, prices, tags, live ICS URL) via Google Fonts (`display=swap`) with refined local fallbacks (`"Iowan Old Style", Georgia, serif`, system sans, `ui-monospace`). CSP explicitly pins `style-src 'self' https://unpkg.com/leaflet@1.9.4/ https://fonts.googleapis.com` and `font-src 'self' https://fonts.gstatic.com`.
- **Layout highlights:**
  - Broadsheet masthead with edition metadata line (`RICHMOND, VIRGINIA • UPDATED …`), bold `RVA Indie Arts` serif headline, rotated circular RVA ink stamp (hidden on narrow mobile), and Dark/Light toggle.
  - List view uses **date-rail day groups** (`THU / 17 / DEC` stamp column on desktop, compact inline strip on mobile) with left scene-stripe cards, mono price pills, tag chips, `Share / Details` button, and venue external link.

### 4.2 Filter Bar & Inline Subscribe Ticket-Stub
- **Filter controls (inside `.control-deck`):**
  - **Scene chips** with live event counts (`Burlesque`, `Social Dance`, `Figure Drawing`)
  - **Max price** `<select>` (`Any price`, `Free ($0)`, `Under $10`, `Under $20`, `Under $35`, `Custom…`) — choosing `Custom…` reveals a compact numeric `$` `<input type="number" min="0" max="10000" step="1">` right beside it
  - **Venue** `<select>` dynamically populated from events matching the active scenes (sorted alphabetically or by count, showing count in parentheses, preserving any URL-supplied venue value)
  - **Style / Tag** `<select>` dynamically populated from tags/danceStyles/eventType of events matching the active scenes
  - **When** `<select>` (`All upcoming`, `Tonight`, `This weekend`, `Next 7 days`, `This month`) clearly labeled `page only`
  - **Search** `<input type="search">`
  - **Reset filters** button (visible only when any filter is non-default)
- **Perforated Ticket-Stub Subscribe Bar (directly inside `.control-deck`, beneath a dashed divider):**
  - Visible across **List**, **Calendar**, and **Map** views (the entire `.control-deck` hides only on the `Source health` tab).
  - Dynamically renders:
    - Human-readable feed summary: e.g. `Figure Drawing · Under $20 — 8 upcoming events` (count reflects ICS-eligible upcoming matches, i.e., ignoring `When` and excluding TBA/tentative, so the user knows the exact number of calendar events they're subscribing to!)
    - Inline note whenever `When` is non-`"all"`: `Date window ("This weekend") applies to this page only; calendar feed stays evergreen.`
    - Live canonical URL preview: `https://rva-arts-hub.netlify.app/calendar.ics?scenes=figure-drawing&maxCost=20` (with canonical parameter ordering: `scenes`, `maxCost`, `cost`, `venue`, `tag`, `q`)
    - Action buttons:
      1. **`Subscribe (.ics)`** (`webcal://rva-arts-hub.netlify.app/calendar.ics?...`)
      2. **`Copy ICS URL`** (copies `https://...` for Google Calendar "Add by URL", with `Copied.` aria-live confirmation)
      3. **`Copy view link`** (copies current full browser URL including `?view=...`, `?month=...`, `?day=...`, and all filters!)
      4. **`RSS`** (links to `data/feed-<scene>.xml` when 1 scene is selected, otherwise `data/feed.xml`)
  - Remove the legacy bottom `<section class="subscribe">`.

### 4.3 Full View & Event Deep-Linking
- **URL State (`parseState` / `syncUrl`):**
  - Syncs `view` (omitted when `list`), `month` & `day` (when `view === "calendar"`), `scenes`, `maxCost` / `cost`, `venue`, `tag`, `when`, `q`, and `event`.
  - Listens to `popstate` (and uses `pushState` when opening/closing an event modal or switching tabs, `replaceState` while typing search) so browser Back/Forward works naturally!
- **Event Detail Modal (`<dialog id="event-modal">`):**
  - Opens whenever `?event=<key>` is present on load or when clicking **`Share / Details`** on any event card (List view, Calendar day drawer, or Map popup).
  - Looks up `<key>` across **all loaded events** (`state.events`), not just `filteredEvents()`, so a shared event link always renders even if filters are active. If the UID is not found (e.g. an ended past show), shows a friendly non-fatal notice (`"This event has already ended or is no longer listed."`) with a button to clear and browse upcoming events.
  - Displays: scene pill, status tags (`Tentative`, `Expected (recurring)`, `Cancelled`), full formatted date & time range, cost, venue + full street address, tags, full description, and action buttons:
    - **Copy event link** (`https://rva-arts-hub.netlify.app/?...&event=<uid>`)
    - **Download `.ics`** (`/calendar.ics?event=<uid>&download=1` — hidden for TBA/tentative events)
    - **Add to Google Calendar** (RFC-safe UTC dates/times matching our verified vertical helper — hidden for TBA/tentative)
    - **Show on Map** (switches to `?view=map` and opens that venue's marker popup if geocoded!)
    - **Venue / Tickets link** (`externalLink(event.url)` if safe `http:`/`https:`)
  - Accessible: native `<dialog>.showModal()`, Escape key closes and removes `event` from URL, backdrop click closes, focus returns cleanly.

---

## 5. Dance Scraper Repair & `breezy` Deployment

### 5.1 Live Repair of `rva-dance-calendar`
- Inspect all 11 sources in `rva-dance-calendar/scripts/sources.json`:
  `dancespace`, `rvaswing`, `tadams`, `westendballroom`, `eventbrite`, `arthurmurray`, `rigbysjig`, `parkrva-salsa`, `parkrva-line`, `rvadance-fridays`, `rvadance-saturdays`.
- Run each extractor against its live venue website using `rva-dance-calendar/.venv/bin/python` (Playwright):
  - For any broken extractor (DOM/markup changed, URL moved, date parsing bugs from 2026->2027 rollover, or JS syntax/validation issues), diagnose the live page HTML, update the extractor (and `sources.json` `startUrl`/`navigation`/`allowedDomains` if a venue moved pages), and verify it passes `rva_calendar_core` strict validation (`validate_events(..., "dance", strict=True)`).
  - If any venue permanently shut down or discontinued dance events, verify before disabling/marking `bestEffort` or removing (never silently delete an active venue).
- Run the full pipeline (`scripts/run_pipeline.py`), verify fresh December 2026+ / January 2027 events, fresh `site/data/health.json`, geocoded `site/data/venues.json`, and updated ICS/RSS feeds; commit and push `rva-dance-calendar`.
- Re-run `rva-arts-hub/scripts/aggregate.py` so Social Dance immediately populates `rva-arts-hub/site/data/events.json` and `health.json`.

### 5.2 Scheduling & Core Alignment on `breezy`
- Currently on `breezy`:
  - Only system Python 3.9.6 is installed; `rva-burlesque-calendar` and `rva-figure-drawing-calendar` are older pre-migration checkouts; `rva-arts-hub` and `rva-dance-calendar` are not cloned yet.
- Provisioning steps on `breezy` (macOS):
  1. Install Python 3.12+ via Homebrew (`brew install python@3.12` or `python@3.13`) if not already present under Homebrew Cellar.
  2. Clone `seanperkins/rva-arts-hub` to `/Users/breezy/sites/rva-arts-hub` (provides `rva_calendar_core` sibling package for all three verticals!).
  3. Clone `seanperkins/rva-dance-calendar` to `/Users/breezy/sites/rva-dance-calendar`, create `/Users/breezy/sites/rva-dance-calendar/.venv` with Python 3.12+, install `requirements.txt` + `playwright install chromium`.
  4. Pull latest `main` in `/Users/breezy/sites/rva-burlesque-calendar` and `/Users/breezy/sites/rva-figure-drawing-calendar` (preserving/stashing any local untracked JSON artifacts cleanly, verifying `python3` in their LaunchAgents points to Python 3.12+ if needed).
  5. Install and load `/Users/breezy/Library/LaunchAgents/com.rva-dance.update.plist` (adapted with `/Users/breezy` paths, running Tue & Fri at 08:00, logging to `/Users/breezy/sites/rva-dance-calendar/logs/`).
  6. Add a `rva-dance-calendar/scripts/launchd/com.rva-dance.update.plist` template (or note `breezy` path) without breaking existing `LaunchdTests`.
  7. Run a live smoke check on `breezy` verifying all three vertical repos import `rva_calendar_core` cleanly and `rva-dance-calendar` runs headless Chromium successfully.

---

## 6. Testing, Verification & Rollout

- **Node unit tests (`rva-arts-hub/tests/test_dynamic_ics.mjs` via `node --test`):**
  - Filter parity: `scenes`, `scene` alias, `maxCost` (`0`, `10`, `20`, fractional, invalid/negative ignored), `cost=free|paid`, `venue` (case/whitespace normalization), `tag` (OR across `tags`/`danceStyles`/`eventType`/`level`), `q`, `when` ignored by ICS, `event` single-UID lookup & 404 on unknown/TBA.
  - `effectiveCost` parsing: numeric `costValue`, `"Free"`, `"$15"`, `"$10-$20"`, `"$300 (8-week series)"`, `"See website"`, `"Paid (price not shown)"`.
  - RFC 5545 output: `VTIMEZONE`, CRLF, 75-octet UTF-8 folding with multi-byte emoji/punctuation, escaping, injection payloads (`\r\nBEGIN:VEVENT`), cancelled/projected statuses, all-day multi-day events, DST spring-forward and fall-back ambiguous times, `HEAD` response, oversized query string 400.
  - URL state round-trip: `parseState` / `buildQuery` for `view`, `month`, `day`, `event`, `scenes`, `maxCost`, `venue`, `tag`, `when`, `q`.
- **Python unit tests (`rva-arts-hub/tests/`):**
  - `test_hub_aggregate.py`: `events.json` persists exact canonical `uid` matching `calendar.ics`; `HUB_SITE_URL` uses `https://rva-arts-hub.netlify.app/`.
  - `test_site_safety.py`: CSP matches Leaflet + Google Fonts hosts, no inline scripts/styles, no HTML string sinks (`innerHTML` etc.), no links to legacy vertical sites, GitHub Pages redirect workflow stages `site/data/*` + redirect page without modifying `site/index.html`.
- **CI (`.github/workflows/ci.yml`):** Run `python3 -m unittest discover -s tests -v`, `node --test tests/*.mjs`, and `node --check site/app.js site/filter-engine.mjs site/ics-render.mjs netlify/functions/calendar-ics.mjs`.
- **Live rollout:**
  - Create/link Netlify site `rva-arts-hub` -> `https://rva-arts-hub.netlify.app`, deploy, and verify with `curl`:
    - `GET https://rva-arts-hub.netlify.app/` -> 200 (Playbill Broadsheet HTML)
    - `GET https://rva-arts-hub.netlify.app/calendar.ics?scenes=figure-drawing&maxCost=20` -> 200 `text/calendar`, valid `BEGIN:VCALENDAR`...`END:VCALENDAR`, only figure-drawing events `<= $20`
    - `GET https://rva-arts-hub.netlify.app/calendar.ics?scenes=burlesque&venue=Gallery5` -> 200 `text/calendar`, only Gallery5 burlesque events
    - `GET https://rva-arts-hub.netlify.app/calendar.ics?event=<uid>&download=1` -> 200 single-event `attachment`
    - `GET https://seanperkins.github.io/rva-arts-hub/` -> 200 redirect HTML to `rva-arts-hub.netlify.app` + `/data/events.json` still 200
  - Update the 3 vertical sites' Hub banners & footer links from `seanperkins.github.io/rva-arts-hub/?scenes=...` to `https://rva-arts-hub.netlify.app/?scenes=...`.
  - Update `rva-arts-hub/.site/project.md` (`play: https://rva-arts-hub.netlify.app`) and sync into `personal-site`.
