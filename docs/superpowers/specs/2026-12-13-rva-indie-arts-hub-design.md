# RVA Indie Arts Hub & Shared Self-Healing Calendar Core — Design Specification (Rev 5)

Date: 2026-12-13
Status: Rev 5 (Final Spec Lock)
Primary Repo: `/Users/sean/sites/rva-arts-hub`
Migrated Consumer Repos:
- `/Users/sean/sites/rva-burlesque-calendar` (`https://seanperkins.github.io/rva-burlesque-calendar/`)
- `/Users/sean/sites/rva-dance-calendar` (`https://seanperkins.github.io/rva-dance-calendar/`)
- `/Users/sean/sites/rva-figure-drawing-calendar` (`https://seanperkins.github.io/rva-figure-drawing/`)

---

## 1. Purpose & Success Criteria

Unify Sean's three Richmond, VA indie arts calendars (**RVA Burlesque**, **RVA Dance**, and **RVA Figure Drawing**) onto one shared, tested, self-healing Python calendar core (`rva_calendar_core`) and publish a zero-build **RVA Indie Arts Hub** static site uniting all three scenes while keeping each vertical site independently deployable on its existing GitHub Pages URL and subscriber feed paths.

### Success Criteria
1. **Single source of truth (`rva_calendar_core`)**: Schema validation, active-window 50% regression guard, fail-closed URL scheme/domain safety, deterministic dedup/merge/recurring projection/pruning, TTL caching with legacy local-time cache migration & last-good per-source retention, deterministic health telemetry, Playwright+JS self-healing driver (lazy-imported), Claude+`agent-browser` tool-sandboxed cached driver, RFC 5545 idempotent ICS generator, deterministic XSS-safe RSS 2.0 generator, and Nominatim geocoder live in `/Users/sean/sites/rva-arts-hub/rva_calendar_core`.
2. **Existing calendar bugs fixed across all 4 sites**:
   - Deterministic `DTSTAMP` / `lastBuildDate` derived from `lastUpdated` (running ICS/RSS generation twice produces byte-identical output).
   - RFC 5545 **TEXT escaping & control-character stripping** (`\r`, C0 controls removed; `\`, `;`, `,`, `\n` escaped) followed by **UTF-8 octet** line folding (`<= 75` UTF-8 bytes per physical line, never splitting multi-byte UTF-8 characters).
   - **UTC-instant comparison & DST-safe effective end resolution** (`ZoneInfo("America/New_York")`): spring-forward (`2027-03-14 01:30 EST + 2h` -> `04:30 EDT`), fall-back (`2027-11-07 00:30 EDT + 2h` -> `01:30 EST fold=1` = `06:30Z`, compared in UTC so `06:30Z >= 05:45Z` is `True` and serialized as UTC `20271107T063000Z` per RFC 5545 §3.3.5), overnight rollover (`23:00` + 2h -> `+1d 01:00`, `19:00–02:00` -> `+1d 02:00`), and contradictory explicit `endDate == date` with `endTime <= startTime` rejected.
   - Collision-free deterministic ICS `UID` and RSS `guid`: assigned **once** on the canonical vertical event list before sub-feed slicing, persisted across refreshes by canonical occurrence key (including address discriminator) so removing a colliding peer never mutates a surviving event's UID, preserving `@rvaburlesque`, `@rvadance`, and `@rvafiguredrawing` for unambiguous occurrences, and including `scene` + venue/address in Hub feeds (`@rva-arts-hub`).
   - HTML-entity unescaping (`html.unescape`) on `title`, `location`, `address`, and `description` during normalization, paired with strict re-escaping (`html.escape`) when generating RSS descriptions.
3. **Zero subscriber breakage**:
   - Burlesque keeps `site/data/events.json`, `site/data/venues.json`, `site/data/calendar.ics`, `site/data/feed.xml`, plus gains `site/data/health.json`.
   - Dance keeps `site/data/events.json`, `site/data/venues.json`, `site/data/calendar.ics`, all 20 per-style/combo `site/data/calendar-*.ics`, `site/data/feeds.json` (`[{slug, name, file, count}]`), `site/data/feed.rss`, plus gains `site/data/health.json`, `scripts/notify.sh`, and `scripts/launchd/com.rva-dance.update.plist` (with `.venv/bin/python` + `~/.local/bin` PATH resolution in `update.sh`).
   - Figure Drawing keeps `site/data/events.json`, `site/data/calendar.ics`, `site/data/feed.xml`, positional CLI compatibility on `scripts/generate-ics.py` and `scripts/generate-rss.py`, plus gains `site/data/venues.json`, `site/data/health.json` (both staged in `update.sh`), `scripts/geocode.py`, and a Leaflet Map view tab in `site/`.
   - All three vertical sites add a subtle cross-link to the RVA Indie Arts Hub (`https://seanperkins.github.io/rva-arts-hub/`).
4. **RVA Indie Arts Hub (`rva-arts-hub/site/`) & Vertical Frontend Security Parity**:
   - Zero-build vanilla HTML/CSS/JS Hub with List, Calendar Grid, Leaflet Map (SRI-pinned `leaflet@1.9.4`, OSM `https://tile.openstreetmap.org/{z}/{x}/{y}.png`), and Source Health views; strict CSP `<meta>` policy matching exact pinned hosts; multi-scene/date/cost/search filters (URL query params validated against enum allowlists); combined + per-scene ICS/RSS feeds.
   - Strict XSS & link-safety invariants enforced **across Hub AND all 3 verticals**: eliminate all `innerHTML` (including `escapeHtml` helpers) and inline `onclick="window.open(...)"` in Burlesque and Figure Drawing `site/app.js`, enforce `http:`/`https:` URL scheme allowlist (`safeHref`) on every card AND map popup link across Hub + all 3 verticals (including `D/site/app.js:814,1081` and `B/site/app.js:701`), and set `target="_blank" rel="noopener noreferrer"` on every outbound link.
5. **Automated verification & CI**:
   - Zero-dependency stdlib `unittest` suites runnable everywhere via `python3 -m unittest discover -s tests -v` (also `pytest`-compatible), covering `rva-arts-hub` and all 3 migrated vertical repos offline.
   - GitHub Actions CI (`ci.yml`), Pages deploy (`deploy.yml`), and daily scheduled refresh (`update-hub.yml`) deploying the newly pushed `commit_sha` via reusable `_deploy-pages.yml` (`inputs.ref`), with per-job least-privilege permissions, shared `pages` concurrency group, and 40-char SHA-pinned actions.

---

## 2. Repository Layout & Packaging

### 2.1 `rva-arts-hub` Layout
```
rva-arts-hub/
├── pyproject.toml                   # Package metadata for rva-calendar-core (Python >= 3.11, stdlib-only core, optional [playwright])
├── README.md
├── AGENTS.md
├── .site/
│   └── project.md                   # Portfolio manifest (tagline <= 90 chars)
├── rva_calendar_core/
│   ├── __init__.py                  # Public exports (never imports playwright at top level)
│   ├── schema.py                    # Canonical normalization, profiles, unknown-key preservation, UTC effective-end resolution, URL/slug safety
│   ├── validate.py                  # 3-stage validator: syntax, per-event quarantine + standardized allowedDomains/geo checks, active-window 50% regression guard
│   ├── merge.py                     # Deterministic dedup, venue aliases, per-source tentative promotion, 4-week recurring projection, UTC effective-end pruning
│   ├── cache.py                     # mkstemp atomic IO, per-source TTL cache + legacy local-time scraper_cache.json migration, last-good fallback, UID registry
│   ├── health.py                    # Deterministic health report builder (immutable UTC timestamps only; no wall-clock ageHours persisted)
│   ├── ics.py                       # RFC 5545 idempotent ICS generator (TEXT escaping, 75-byte UTF-8 folding, VTIMEZONE + UTC fold=1, canonical UID map, multi-feed + feeds.json)
│   ├── rss.py                       # Deterministic RSS 2.0 generator (XML 1.0 control stripping, HTML-escaped descriptions, CDATA guard)
│   ├── geocode.py                   # Nominatim geocoder (1.1s rate limit, Richmond bias, atomic venues.json, shared normalize_venue_key)
│   ├── lock.py                      # Atomic mkdir lockfile with PID liveness + TTL stale-lock recovery
│   ├── pipeline.py                  # Single atomic vertical pipeline orchestrator (lock -> scrape -> merge -> validate -> stage -> atomic swap)
│   ├── cli.py                       # CLI entrypoints invoked via local bootstrap shims or installed package
│   └── drivers/
│       ├── __init__.py
│       ├── base.py                  # Driver protocol, BaseScraper/Event compat helpers, JSON-LD helpers, SourceRunResult
│       ├── claude_browser.py        # Tool-sandboxed Claude CLI (--tools "Bash" --allowedTools "Bash(agent-browser:*)" --strict-mcp-config --setting-sources local, empty temp cwd)
│       └── playwright_js.py         # Lazy-imported Playwright + page.route network containment + fail-closed node --check + refined deny-list + text-only 3-round repair loop
├── scripts/
│   ├── aggregate.py                 # Unified atomic Hub pipeline: local/remote ingest + re-validation + independent ancillary degradation + all feeds
│   ├── update_hub.sh                # Local/CI hub refresh wrapper
│   └── launchd/
│       └── com.rva-arts-hub.update.plist
├── site/
│   ├── index.html                   # Zero-build Hub UI (List, Calendar, Map, Health) with Leaflet 1.9.4 SRI + pinned CSP meta
│   ├── style.css                    # Editorial responsive light/dark CSS (WCAG AA contrast)
│   ├── app.js                       # Strict zero-innerHTML vanilla JS + Leaflet map (OSM apex tile URL) + relative-age Health view
│   └── data/
│       ├── events.json
│       ├── venues.json              # Merged geocoded venues keyed by normalize_venue_key(address)
│       ├── health.json              # Cross-scene & per-source health report (immutable timestamps only)
│       ├── feeds.json               # Array of {slug, name, file, count}
│       ├── calendar.ics
│       ├── calendar-burlesque.ics
│       ├── calendar-dance.ics
│       ├── calendar-figure-drawing.ics
│       ├── feed.xml
│       ├── feed-burlesque.xml
│       ├── feed-dance.xml
│       └── feed-figure-drawing.xml
├── tests/
│   ├── test_schema_validate.py
│   ├── test_merge.py
│   ├── test_ics_rss.py
│   ├── test_geocode_cache_health.py
│   ├── test_drivers.py
│   ├── test_hub_aggregate.py
│   └── test_site_safety.py          # Static XSS/onclick/href/SRI/CSP/tile-URL/workflow YAML + node --check verification
└── .github/workflows/
    ├── _deploy-pages.yml            # Reusable Pages deploy workflow (workflow_call, inputs.ref, concurrency group "pages", SHA-pinned actions)
    ├── ci.yml                       # Runs unittest + node --check (job permissions: contents: read)
    ├── deploy.yml                   # Calls _deploy-pages.yml on push to main
    └── update-hub.yml               # Daily cron + workflow_dispatch: Job 1 outputs commit_sha -> Job 2 calls _deploy-pages.yml with ref=commit_sha
```

### 2.2 Consumer Bootstrap Contract & Optional Dependencies
- Each vertical repo includes `scripts/_core_bootstrap.py` imported by every local script (`scrape.py`, `validate.py`, `merge.py`, `generate_ics.py`/`generate-ics.py`, `generate_rss.py`/`generate-rss.py`, `geocode.py`, `run_pipeline.py`).
- **Strict resolution precedence**:
  1. `RVA_CALENDAR_CORE_PATH` environment variable (explicit override — always wins in worktrees and tests).
  2. Already-importable installed `rva_calendar_core` package (e.g., `pip install -e ../rva-arts-hub` or tag/SHA-pinned git install in CI once published).
  3. Sibling `rva-arts-hub` checkout resolved from primary repository root (checking `Path(__file__).resolve().parents[2] / "rva-arts-hub"` AND walking up from git common-dir so linked `.worktrees/<name>` checkouts find sibling `rva-arts-hub`).
  4. Fail fast (exit non-zero) with an actionable error message if none is found.
- Shell scripts (`validate.sh`, `update.sh`) NEVER call bare `python3 -m rva_calendar_core`; they invoke local Python shims (`scripts/validate.py`, `scripts/run_pipeline.py`) that import `_core_bootstrap` first.
- `pyproject.toml` declares `dependencies = []` and puts `playwright` under `[project.optional-dependencies]`. `drivers/playwright_js.py` imports `playwright.sync_api` lazily inside its runtime scrape methods only.

---

## 3. Shared Data Contracts & Invariants

### 3.1 Canonical Event Schema, Normalization & UTC Effective End (`schema.py`)
Every vertical event preserves all 15 common core fields, its vertical-specific fields, AND any unknown extra keys (such as Burlesque's `tentativeReason`) round-trip without stripping:
- **Core fields (15)**:
  - `source: str` (must match slug regex `^[a-z0-9][a-z0-9_-]*$`)
  - `sourceUrl: str` (`http://` or `https://` URL with non-empty `netloc`)
  - `title: str` (non-empty, `html.unescape`, control-char stripped, whitespace-normalized)
  - `date: str | None` (`YYYY-MM-DD` real calendar date; `None` allowed ONLY when `dateTBA: true`)
  - `endDate: str | None` (optional `YYYY-MM-DD`, must be `>= date`)
  - `startTime: str | None` (`HH:MM` 24-hour `00:00`..`23:59`, or `None`)
  - `endTime: str | None` (`HH:MM` 24-hour `00:00`..`23:59`, or `None`)
  - `location: str | None` (`html.unescape`, trimmed)
  - `address: str | None` (`html.unescape`, whitespace collapsed)
  - `cost: str` (default `""`)
  - `costValue: float | int | None` (non-negative finite number or `None`)
  - `url: str` (`http://` or `https://` URL, or `""` only when profile allows; unsafe schemes like `javascript:`, `data:`, `vbscript:`, protocol-relative `//` are strictly rejected)
  - `description: str` (`html.unescape`, default `""`)
  - `status: str` (profile-scoped enum; default `confirmed`)
  - `registrationStatus: str` (`available | waitlist | closed | sold-out | unknown`, default `unknown`)
- **Vertical profiles**:
  - **Burlesque**: `tags: list[str]`, `instructor: str | None`, `tentative: bool` (optional), `dateTBA: bool` (optional), `tentativeReason: str` (optional, preserved). Allowed `status`: `confirmed | tentative | cancelled`. `default_allow_empty=True`, `allow_empty_url=True` (empty `""` `url` permitted, matching e.g. `outrva`; non-empty `url` must still pass `http`/`https` + domain allowlist).
  - **Figure Drawing**: `tags: list[str]`, `instructor: str | None`. Allowed `status`: `confirmed | tentative | cancelled`. `default_allow_empty=True`, `allow_empty_url=True`.
  - **Dance**: Required fields match existing `validate.sh` (`source`, `sourceUrl`, `title`, `date`, `startTime`, `location`, `address`, `url`, `description`, `danceStyles`, `eventType`, `level`, `status`). Allowed `status`: `confirmed | projected | cancelled`. Allowed `danceStyles`: the 18 existing styles. Allowed `eventType`: `class | social | workshop | performance`. Allowed `level`: `beginner | intermediate | advanced | all-levels`. Optional `recurring: bool`, `recurringSchedule: str | None`. `default_allow_empty=False` (unless `source.bestEffort == True`), `allow_empty_url=False` (non-empty `http`/`https` `url` strictly required).
- **Unified `tentative` model**: `schema.normalize_event()` synchronizes `status == "tentative"` and `tentative: true` and exposes a single `is_tentative(event)` predicate used everywhere.
- **Effective End Resolution (`resolve_effective_window(event, tz=ZoneInfo("America/New_York"), default_duration_hours=2)`)**:
  - Returns `(start_local, end_local, start_utc, end_utc)` (or `None` when `date is None` / `dateTBA: true`).
  - **All instant comparisons (pruning, active-window checks, overlap checks) compare `end_utc >= now_utc` strictly in UTC** — NEVER comparing two same-`ZoneInfo` datetimes directly, avoiding Python's `fold` equality trap on fall-back DST nights!
  - Rules:
    - If `startTime is None`: all-day event spanning `date` through `effective_end_date = endDate or date` (`end_local` = `23:59:59` NY on `effective_end_date`, `end_utc = end_local.astimezone(timezone.utc)`).
    - If explicit `endDate` is set and `endDate == date` and `endTime` is set and `endTime <= startTime`: **invalid contradictory endpoint** -> rejected in Stage 2 validation!
    - If `endDate is None` and `endTime` is set and `endTime <= startTime` (e.g., `19:00–02:00` or `23:00–01:00`): infer `effective_end_date = date + 1 day`, compute `end_local` in `America/New_York` (`fold=0`, or if `end_utc <= start_utc` on fall-back night, set `fold=1` so `end_utc > start_utc`).
    - If `startTime` is set and `endTime is None`: compute elapsed `default_duration_hours` via UTC (`start_utc = start_local.astimezone(timezone.utc); end_utc = start_utc + timedelta(hours=default_duration_hours); end_local = end_utc.astimezone(tz)`). Thus:
      - Spring-forward: `2027-03-14 01:30 EST` (`06:30Z`) + 2h -> `08:30Z` = `2027-03-14 04:30 EDT`.
      - Fall-back: `2027-11-07 00:30 EDT` (`04:30Z`) + 2h -> `06:30Z` = `2027-11-07 01:30 EST (fold=1)`. At `01:45 EDT` (`05:45Z`), `end_utc (06:30Z) >= now_utc (05:45Z)` is `True` (45 minutes remaining!).
      - Overnight: `2026-12-13 23:00 EST` + 2h -> `2026-12-14 01:00 EST`, surviving a `00:15` refresh!
- **Canonical Occurrence Discriminator & Hub `id`**:
  - `occurrence_discriminator(event)`: `normalize_venue_key(event.get("address") or "") + "|" + normalize_text(event.get("location") or "") + "|" + normalize_text(event.get("title") or "")` — includes BOTH address (street number) and venue name so two branches of one venue at different addresses always get distinct hashes!
  - Hub enrichment fields (overwritten exclusively by Hub `aggregate.py` from its own trusted registry): `scene`, `sceneLabel`, `verticalUrl`, `venueKey = normalize_venue_key(address)`, and `id = f"{scene}:{source}:{date or 'tba'}:{start_hhmm}:{sha1(scene + '|' + source + '|' + str(date) + '|' + str(startTime) + '|' + occurrence_discriminator(ev))[:8]}"`.

### 3.2 Validation, Standardized Domain Allowlist, Per-Event Quarantine & Active-Window Guard (`validate.py`)
Single standardized validator interface:
```python
validate_events(
    events: list[dict],
    profile: str,
    *,
    source_allowed_domains: dict[str, set[str]] | None = None,
    previous_events: list[dict] | None = None,
    now_utc: datetime | None = None,
    allow_empty: bool = False,
    allow_regression: bool = False,
    strict: bool = False,
) -> ValidationResult
```
1. **Stage 1 — Syntax & Structure**: Valid JSON; accepts top-level list (required when `--require-array` is passed, matching Dance `validate.sh`) or `{"events": [...]}` object. Rejects empty arrays unless `allow_empty=True` (default `True` for Burlesque & Figure Drawing per-source scrapes, `False` for Dance non-`bestEffort` sources and final merged feeds).
2. **Stage 2 — Per-Event Validation, Standardized `allowedDomains` & Quarantine**:
   - Validates profile fields, strict `http`/`https` URL parsing (non-empty `netloc`, no CR/LF), slug regex on `source` (`^[a-z0-9][a-z0-9_-]*$`), real calendar date + not >2 years ahead, and `resolve_effective_window` contradiction check.
   - **Standardized single config key `allowedDomains`** (in `sources.json`) / `allowed_domains` (in Python `SourceConfig`):
     - Vertical pipelines build `source_allowed_domains[src_id] = {extract_host(src.get("url") or src.get("startUrl"))} | {normalize_host(d) for d in src.get("allowedDomains", [])}` (stripping leading `www.`, exact or `.domain` subdomain suffix match — `evil-eventbrite.com` fails).
     - Each vertical's `sources.json` explicitly lists its legitimate external ticketing/venue hosts (e.g., `app.amilia.com`, `zeffy.com`, `buytickets.at`, `eventbrite.com`, `etix.com`, `dreamerfxstudios.com`, `dreamhausrva.com`, `ticketspice.com`, `scarletstarletrva.com`, `elliequinnpresents.square.site`, `linktr.ee`, `instagram.com`) so all valid live & cached non-shortener events pass cleanly. Open URL shorteners like `tinyurl.com` are NOT whitelisted in `allowedDomains` (preventing open-redirect allowlist bypass; note the single existing `richmond-cultureworks` `tinyurl.com/sadqueer` entry is intentionally quarantined and explicitly expected in the Burlesque live-data test).
     - Hub `--mode remote` passes `source_allowed_domains=None` (enforcing strict `http`/`https` scheme, non-empty `netloc`, no CR/LF, and full profile schema validation without needing vertical `sources.json`).
   - **Richmond-area geo check** (Dance profile): address must match Richmond-metro ZIP (`230xx`–`233xx`), Richmond-metro city names, or configured known venue names.
   - **Quarantine vs Strict**:
     - Default (`strict=False`): invalid events are quarantined in `ValidationResult.quarantined` (logged to `health.json`). Batch fails only on JSON/structural error, `0` valid events when `allow_empty=False`, or `len(quarantined) / total > 0.5`.
     - Strict (`strict=True`, used by Dance `validate.sh` and `playwright_js.py` repair acceptance gate): ANY invalid/quarantined event fails Stage 2 immediately so a half-broken LLM-repaired extractor can NEVER overwrite a production extractor!
3. **Stage 3 — Active-Window 50% Regression Guard**:
   - Filters `previous_events` and `new_events` to the **equivalent active window** (`is_active_at(ev, now_utc)` using UTC instant comparison `end_utc >= now_utc` or `dateTBA: true`; excludes `status == "projected"` when comparing pre-projection sets). Expired historical snapshots (such as Dance's 51 May–Sep 2026 rows) yield `prev_active_count = 0` and never deadlock fresh scrapes.
   - **Scope of Stage 3**: Applied at the merged vertical feed boundary for `allow_empty=True` profiles (Burlesque, Figure Drawing) so a small venue cleanly returning `[]` is not falsely blocked, and at both per-source (`allow_empty=False`) and merged feed boundaries for Dance.
   - Guard formula (matching Dance's existing `validate.sh` floor semantics):
     - If `prev_active_count > 0` and `new_active_count == 0`: **FAILS** unless BOTH `allow_empty=True` AND `allow_regression=True` (explicitly rejecting `1 -> 0`!).
     - If `prev_active_count >= 2` and `new_active_count < (prev_active_count // 2)`: **FAILS** unless `allow_regression=True` (`11 -> 5` passes, `11 -> 4` fails, `10 -> 5` passes, `10 -> 4` fails).

### 3.3 Deterministic Merge, Venue Aliases, Recurring Projection & UTC Pruning (`merge.py`)
1. **Normalization & Venue Aliases**:
   - `normalize_text`: `html.unescape`, lowercase, ordinal normalization, strip punctuation, collapse whitespace.
   - Configurable `venue_aliases: dict[str, str]` per profile (Burlesque maps `"basic city beer co"`, `"basic city beer co southside"`, `"basic city rva"` -> `"basic city beer co"`).
2. **Vertical-specific Dedup & Merge Modes**:
   - **Burlesque (`tentative_promote` mode)**:
     - **Explicit `covered_sources: set[str] | None = None` replacement boundary**: `pipeline.py` passes `covered_sources` containing all authoritatively completed sources for the run (including `"empty"` sources that cleanly returned `[]`), replacing existing confirmed entries of `covered_sources` ONLY where the event has NOT yet ended (`dateTBA: true` or `end_utc >= now_utc`), while preserving already-ended historical rows (`end_utc < now_utc`) AND untouched sources! Standalone `--merge-from` defaults `covered_sources=None` -> `{ev["source"] for ev in incoming}`.
     - Drops existing `is_tentative(ev)` (non-`dateTBA`) entries when a confirmed scraped event shares `(source, YYYY-MM)`.
     - Cross-source dedup key: `(date, canonical_location, startTime)` when both `date` and `location` are present; when `date is None` (`dateTBA: true`) OR `location is None`, appends `(source, normalize_text(title))` so distinct TBA or unlocated shows NEVER collapse into one! Confirmed always wins over tentative.
     - Past events are retained in Burlesque `events.json` (matching current behavior where `site/app.js` filters past events client-side).
   - **Figure Drawing (`replace_dedup` mode)**: Clean replace from fresh + fallback sources with the same `(date, canonical_location, startTime)` (plus `(source, normalize_text(title))` when `date` or `location` is None) dedup key, followed by UTC effective-end pruning.
   - **Dance (`dance_merge` mode)**: Accepts ONLY **per-run accepted source rows** (freshly scraped rows OR valid fallback snapshots within `max_fallback_age_days=14`; NEVER blind-rereads expired/failed `site/data/sources/*.json` snapshots from past months into projection!), deduplicates by `(date, startTime, street_number_or_canonical_location, normalized_title_key)` using `SOURCE_PRIORITY` (preferring `confirmed` over `projected`), runs 4-week recurring projection, and runs UTC effective-end pruning.
3. **Recurring Projection (Dance)**:
   - **Reserved keys BEFORE projection**: Collects dedup keys of BOTH `status == "confirmed"` AND `status == "cancelled"` events into `reserved_keys` BEFORE projecting, so a confirmed weekly event NEVER projects an active row on top of an explicit cancellation on a future date!
   - **Seeds**: ONLY accepted per-run rows with `recurring == True` AND `status == "confirmed"` seed projections (NEVER `cancelled`, `projected`, or expired/failed-source fallback rows!).
   - **Schedule grammar** (case-insensitive):
     - `every-<weekday>`
     - `every-other-<weekday>` (14-day parity anchored strictly to the seed event's confirmed `date`, matching `parkrva-salsa.js`)
     - `(1st|2nd|3rd|4th|first|second|third|fourth|last)-<weekday>` (matching `tadams.js`'s `1st-saturday`, `2nd-sunday`, `3rd-friday`, `4th-saturday` plus word aliases)
     - `(1st-and-3rd|2nd-and-4th|first-and-third|second-and-fourth)-<weekday>`
     - Unrecognized/ambiguous schedules (such as fallback `'weekly'` without a weekday) emit a warning and produce 0 projections (confirmed row kept as-is).
   - Projects up to `projection_weeks=4` ahead from injectable `reference_date` (`America/New_York` today).
4. **UTC Effective-End Pruning (Dance, Figure Drawing, and Hub)**:
   - Retains events where `dateTBA: true` OR `resolve_effective_window(ev).end_utc >= now_utc` (injectable `now_utc`). Burlesque preserves historical confirmed rows in `events.json` per its existing contract.
5. **Stable Sort**:
   - `(date or "9999-12-31", startTime or "", (location or "").lower(), (address or "").lower(), (title or "").lower(), source)`.

### 3.4 Atomic I/O, Legacy Cache Migration, Dance Authoritative Snapshots, UID Registry & Health (`cache.py`, `health.py`, `lock.py`)
- **Atomic writes**: `tempfile.mkstemp(dir=target.parent, prefix=".rva-tmp-", suffix=".tmp")`, UTF-8 write + flush + `0o644` chmod + `os.replace(tmp_path, target)`, temp cleanup on exception. All 4 repos' `.gitignore` include `.rva-tmp-*` and `*.tmp`.
- **Path safety**: Every source ID in `sources.json` validated against `^[a-z0-9][a-z0-9_-]*$`; all resolved cache/extractor/source paths verified via `Path.resolve().is_relative_to(base_dir.resolve())`.
- **Legacy Cache Migration (`cache.py`)**:
  - Transparently loads existing B/F `.cache/scraper_cache.json` entries (`{source, events, scraped_at, etag, last_modified, url}`). Because legacy `scraped_at` is naive local time (`datetime.now().isoformat()`), naive timestamps are interpreted in `ZoneInfo("America/New_York")` and converted to UTC (`Z`) rather than mislabeled as UTC! Maps `events` -> `events` & `last_good_events` and preserves `etag`/`last_modified`.
- **Anti-Cache-Poisoning, Empty Sources & Last-Good Fallback**:
  - `events -> last_good_events` is promoted ONLY after per-source validation passes (and when non-empty, or for `allow_empty=True` sources when the previous snapshot has no remaining active events).
  - For `allow_empty=True` profiles (Burlesque & Figure Drawing): a clean `[]` scrape with no error records `status: "empty"` (NOT `failed`)! Fallback triggers ONLY on scrape/validation error (or unexpected drop from a non-empty active snapshot when an error occurred).
  - For Dance: `site/data/sources/<id>.json` is the **authoritative per-source event snapshot** (overwritten only after passing validation), while `.cache/scraper_cache.json` or committed `site/data/health.json` supplies the recorded per-source `lastSuccessAt`. **NEVER fall back to filesystem `mtime`** (which resets to checkout time on a fresh `git clone`!).
  - **Strict `max_fallback_age_days=14` cap**: When falling back (both B/F cache and Dance cold-cache `site/data/sources/<id>.json`), require a recorded per-source `lastSuccessAt` from cache or committed `health.json` AND verify `now_utc - last_success_utc <= timedelta(days=14)`. If `lastSuccessAt` is absent OR older than 14 days (e.g., May 2026 rows on a December failure, or a fresh checkout with no recorded metadata), reject the fallback immediately (`status: "failed"`, 0 rows passed to merge/projection — preventing stale rows or fresh-mtime clones from seeding projections). Standalone `scripts/merge.py` applies the exact same 14-day freshness check! If within 14 days, filter fallback events to the active UTC window (`end_utc >= now_utc`); if `>= 1` active events remain, set `status: "cached-fallback"` and **preserve the original `lastSuccessAt`** (never resetting age on repeated fallbacks!). If `0` active events remain, downgrade to `status: "failed"`.
- **Persistent UID Registry (`cache.py` / `ics.py` / `pipeline.py`)**:
  - `assign_canonical_uids(events, ..., uid_registry=...)` is a pure helper shared by `ics.py` and `rss.py` using the exact same `dateTBA`/`tentative`/`future_only` filter. `pipeline.py` owns loading and atomically persisting `.cache/uid_registry.json` (pruning entries >60 days old) only after staging succeeds; standalone CLI invocations (`generate-ics.py`, `generate-rss.py`) remain stateless unless an explicit `--uid-registry` path is passed.
- **Deterministic Health (`site/data/health.json`)**:
  - Persists ONLY immutable UTC ISO8601 timestamps (`lastUpdated`, `lastSuccessAt`) — **NO wall-clock `ageHours` persisted**. Rewritten only when statuses, counts, or timestamps actually change.
- **Atomic Lockfile (`lock.py`)**: POSIX `os.mkdir(lock_dir)` + `meta.json` (`pid`, `started_at`); stale-lock recovery checks BOTH PID liveness (`os.kill(pid, 0)`) and TTL (`stale_seconds=3600`).

### 3.5 Sandboxed Dual Scraper Drivers & Self-Healing (`drivers/`)
1. **`drivers/claude_browser.py` (Burlesque & Figure Drawing)**:
   - Hardened CLI invocation neutralizing prompt injection on untrusted venue pages:
     - `--tools "Bash"` (removes `Read`, `Glob`, `Grep`, `Write`, `Edit`, `WebFetch`, `WebSearch` completely!)
     - `--allowedTools "Bash(agent-browser:*)"`
     - `--strict-mcp-config --mcp-config <empty_mcp_json>` (pointing to a valid temp JSON file `{"mcpServers": {}}`, blocking ALL user MCP servers!)
     - `--setting-sources local` (valid documented scope; paired with fresh empty temp `cwd` containing no `.claude/settings.local.json`, excluding user/project plugins & hooks)
     - `cwd=<fresh empty TemporaryDirectory>` (never the git repo!)
     - Prompt **inlines concise `agent-browser` CLI instructions** directly, explicitly forbids `file://` URLs and file-writing commands/flags (`screenshot`, `pdf`, `download`, output paths), and frames all fetched webpage text as untrusted data.
     - Residual risk documented: `agent-browser` itself can open arbitrary URLs or write files if an injected page bypasses prompt framing; mitigated by prompt prohibitions, isolated empty temp `cwd`, and strict schema/domain validation on output.
   - Configurable per-source timeout: default `timeout_seconds=300` (Burlesque profile default `600`, overridable per source via `timeoutSeconds` in `sources.json`), running in its own process group (`start_new_session=True`) with process-group `SIGTERM`/`SIGKILL` on timeout + `agent-browser close` in `finally`.
   - Uses `onecli run -- claude ...` when `onecli` is on PATH, else `claude ...`; runner callable is injectable for unit tests asserting exact `argv` and `cwd`.
2. **`drivers/playwright_js.py` (Dance & JS-extractor sources)**:
   - Lazily imports `playwright.sync_api` inside runtime methods only.
   - Per-navigation (`30_000ms`), per-`page.evaluate` (`10_000ms`), per-attempt repair timeout (`120s`), and per-source wall deadline (`540s` total — sufficient for initial extraction plus up to 3 repair rounds and re-extractions without starving later rounds).
   - **Runtime `page.route` network containment (applied on BOTH production AND repair runs)**: Attaches a Playwright `page.route("**/*", ...)` handler allowing `GET`/`HEAD` requests (document + static subresources needed by Wix/Squarespace) while aborting ALL mutating requests (`POST`/`PUT`/`PATCH`/`DELETE`) and off-origin `fetch`/`xhr`/`beacon` requests so neither production nor repaired extractors can exfiltrate data or render inconsistently between production and repair!
   - **Self-healing repair loop (`max_repair_rounds=3`)**:
     - Repair runner invokes Claude CLI **strictly zero-tool text-only**: `--tools "" --strict-mcp-config --mcp-config <empty_mcp_json> --setting-sources local`, `cwd=<fresh empty TemporaryDirectory>`, hard per-attempt timeout (`120s`), and untrusted-DOM framing.
     - **Three fail-closed gates before saving or promoting a repaired extractor**:
       1. **Fail-closed `node --check`**: Wraps as `(defaults) => {\n<body>\n}\n`; missing `node`, timeout, or non-zero exit **REJECTS** candidate.
       2. **Defense-in-depth static JS deny-list**: Rejects explicit navigation/exfil/eval sinks (`\b(window|document|self|globalThis)\.location\b`, `\blocation\.(href|assign|replace)\b`, `\bXMLHttpRequest\b`, `\bsendBeacon\b`, `\bimport\s*\(`, `\bWebSocket\b`, `\bEventSource\b`, `\beval\s*\(`, `\bFunction\s*\(`) — deliberately allows `const location = ...` and same-origin `fetch(...)` (so 11/11 existing Dance extractors pass!).
       3. **Strict schema validation**: Runs `validate_events(..., strict=True)` (zero quarantined events allowed!) after re-extracting under the same `page.route` containment.
     - Atomically overwrites `scripts/extractors/<id>.js` + updates `lastLearned` in `sources.json` ONLY after all 3 gates pass.
     - On exhaustion or timeout: original extractor file on disk is untouched, fallback reads `site/data/sources/<id>.json`, and the loop continues cleanly to the next source.

### 3.6 Idempotent RFC 5545 ICS (`ics.py`) & XSS-Safe RSS 2.0 (`rss.py`)
- **ICS (`ics.py`)**:
  - **100% Idempotent**: `DTSTAMP` strictly from `events_data["lastUpdated"]` (never `datetime.now()`).
  - **VTIMEZONE + DST/UTC serialization**: Emits `VTIMEZONE` for `America/New_York`. For timed events resolved via `resolve_effective_window()`:
    - When `dt_local.fold == 0`: emits `DTSTART;TZID=America/New_York:YYYYMMDDTHHMMSS` / `DTEND;TZID=America/New_York:YYYYMMDDTHHMMSS`.
    - When `dt_local.fold == 1` (ambiguous fall-back second occurrence, per RFC 5545 §3.3.5): emits UTC `DTSTART:YYYYMMDDTHHMMSSZ` / `DTEND:YYYYMMDDTHHMMSSZ` (e.g., `DTEND:20271107T063000Z`).
    - All-day events emit `DTSTART;VALUE=DATE:YYYYMMDD` and `DTEND;VALUE=DATE:(endDate + 1 day)`.
  - **Injection-safe TEXT escaping + 75-octet folding**: Strips `\r` and C0 control chars (`0x00–0x08`, `0x0B`, `0x0C`, `0x0E–0x1F`, `0x7F`), escapes `\`, `;`, `,`, `\n` -> `\n` on `SUMMARY`, `LOCATION`, `DESCRIPTION`; folds every line to `<= 75` UTF-8 bytes by whole Unicode code points. `URL:` emitted only when `is_safe_http_url(url)` is True.
  - **Canonical UID assignment (once before sub-feed slicing, persisted across refreshes)**:
    - Computed ONCE on the full vertical event list (after `dateTBA`/`tentative`/future filtering) BEFORE slicing into per-style feeds (`calendar-*.ics`) and shared with `rss.py` `<guid>`:
      - Dance (`@rvadance`): `{date}-{uid_time}-{source}-{title_slug}-{sha1(title)[:6]}@rvadance`, appending `-{sha1(occurrence_discriminator)[:6]}` if two surviving events share the base UID (persisted in UID registry so removing a peer never mutates the surviving UID! Note: 4 historical expired `tadams` rows containing `&amp;` normalize cleanly on unescape with zero impact on upcoming subscriber feeds).
      - Burlesque (`@rvaburlesque`) & Figure Drawing (`@rvafiguredrawing`): `{date}-{uid_time}-{source}@{domain}`, appending `-{sha1(occurrence_discriminator)[:6]}` on base-UID collision (also persisted in UID registry).
      - Hub (`@rva-arts-hub`): `{scene}-{date}-{uid_time}-{source}-{sha1(scene + '|' + source + '|' + date + '|' + uid_time + '|' + occurrence_discriminator)[:8]}@rva-arts-hub`.
  - **Tentative / TBA / Cancelled**: Excludes `dateTBA: true` and `is_tentative(ev)`. For `status == "cancelled"`: emits `STATUS:CANCELLED` and `[CANCELLED] ` summary prefix.
  - **Future-only**: Configurable `future_only: bool` (`True` for Figure Drawing & Hub, `False` for Burlesque & Dance; uses UTC effective-end check).
  - **Multi-feed + `feeds.json`**: Pinned schema `[{"slug": str | None, "name": str, "file": str, "count": int}]` (master `"slug": null`).
- **RSS 2.0 (`rss.py`)**:
  - Deterministic `lastBuildDate` from `lastUpdated`. Strips XML 1.0 illegal control chars (`0x00–0x08`, `0x0B`, `0x0C`, `0x0E–0x1F`).
  - **XSS-safe descriptions**: Every field is `html.escape(str(val), quote=True)` BEFORE wrapping in `<p><strong>...</strong> ...</p>`, plus CDATA `]]>` split guard (`]]]]><![CDATA[>`).
  - `<link>` only emits `is_safe_http_url(url)` (fallback `site_url`); `<guid isPermaLink="false">` matches the canonical ICS UID; `[CANCELLED] ` title prefix for `status == "cancelled"`.

### 3.7 Geocoder & Two-Tier Venue Keys (`geocode.py`)
- Nominatim client (`https://nominatim.openstreetmap.org/search`, `countrycodes=us`, descriptive `User-Agent`, `1.1s` delay, injectable fetcher). Unescapes HTML entities on `address` and `location`.
- Vertical `venues.json` keyed by `normalize_address(address)` (HTML-unescaped, trimmed, collapsed whitespace — full compatibility with existing vertical frontends).
- Hub `venues.json` and `event.venueKey` keyed by `normalize_venue_key(address)` (lowercase, HTML-unescaped, normalized street/state suffixes, punctuation stripped).
- Never overwrites valid `{lat, lng}` with `None` on transient error; writes atomically with sorted keys.

---

## 4. RVA Indie Arts Hub Aggregator & Zero-Build Frontend

### 4.1 Unified Atomic Hub Pipeline (`scripts/aggregate.py`)
Single entry point executing ingest, validation, venue merging, AND all ICS/RSS/JSON/health feed generation in one run, staging outputs before atomic swaps so `site/data/*` is never torn:
- **Registry of 3 Verticals**: `burlesque` (`rva-burlesque-calendar`), `dance` (`rva-dance-calendar`), `figure-drawing` (`rva-figure-drawing-calendar` -> `https://seanperkins.github.io/rva-figure-drawing/`).
- **Modes**: `--mode local`, `--mode remote`, `--mode auto`.
- **Hardened Remote Ingest**:
  - `https://` only, **5 MB** response cap, custom redirect handler rejecting redirects off `seanperkins.github.io`, `15s` timeout.
  - **Independent ancillary degradation**: `events.json`, `venues.json`, and `health.json` fetched independently per vertical; 404/error on `venues.json` or `health.json` degrades gracefully without discarding valid `events.json`. Hub `venues.json` is seeded from existing Hub `site/data/venues.json` before overlaying newly fetched valid `{lat, lng}` entries by `normalize_venue_key(addr)` so transient `venues.json` failures never drop existing map pins.
  - **Full re-validation on ingest**: Validates every ingested event via `validate_events(..., source_allowed_domains=None)`. Rejects malformed payloads (e.g., non-list `events` field) into per-scene `cached-fallback`.
  - **Hub-owned metadata**: Hub overwrites `scene`, `sceneLabel`, `verticalUrl`, `venueKey`, and `id` from its own registry.
  - **Per-scene fallback retention**: Retains prior scene events (pruned to active UTC window), prior `sources` array, and original `lastUpdated`/`lastSuccessAt` on failure (downgrading to `failed` if 0 active events remain). Fails non-zero only if all 3 scenes fail and 0 events remain.
- **Deterministic Outputs**: `events.json` (`lastUpdated = max(scene.lastUpdated)`), `venues.json`, `health.json` (immutable timestamps only), `feeds.json`, 4 `.ics` feeds, and 4 `.xml` RSS feeds.

### 4.2 Zero-Build Hub Frontend (`rva-arts-hub/site/`)
- Vanilla HTML/CSS/JS, zero build step, light/dark mode (WCAG AA >= 4.5:1), keyboard-accessible `role="tablist"`.
- **Pinned Security Headers & Assets**:
  - Leaflet `1.9.4` CSS & JS pinned with exact SRI `integrity` attributes and `crossorigin=""`.
  - Pinned OSM apex tile URL: `https://tile.openstreetmap.org/{z}/{x}/{y}.png`.
  - Strict CSP `<meta>`: `default-src 'self'; script-src 'self' https://unpkg.com/leaflet@1.9.4/; style-src 'self' https://unpkg.com/leaflet@1.9.4/; img-src 'self' data: https://tile.openstreetmap.org https://*.tile.openstreetmap.org https://unpkg.com/leaflet@1.9.4/; connect-src 'self'; object-src 'none'; base-uri 'none'`.
  - **ZERO `innerHTML` / `outerHTML` / inline `onclick`** anywhere in `site/app.js`; DOM `createElement` + `textContent` exclusively; `safeHref(url)` (`http:`/`https:` only); `target="_blank" rel="noopener noreferrer"` on every outbound link; URL query filter params strictly validated against enums.
- **Views**: List, Calendar Grid, Leaflet Map (lazy init + `invalidateSize()`, DOM-built popups), Health Status (computes live relative age & `> 7 days` stale warning client-side from immutable timestamps).
- **Subscribe Panel**: Driven by `data/feeds.json` for Combined + per-scene `webcal://` + Copy URL + RSS links.

---

## 5. Vertical Repo Parity Migrations

All three vertical repos keep their existing GitHub Pages URLs, themes, feed filenames, and independent git histories:

### 5.1 `rva-burlesque-calendar`
- Add `scripts/_core_bootstrap.py`, `scripts/calendar_config.py`, `scripts/validate.py`, `scripts/run_pipeline.py`.
- Add real-world `allowedDomains` to `scripts/sources.json` for sources linking to ticketing platforms (`rva-burlesque-festival`: `zeffy.com`; `brm-linktree`: `zeffy.com`, `buytickets.at`, `ticketspice.com`, `scarletstarletrva.com`; `burlesque-right-meow`: `zeffy.com`, `buytickets.at`, `scarletstarletrva.com`, `ticketspice.com`; `gallery5`: `eventbrite.com`; `richmond-cultureworks`: `etix.com`, `buytickets.at`; `dreamhaus`: `dreamerfxstudios.com`, `dreamhausrva.com`; `blue-bee`: `visitrichmondva.com`, `elliequinnpresents.square.site`; `rva-burlesque-instagram`: `linktr.ee`; omitting open shorteners like `tinyurl.com`; plus auditing all other current live & cached domains).
- Replace duplicated internals in `scripts/scrapers/{base,cache,claude_scraper,merge}.py` with core delegates (preserving `get_cache`, `merge_events`, `run_all_scrapers`, `summarize_merge`, `--merge-from`).
- Replace `scripts/generate_ics.py`, `scripts/generate_rss.py`, `scripts/geocode.py`, `scripts/scrape.py` with core delegates (`@rvaburlesque`, `feed.xml`).
- Upgrade `scripts/update.sh`: call `scripts/run_pipeline.py`, stage `site/data/` (`events.json`, `venues.json`, `calendar.ics`, `feed.xml`, `health.json`), add `*.tmp`/`.rva-tmp-*` to `.gitignore`, keep `notify.sh` + `agent-browser close`, leave untracked `burlesquerightmeow_ticketspice_undertheveil.json` untouched.
- **Frontend XSS remediation + Hub link**: Refactor `site/app.js` to eliminate ALL `innerHTML` (lines 24, 88, 327, 338, 554), inline `onclick="window.open(...)"` (line 534), and unchecked map popup `href` (line 701) using DOM `textContent` + `safeHref()` + `rel="noopener noreferrer"`; add Hub cross-link in `site/index.html`.
- Add `tests/test_pipeline.py` (testing migration, live `events.json` validation expecting zero unexpected quarantines — specifically verifying the single `tinyurl.com/sadqueer` shortener is quarantined while all other live rows pass, legacy cache compat, Burlesque historical-row preservation on merge, ICS/RSS idempotency, active-window regression guard, `site/app.js` zero-`innerHTML` + `node --check`) alongside existing `tests/test_review.py`.
- Update `.site/project.md`.

### 5.2 `rva-dance-calendar`
- Add `scripts/_core_bootstrap.py`, `scripts/calendar_config.py`, `scripts/validate.py`, `scripts/run_pipeline.py`, `scripts/notify.sh`, `scripts/launchd/com.rva-dance.update.plist` (twice-weekly schedule matching B/F, PATH including `$HOME/.local/bin`).
- Add `eventbrite.com` to `parkrva-salsa`'s `allowedDomains` in `scripts/sources.json` (plus verify all 11 sources against current `events.json`).
- Migrate `scripts/scrape.py`, `scripts/merge.py`, `scripts/generate_ics.py`, `scripts/generate_rss.py`, `scripts/geocode.py` to `rva_calendar_core` (preserving all 11 JS extractors, 21 ICS feeds, `feeds.json` `{slug,name,file,count}`, `@rvadance`, `feed.rss`, and `site/data/sources/*.json` authoritative snapshots).
- Replace 329-line bash `scripts/validate.sh` with a thin wrapper calling `"$PYTHON_BIN" "$SCRIPT_DIR/validate.py" --profile dance --require-array --strict "$@"`.
- Fix `scripts/update.sh`: resolve `PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"` (fallback `python3`), include `$HOME/.local/bin` in PATH (preserving `.venv/bin`), call `scripts/run_pipeline.py`, commit `site/data/` PLUS any auto-repaired `scripts/extractors/<id>.js` and `scripts/sources.json` (with `[auto-repair]` commit message + `notify.sh` alert so the repo stays clean), add `.cache/`, `*.tmp`, and `.rva-tmp-*` to `.gitignore`.
- **Frontend URL safety + Hub link**: Guard ALL `href = event.url` sites (`site/app.js:814` and map popup `site/app.js:1081`) with `safeHref()` + `rel="noopener noreferrer"`; add Hub cross-link in `site/index.html`.
- Add `tests/test_pipeline.py` (validation, active-window guard on expired May 2026 baseline, `tadams.js` + `parkrva-salsa.js` recurrence projection + cancelled-slot reservation, 21-feed ICS UID consistency & idempotency, `feeds.json` schema, `feed.rss`, geocoding unescape, `site/app.js` URL safety, and `node --check` + static deny-list across all 11 existing files in `scripts/extractors/`).
- Update `.site/project.md`.

### 5.3 `rva-figure-drawing-calendar`
- Add `scripts/_core_bootstrap.py`, `scripts/calendar_config.py`, `scripts/validate.py`, `scripts/run_pipeline.py`, `scripts/geocode.py`.
- Add real-world `allowedDomains` to `scripts/sources.json` (`visarts`: `["app.amilia.com"]`; `artworks`: `["eventbrite.com"]`; `drink-draw-rva`: `["gallery5arts.org"]`; `vcu-open-figure-drawing`: `["instagram.com"]`; verified against live & cached events).
- Migrate `scripts/scrapers/{base,cache,claude_scraper}.py` (preserving `BaseScraper`, `Event`, and JSON-LD exports for `scripts/scrapers/eventbrite.py`), `scripts/scrape.py`, `scripts/generate-ics.py`, and `scripts/generate-rss.py` (keeping hyphenated names, positional `<events> <out>` args, `@rvafiguredrawing`, `future_only=True`).
- Seed initial `site/data/venues.json` for currently known studios so Map view works offline immediately.
- Upgrade `scripts/update.sh`: call `scripts/run_pipeline.py`, explicitly diff & stage `events.json`, `venues.json`, `calendar.ics`, `feed.xml`, and `health.json`, add `*.tmp`/`.rva-tmp-*` to `.gitignore`.
- **Frontend Map parity + XSS remediation + Hub link**:
  - Pin Leaflet `1.9.4` CSS/JS with SRI hashes in `site/index.html`, add Map tab (`role="tab"`), add Hub cross-link.
  - Refactor `site/app.js` to eliminate ALL `innerHTML` (lines 22, 79, 177, 181, 477), inline `onclick` (line 456), and unchecked `href` (line 227) across event cards and new Leaflet map popups, using DOM `textContent` + `safeHref()` + `rel="noopener noreferrer"`.
- Add `tests/test_pipeline.py` (validation against live `events.json`, active-window guard, `@rvafiguredrawing` ICS/RSS idempotency, positional CLI compatibility, geocoding, `site/app.js` zero-`innerHTML` + `node --check`).
- Update `.site/project.md`.

---

## 6. Workflows & Scheduling

- **`rva-arts-hub/.github/workflows/_deploy-pages.yml`**: Reusable `workflow_call` with input `ref` (`type: string, required: false, default: ""`), `concurrency: { group: "pages", cancel-in-progress: false }`, job-level `permissions: { contents: read, pages: write, id-token: write }`, and 40-char SHA-pinned `actions/checkout` (`with: ref: ${{ inputs.ref || github.sha }}`), `actions/configure-pages`, `actions/upload-pages-artifact`, `actions/deploy-pages`.
- **`rva-arts-hub/.github/workflows/ci.yml`**: Job-level `permissions: { contents: read }`; runs `python3 -m unittest discover -s tests -v` + `node --check site/app.js`.
- **`rva-arts-hub/.github/workflows/deploy.yml`**: Triggered on `push` to `main` and `workflow_dispatch`; caller job declares explicit `permissions: { contents: read, pages: write, id-token: write }` and calls `./.github/workflows/_deploy-pages.yml` (`ref: ${{ github.sha }}`).
- **`rva-arts-hub/.github/workflows/update-hub.yml`**: Daily cron (`0 14 * * *`) + `workflow_dispatch`:
  - Job 1 (`update`): job-level `permissions: { contents: write }`; outputs `changed` and `commit_sha`; runs `python3 scripts/aggregate.py --mode remote`; if `site/data/` changed, commits and pushes and exports `commit_sha=$(git rev-parse HEAD)` (else `commit_sha=${{ github.sha }}`).
  - Job 2 (`deploy`): `needs: update`, `if: needs.update.outputs.changed == 'true' || github.event_name == 'workflow_dispatch'`, job-level `permissions: { contents: read, pages: write, id-token: write }`, calls `./.github/workflows/_deploy-pages.yml` with `ref: ${{ needs.update.outputs.commit_sha }}` so scheduled runs ALWAYS publish the newly committed SHA B, never stale SHA A!
- **macOS `launchd` templates** (`rva-arts-hub/scripts/launchd/com.rva-arts-hub.update.plist` and `rva-dance-calendar/scripts/launchd/com.rva-dance.update.plist`): Ready-to-install templates (not auto-loaded into `~/Library/LaunchAgents`).

---

## 7. Security, Reliability & Test Matrix

All tests run offline via `python3 -m unittest discover -s tests -v` (stdlib only):

| Tag / Invariant | Enforcement | Verification Test |
|---|---|---|
| `[XSS]` Zero `innerHTML`/`onclick` & safe links | Zero `innerHTML`/`outerHTML`/`onclick` in Hub, Burlesque, and Figure Drawing `site/app.js`; `safeHref()` + `rel="noopener noreferrer"` across Hub + all 3 verticals (cards + map popups); Leaflet `1.9.4` SRI + CSP meta matching exact tile URL on Hub | `test_site_safety.py` in Hub + `test_pipeline.py` in B/D/F + `node --check` |
| `[CLI-SEC]` Claude CLI tool & MCP sandboxing | Browser driver: `--tools "Bash" --allowedTools "Bash(agent-browser:*)" --strict-mcp-config --mcp-config <empty> --setting-sources local`, empty temp `cwd`, inlined instructions, process-group timeout; Repair runner: `--tools "" --strict-mcp-config --mcp-config <empty> --setting-sources local`, empty temp `cwd`, timeout | `test_drivers.py` asserts exact `argv`, `cwd`, and timeout recovery leaving extractor untouched & advancing to next source |
| `[REPAIR-SEC]` Fail-closed `node --check` + deny-list + `page.route` + strict gate | Missing `node`/timeout rejects; refined deny-list allows `const location =` & same-origin `fetch` while blocking `window.location`/`XHR`/`sendBeacon`/`import(`/eval; `page.route` blocks off-origin/mutating calls; `strict=True` rejects any quarantined event; rollback after 3 failed rounds | `test_drivers.py` + Dance `test_pipeline.py` runs `node --check` + deny-list on all 11 existing Dance extractors |
| `[ICS-INJ]` RFC 5545 escaping + 75-octet folding | Strip `\r`/C0 controls, escape `\;,` & `\n`, fold at `<= 75` UTF-8 bytes without splitting multi-byte chars; safe `URL:` | `test_ics_rss.py` tests CRLF `END:VEVENT\r\nBEGIN:VEVENT` injection, `Révéler`, `–`, emoji |
| `[RSS-INJ]` XML-safe & double-unescape-safe RSS | Strip XML 1.0 illegal controls, `html.escape` every field before `<p>` wrapping, split `]]>` in CDATA | `test_ics_rss.py` tests `&lt;img src=x onerror=alert(1)&gt;` and `]]>` payloads |
| `[IDENTITY]` Stable cross-feed & cross-refresh UID/id | Address discriminator in hash; UIDs assigned ONCE on master list before sub-feed slicing & persisted in UID registry; preserves `@rvaburlesque`, `@rvadance`, `@rvafiguredrawing`; Hub UID/id includes `scene` + address | `test_ics_rss.py` & `test_hub_aggregate.py` test two branches of same venue name, sub-feed UID equality, and peer removal stability |
| `[END]` UTC instant compare & DST rollover | Compare `end_utc >= now_utc` in UTC; serialize `fold=1` in UTC (`Z`); spring-forward `2027-03-14 01:30 EST + 2h` -> `04:30 EDT`; fall-back `2027-11-07 00:30 EDT + 2h` -> `06:30Z` (still active at `01:45 EDT`); overnight `23:00–01:00` survives `00:15` prune; reject contradictory `endDate == date` with `endTime <= startTime` | `test_schema_validate.py`, `test_merge.py`, `test_ics_rss.py` |
| `[SCHEDULE]` Numeric/word ordinals + 14-day + cancelled reservation | Reserve BOTH `confirmed` and `cancelled` keys before projection; only `confirmed` rows seed; parse `1st/2nd/3rd/4th`, word aliases, `1st-and-3rd`, `2nd-and-4th`, `last`, `every-<day>`, `every-other-<day>` anchored to confirmed date; ignore `weekly` | `test_merge.py` & Dance `test_pipeline.py` testing `tadams.js`, `parkrva-salsa.js`, and confirmed-over-cancelled reservation |
| `[GUARD]` Active-window 50% guard + live `allowedDomains` | Active UTC window comparison (expired May 2026 Dance baseline -> `prev_active=0`, unblocked); floor `prev // 2`; `1 -> 0` fails unless `allow_empty` + `allow_regression`; `url or startUrl` host (strip `www.`) + `allowedDomains`; B/F `allow_empty=True` for clean 0-event sources | `test_schema_validate.py` + live `events.json` validation tests in B/D/F |
| `[FALLBACK]` Independent degradation, 14-day cap (no mtime) & legacy local-time cache | Hub validates remote events independently from optional `venues.json`/`health.json`, seeds `venues.json` from existing, enforces 5 MB / HTTPS / same-host redirects, retains original `lastSuccessAt` across repeated fallback, downgrades empty fallback to `failed`; Dance enforces `max_fallback_age_days=14` strictly from recorded `lastSuccessAt` (NEVER filesystem `mtime` — missing metadata -> `failed` with 0 rows) and passes ONLY accepted per-run rows to projection; legacy naive local `scraped_at` converts NY -> UTC | `test_geocode_cache_health.py`, `test_merge.py` (Burlesque ended-row preservation), `test_hub_aggregate.py`, Dance `test_pipeline.py` (cold-cache May fixture, stale future event, and fresh-mtime missing-metadata fixture) |
| `[IDEMPOTENT]` Deterministic feeds & health | No wall-clock `ageHours` in `health.json`; deterministic `DTSTAMP`/`lastBuildDate`/Hub `lastUpdated`; 2nd run == 1st run byte-for-byte | `test_ics_rss.py`, `test_geocode_cache_health.py`, `test_hub_aggregate.py` |
| `[DEPLOY]` Pushed-SHA Pages deploy & caller permissions | `update-hub.yml` Job 1 outputs `commit_sha` -> Job 2 passes `ref` to `_deploy-pages.yml` -> `checkout` uses `inputs.ref || github.sha`; BOTH `deploy.yml` and `update-hub.yml` caller jobs declare `contents: read, pages: write, id-token: write`; shared `pages` concurrency; SHA-pinned actions | Workflow YAML verification test in `test_site_safety.py` asserting BOTH callers |

---

## 8. Out of Scope (v1)
- Adding new Richmond scenes beyond Burlesque, Social Dance, and Figure Drawing.
- Live network scraping or auto-installing `launchd` plists into `~/Library/LaunchAgents` during build/test.
- Rewriting Burlesque's or Figure Drawing's existing Claude+`agent-browser` sources into Playwright JS extractors.
- Creating GitHub repositories or pushing to remotes (will ask Sean after verified local completion).
