# Implementation Plan: Dynamic Filtered ICS, Richmond Playbill UI, Deep-Linking & Dance Scraper Repair

**Spec:** `docs/superpowers/specs/2026-12-14-dynamic-ics-playbill-and-dance-repair-design.md` (Rev 5, `f15866e`, 4/4 unanimous PASS `plan-98e7e924b2e0`)

## Tracks

- **Track 1 — Shared Filter/ICS Engine, Netlify Function & Aggregation UIDs (`rva-arts-hub`, Wave 1):**
  - **Owned files:** `scripts/aggregate.py`, `site/filter-engine.mjs`, `netlify/lib/ics-render.mjs`, `netlify/functions/calendar-ics.mjs`, `netlify.toml`, `tests/test_hub_aggregate.py`, `tests/test_dynamic_ics.mjs`
  - **Do NOT touch:** `site/index.html`, `site/style.css`, `site/app.js`, `.github/workflows/*`, `tests/test_site_safety.py`, `AGENTS.md`
  - **Tests:** `python3 -m unittest discover -s tests -v`, `node --test tests/test_dynamic_ics.mjs`, `for f in site/filter-engine.mjs netlify/lib/ics-render.mjs netlify/functions/calendar-ics.mjs; do node --check "$f" || exit 1; done`
- **Track 2 — Richmond Playbill Broadsheet UI, Inline Subscribe, Deep-Linking & CI (`rva-arts-hub`, Wave 2 after Track 1 merges):**
  - **Owned files:** `site/index.html`, `site/style.css`, `site/app.mjs` (git mv / replace `site/app.js`), `AGENTS.md`, `tests/test_site_safety.py`, `.github/workflows/ci.yml`
  - **Do NOT touch:** `.github/workflows/_deploy-pages.yml` (Stage 3 only!), `scripts/aggregate.py`, `netlify/*`
  - **Tests:** `python3 -m unittest discover -s tests -v`, `node --test tests/test_dynamic_ics.mjs`, `for f in site/app.mjs site/filter-engine.mjs netlify/lib/ics-render.mjs netlify/functions/calendar-ics.mjs; do node --check "$f" || exit 1; done`
- **Track 3 — Live Dance Scraper Repair, 2026→2027 Rollover Tests & `breezy` Provisioning (`rva-dance-calendar`, Parallel with Track 1):**
  - **Owned files (in `/Users/sean/sites/rva-dance-calendar`):** `scripts/extractors/*.js`, `scripts/sources.json`, `tests/test_pipeline.py`, refreshed `site/data/*`
  - **Tests:** `python3 -m unittest discover -s tests -v`, `node --check site/app.js`, live `scripts/run_pipeline.py` producing fresh `status="ok"` per-source entries in `site/data/health.json`, plus `breezy` `launchctl` verification.
- **Stage 1 / Stage 2 / Stage 3 Cutover (Coordinator):**
  - Stage 1: Provision Netlify site `rva-arts-hub` -> `https://rva-arts-hub.netlify.app`, run `netlify deploy --prod` from verified `rva-arts-hub` HEAD, test cold + warm `GET`/`HEAD`/400/404/405 `/calendar.ics` live, then push `main` and confirm Netlify Git auto-deploy matches pushed SHA.
  - Stage 2: Push repaired `rva-dance-calendar`, run `rva-arts-hub/scripts/aggregate.py` & push (confirming Netlify auto-deploys fresh dance data), provision & `launchctl`-verify `breezy`.
  - Stage 3: Dedicated cutover commit adding `scripts/gh-pages-redirect/` + updating `.github/workflows/_deploy-pages.yml` + CI/safety tests; update 3 vertical site banners to `https://rva-arts-hub.netlify.app/?scenes=<scene>` and fast-forward all 3 checkouts on `breezy`; update `rva-arts-hub/.site/project.md` and sync `personal-site`.

## Detailed Task Breakdown

### Track 1 (Wave 1, Worktree `.worktrees/hub-backend`)
1. **`scripts/aggregate.py` + `tests/test_hub_aggregate.py`:**
   - Update `HUB_SITE_URL = "https://rva-arts-hub.netlify.app/"`.
   - In `ingest_scene`: retain events whose effective end `>= today 00:00 America/New_York` plus `dateTBA` events (unless `include_past=True`); strip any untrusted/carried-over `uid` (`event.pop("uid", None)`).
   - Ensure `event["id"]` is strictly unique across `events` (disambiguating identical duplicate occurrences with `:2`, `:3` deterministically before UID assignment).
   - Run one master `assign_canonical_uids(events, domain=HUB_DOMAIN, mode="hub", now_utc=now_utc, future_only=False)`, attribute `event["uid"]` strictly via `uid_by_id = {norm["id"]: uid for norm, uid in assigned.items}`, and pass `active_assigned = [(e, uid) for e, uid in assigned.items if is_active_at(e, now_utc)]` into `render_feeds` and `render_rss`.
   - Add tests for TBA-before-duplicates, carried-over forged `uid` clearing, same-day ended event `uid` retention, TBA retention, and `HUB_SITE_URL`.
2. **`site/filter-engine.mjs`:**
   - Implement `SCENES`, `SCENE_IDS`, `WHEN_VALUES`, `SUPPORTED_ICS_PARAMS`, `MAX_QUERY_BYTES = 2048`.
   - Implement `isSafeHttpUrl(url)` with `/^https?:\/\/[^/?#]+/i`, control/space/backslash rejection, and WHATWG `new URL()`.
   - Implement `richmondNow`, `resolveEffectiveWindow` (matching Python `schema.py` overnight, multi-day missing endTime, all-day, spring-forward `02:30`→`03:30–05:30 EDT`, `02:30–03:00` rejected, fall-back `fold=1`), `isActiveAt`, `isIcsEligible(event, nowMs, { includeEnded })`.
   - Implement `effectiveCost(event)` & `matchesCost(event, { maxCost, cost })` per §3.4.
   - Implement `extractTags(event)`, `normalizeVenueText`, `canonicalVenueParam`, `matchesVenue(event, venue, allEvents)` (always guarding `Boolean(e.venueKey)`).
   - Implement case-sensitive `parseQueryState(search)`, `buildCanonicalQuery(state, { forIcs })` returning `{ query, byteLength, exceedsLimit }`, `filterEvents(events, state, { nowMs, forIcs })`, and `describeFilterSummary(state, events)`.
3. **`netlify/lib/ics-render.mjs`:**
   - Implement `escapeIcsText` (`\r\n`→`\n`, strip C0 including lone `\r` + `\x7f\u0085\u2028\u2029`, escape `\`, `;`, `,`, `\n`), `foldIcsLine` (75 UTF-8 octets counting leading ` ` on continuations), `formatIcsTimestamp`, `buildVevent` (exact property order, `DTSTAMP`, `SUMMARY`, `LOCATION`, `DESCRIPTION`, `URL` via `isSafeHttpUrl`, `STATUS`), `renderCalendarIcs`, and `safeDownloadSlug`.
   - Never synthesize UIDs — skip records missing non-empty `event.uid`.
4. **`netlify/functions/calendar-ics.mjs` + `netlify.toml`:**
   - Export `config = { path: "/calendar.ics" }` and default async handler enforcing `GET`/`HEAD` (`405` + `Allow: GET, HEAD`), raw query `<= 2048` UTF-8 bytes (`400`), memoized `events.json` loading (`process.cwd()` then `import.meta.url` fallback; `500` on error), `?event=<key>` (`includeEnded: true`, `404` on missing/ineligible), collection filtering (`includeEnded: false`, valid empty `VCALENDAR` on 0 matches), `?download=1` attachment filename, constant `Netlify-Vary` + `X-Robots-Tag: noindex, nofollow` + `X-Content-Type-Options: nosniff`, `durable` CDN caching on `200`, `no-store` on all 4xx/5xx.
5. **`tests/test_dynamic_ics.mjs`:**
   - Full unit test suite + **cross-language parity test** spawning `python3` on identical fixtures through `rva_calendar_core/ics.py` and asserting exact `VEVENT` equality against `netlify/lib/ics-render.mjs`.

### Track 2 (Wave 2, Worktree `.worktrees/hub-playbill` off merged Track 1)
1. **`site/index.html` + `site/style.css`:**
   - Implement Style 1 (Richmond Playbill / Risograph Broadsheet) with WCAG AA light & dark themes, Google Fonts (`Fraunces`, `Instrument Sans`, `IBM Plex Mono`) with updated CSP + `<link rel="canonical" href="https://rva-arts-hub.netlify.app/">`.
   - Move Subscribe into the perforated `.ticket-stub` inside `.control-deck` (removing bottom `<section class="subscribe">`).
   - Add Price (`Any price`, `Free ($0)`, `$10 or less`, `$20 or less`, `$35 or less`, `Paid`, `Custom max ($)…` + numeric input `step="any"`), Venue, Style/Tag, When (`page only`), Search, and Reset controls.
   - Add `<dialog id="event-modal">` for event deep-links.
2. **`site/app.mjs` (replaces `site/app.js`):**
   - Import shared logic from `./filter-engine.mjs` (no duplicated filter/date/cost logic).
   - Resolve ICS/canonical origin via `location.origin` except `*.github.io` / `file:` → `https://rva-arts-hub.netlify.app`.
   - Wire `subscribeHref()` (`webcal://` + `rel="nofollow"`), `Copy ICS URL`, `Copy view link`, `RSS`, and `exceedsLimit` disabling.
   - Wire URL state (`?view=`, `?month=`, `?day=`, filters, `?event=`), `popstate` reconciling `state.modalPushed = Boolean(history.state?.eventModal)`, `<dialog>` Event Detail modal with `Copy event link`, `Download .ics`, `Add to Google Calendar` (via `externalLink` using `resolveEffectiveWindow`), race-free `Show on Map` (hidden when `!isActiveAt` or ungeocoded; `suppressCloseHistory` consumed inside async `close` listener), and `Event details` (via `externalLink`).
   - Date-rail day groups in List view + `Share / Details` button on List, Calendar day drawer, and Map popup cards.
3. **`AGENTS.md`, `tests/test_site_safety.py`, `.github/workflows/ci.yml`:**
   - Update `AGENTS.md` for `site/app.mjs`, `site/filter-engine.mjs`, `netlify/functions/calendar-ics.mjs`, `node --test`.
   - Update `tests/test_site_safety.py` to scan `site/app.mjs` & `site/filter-engine.mjs`, verify CSP (Leaflet + Google Fonts), `rel="nofollow"` on ICS links, canonical link, no legacy vertical links, no `Disallow: /calendar.ics` in `robots.txt`.
   - Update `.github/workflows/ci.yml` to run `python3 -m unittest discover -s tests -v`, `node --test tests/*.mjs`, and fail-fast per-file `node --check "$f" || exit 1` loop.

### Track 3 (Parallel Live Dance Repair + `breezy`)
1. Probe all 11 dance sources live (`rva-dance-calendar/.venv/bin/python scripts/scrape.py --source <id>`), diagnose and repair broken extractors / moved URLs / 2026→2027 rollover bugs.
2. Add fixture-pinned 2026→2027 year-rollover tests in `rva-dance-calendar/tests/test_pipeline.py`.
3. Run full `rva-dance-calendar/scripts/run_pipeline.py` and confirm fresh `site/data/events.json` & `site/data/health.json` (`status: "ok"`, fresh `lastSuccessAt`).
4. Provision `breezy` per §5.2 runbook and kickstart-verify `com.rva-arts-hub-core.sync.plist` + all 3 vertical LaunchAgents under `launchd`.
