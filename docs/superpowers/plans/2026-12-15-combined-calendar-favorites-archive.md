# Combined Calendar-List View, Rolling Archive, Favorites & Clickable Titles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use ml:executing-plans to implement this plan task-by-task; it runs the plan through swarm when `## Tracks` lists several sizeable tracks. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Merge List and Calendar into one default `Events` view with mobile collapse and a rolling 12-month `archive.json`, add `localStorage` Favorites with client-side `.ics` export, and make event card titles open external details in a new tab.

**Architecture:** Extend `scripts/aggregate.py` (plus a 3-line registry-key bugfix in `rva_calendar_core/ics.py`) to maintain a zero-churn 365-day `site/data/archive.json` alongside upcoming-only `events.json`. Move the zero-dependency ICS renderer into `site/ics-render.mjs` (re-exported by `netlify/lib/ics-render.mjs`) and expand `site/filter-engine.mjs` with pure date-range, midnight-boundary, saved-key, and archive-merge helpers consumed by a unified `site/app.mjs` / `site/index.html` / `site/style.css`.

**Tech Stack:** Python 3.12 (stdlib only), Node 22 (`node --test`), zero-build vanilla HTML/CSS/ESM, Leaflet 1.9.4 (pinned SRI), Netlify Functions.

**Spec:** `docs/superpowers/specs/2026-12-15-combined-calendar-favorites-archive-design.md` (Rev 5, commit `063b18b`)

## Global Constraints

- Zero HTML-string sinks (`createElement` + `textContent` only); no inline `<script>`, `<style>`, or `style=` attributes; CSP in `site/index.html` stays unchanged.
- All outbound HTTP links go through `externalLink()` in `site/app.mjs` (exactly one `"_blank"` literal in `site/app.mjs`, immediately paired with `rel = "noopener noreferrer"`).
- Active single-event server ICS links use `downloadLink()` with `/calendar.ics?event=` and `rel = "nofollow"`.
- `site/data/events.json`, static ICS/RSS feeds, and Netlify `/calendar.ics` stay upcoming-only; `netlify.toml` `included_files` stays `["site/data/events.json"]`.
- Every `.chip` pressed state passes WCAG AA >= 4.5:1 contrast in both light and dark modes.
- Full verification gate: `python3 -m unittest discover -s tests -v`, `node --test tests/*.mjs`, and `node --check` on all frontend/function JS modules (`site/app.mjs`, `site/filter-engine.mjs`, `site/ics-render.mjs`, `netlify/lib/ics-render.mjs`, `netlify/functions/calendar-ics.mjs`, `scripts/gh-pages-redirect/redirect.js`).

## Review Focus

- **Midnight-ending events (`endTime: "00:00"`):** Must not spill onto the next calendar day in either the calendar grid or bounded list filtering (verified by `windowLastLocalDate` tests in Task 3).
- **Repeated refreshes of expired scraped/manual events:** Must never duplicate archive rows or mutate published IDs/UIDs across 3 consecutive refreshes, including custom manual sources and manual-winning-then-removed transitions (verified in Task 2).
- **Staggered expiration of 4 identical-start occurrences:** Must preserve exact survivor ownership `[2, 3, 4]` when occurrence 1 expires (verified in Tasks 1 & 2).
- **Malformed archive payloads (server and browser):** Non-string `title`/`address`/`source`/`description`, non-list `tags`, unhashable `scene`, extreme dates (`9999-12-31`), escaped lone surrogates, and browser-side `startTime: 7` must never abort aggregation or crash the event modal (verified in Tasks 2 & 4).
- **Keyboard focus & async archive completion:** Deselecting a calendar day must never throw on `null.focus()`, delayed archive completion must preserve grid focus and must not close an open Leaflet map popup, and failed archive fetches must stop after one attempt until explicit user retry (verified in Task 4).

## Tracks

- **main** (Tasks 1, 2, 3, 4 — sequential single track, inline execution): `rva_calendar_core/ics.py`, `scripts/aggregate.py`, `site/data/archive.json`, `site/ics-render.mjs`, `netlify/lib/ics-render.mjs`, `site/filter-engine.mjs`, `site/index.html`, `site/style.css`, `site/app.mjs`, `.github/workflows/ci.yml`, `AGENTS.md`, `.site/project.md`, `tests/test_ics_rss.py`, `tests/test_hub_aggregate.py`, `tests/test_dynamic_ics.mjs`, `tests/test_site_safety.py`.

---

### Task 1: Fix Multi-Occurrence Registry Key Counting in `rva_calendar_core/ics.py`

**Files:**
- Modify: `rva_calendar_core/ics.py:130-140`
- Test: `tests/test_ics_rss.py`

**Interfaces:**
- Consumes: `assign_canonical_uids(events, domain, mode, now_utc, future_only, uid_registry)` in `rva_calendar_core/ics.py`.
- Produces: Fixed `assign_canonical_uids` generating unique registry keys `K`, `K|2`, `K|3`, `K|4` for 3+ identical-start occurrences.

- [ ] **Step 1: Write failing test in `tests/test_ics_rss.py`**

Add `test_assign_canonical_uids_registry_preserves_three_and_four_identical_occurrences` asserting that:
- Assigning UIDs to 4 identical-start occurrences (differing only in `endDate`) produces 4 distinct UIDs and 4 distinct registry keys (`K`, `K|2`, `K|3`, `K|4`).
- Replaying the returned `registry` on the same 4 occurrences preserves exact UID order `[u1, u2, u3, u4]`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests.test_ics_rss -v`
Expected: FAIL (registry only contains 2 keys instead of 4 and replay swaps ownership).

- [ ] **Step 3: Fix occurrence key counting in `rva_calendar_core/ics.py:133-136`**

Replace `repeat = keys[:index].count(key)` with an independent `seen_counts: dict[str, int] = {}` counter over the original `key` values so duplicates get suffixes `|2`, `|3`, `|4`, ...

- [ ] **Step 4: Run test suite to verify it passes**

Run: `python3 -m unittest tests.test_ics_rss -v`
Expected: PASS (all tests in `tests/test_ics_rss.py`).

- [ ] **Step 5: Commit**

```bash
git add rva_calendar_core/ics.py tests/test_ics_rss.py
git commit -m "fix(ics): use independent counter for multi-occurrence registry keys"
```

---

### Task 2: Rolling 12-Month Archive Pipeline in `scripts/aggregate.py`

**Files:**
- Modify: `scripts/aggregate.py`
- Create: `site/data/archive.json` (bootstrap archive file)
- Test: `tests/test_hub_aggregate.py`

**Interfaces:**
- Consumes: `assign_canonical_uids` (Task 1), `resolve_effective_window`, `is_active_at`, `dedup_and_merge`, `dance_key`, `sort_key`, `classify_neighborhood`.
- Produces:
  - `ARCHIVE_RETENTION_DAYS = 365`
  - `load_previous_archive(output_dir: Path) -> tuple[list[dict], dict | None]`
  - `assign_event_uids(events: list, now_utc: datetime, *, reserved_ids=None, reserved_uids=None, prior_published=None) -> list`
  - `build_archive(previous_archive: list[dict], previous_events: list[dict], newly_ended: list[dict], active_events: list[dict], venues: dict, now_utc: datetime) -> list[dict]`
  - `site/data/archive.json` (`{"lastUpdated": str, "events": [...]}`) written atomically on first run and whenever `archive_events` changes or prior file was missing/malformed.

- [ ] **Step 1: Update `OUTPUTS` and write failing archive tests in `tests/test_hub_aggregate.py`**

Update `OUTPUTS` constant to include `"archive.json"` and add tests covering every case in spec §7:
1. Initial bootstrap writes empty `archive.json` (`{"lastUpdated": ..., "events": []}`).
2. Three consecutive refreshes with an unchanged expired scraped event keep 1 archive entry with its original `id`/`uid` and zero-churn file preservation on run 3.
3. Same-day overnight event (`23:00`–`01:00`) pruned upstream at 9 AM transitions straight from previous `events.json` into `archive.json`.
4. Four-to-three staggered expiration preserves exact survivor ownership `[2, 3, 4]` in `events.json` while archiving occurrence 1 under its original `(id, uid)`.
5. Untrusted upstream `uid` (`"forged-ended"`) is stripped and duplicate ended occurrences get `:2` suffixes via `assign_event_uids` (retaining mutated list).
6. Manual + scraped expiration: (a) expiring together, (b) scraped removed upstream leaving default `source="manual"`, (c) scraped removed upstream leaving custom `source="local-organizer"`, and (d) winning manual row removed upstream leaving scraped row — each yields 1 archive entry preserving published identity.
7. Implicit-to-explicit end-time correction (`endTime: None` → `"22:00"`) reconciles without duplicating.
8. Tentative → confirmed promotion (with normalized input omitting `"tentative"`) clears stale `tentative: true`, replaces old slot via dual-key dedup, and assigns a canonical `uid`.
9. 365-day retention cutoff and `dateTBA` exclusion.
10. Malformed archive resilience: invalid JSON, unhashable `scene: ["film"]`, non-string `title: 7`, `address: 7`, `source: 7`, `description: 7`, `tags: 7`, `uid: 7` (copy-before-normalize rewrites repaired file), missing `id`, escaped lone surrogate, and `date: "9999-12-31"` `OverflowError` never abort refresh.
11. Scene outage preserves existing `archive.json` alongside cached-fallback active events.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_hub_aggregate -v`
Expected: FAIL (missing `archive.json`, `build_archive`, etc.).

- [ ] **Step 3: Implement rolling archive pipeline in `scripts/aggregate.py`**

Implement per spec §3.1:
- `ARCHIVE_RETENTION_DAYS = 365` and `SceneResult.ended_events` (`field(default_factory=list)`).
- `load_previous_archive(output_dir)` with `_scrub()` and shape validation.
- `_load_manual_events_split` collecting `(active_by_scene, ended_by_scene, parsed_ok)` while keeping `ingest_manual_events` backward-compatible.
- `_valid_archive_candidate(raw, now_utc_cmp, cutoff_utc, venues)` copying each candidate before normalizing and validating all fields consumed by `sort_key`, `dedup_and_merge`, and `resolve_effective_window` (catching `(ValueError, TypeError, OverflowError)`).
- `assign_event_uids` Phase A (exact `_occurrence_sig` rebind from `prior_published`) + Phase B (allocate remaining IDs/UIDs avoiding `reserved_ids` and `reserved_uids`), called for active events with `prior_ended` reservations and `prior_published_events`.
- `_reconcile_ended_events` matching incoming ended rows (scraped + manual-origin tracked independently of `source`) against `prior_ended_pool` via (1) exact `_occurrence_sig`, (2) unambiguous effective-UTC-window + base identity, (3) cross-source `dedup_and_merge` (both directions), clearing stale `tentative` on promotion, and allocating IDs/UIDs only for truly new ended rows (retaining mutated list).
- `build_archive` with active `uid`/`id` exclusion, dual-key (`uid` + `id`) slot deduplication, deterministic sort, and zero-churn write condition `existing_archive_doc is None or existing_archive_doc.get("events") != archive_events`.

- [ ] **Step 4: Run Python tests and generate bootstrap `site/data/archive.json`**

Run: `python3 -m unittest tests.test_hub_aggregate -v`
Expected: PASS (all tests).

Create bootstrap `site/data/archive.json` matching current `site/data/events.json`'s `lastUpdated` with `"events": []`.

- [ ] **Step 5: Commit**

```bash
git add scripts/aggregate.py site/data/archive.json tests/test_hub_aggregate.py
git commit -m "feat(aggregate): maintain rolling 365-day archive.json with identity reconciliation"
```

---

### Task 3: Shared `site/ics-render.mjs` & Extended `site/filter-engine.mjs`

**Files:**
- Create: `site/ics-render.mjs`
- Modify: `netlify/lib/ics-render.mjs`
- Modify: `site/filter-engine.mjs`
- Test: `tests/test_dynamic_ics.mjs`

**Interfaces:**
- Produces in `site/ics-render.mjs` (and re-exported from `netlify/lib/ics-render.mjs`):
  - `isValidIcsTimestamp(value) -> boolean`
  - `renderCalendarIcs(events, { lastUpdated, calendarName, calendarDescription }) -> string`
  - `safeDownloadSlug(title) -> string`
- Produces in `site/filter-engine.mjs`:
  - `VIEWS = ["events", "map", "health"]` (legacy `list` and `calendar` map to `"events"` in `parseQueryState`; `buildCanonicalQuery` omits `view=events`, emits `month`/`day` on `"events"` view when `!forIcs`)
  - `monthBounds(month) -> [firstIso, lastIso] | null`
  - `dateWindow(when, today) -> [startIso, endIso]`
  - `windowLastLocalDate(window) -> string | null`
  - `savedKey(event) -> string`
  - `isEventSaved(event, savedIds) -> boolean`
  - `toggleSavedKey(event, savedIds) -> boolean`
  - `mergeArchiveEvents(activeEvents, archiveEvents) -> Event[]`
  - `filterEvents(events, state, { nowMs, forIcs, includeEnded, dateRange, savedIds }) -> Event[]`

- [ ] **Step 1: Update & write failing Node tests in `tests/test_dynamic_ics.mjs`**

Update the existing `view=calendar` round-trip expectation (normalizing `view=list` and `view=calendar` to `"events"`, omitting `view=events` in canonical output while retaining `month`/`day` on `events` view), and add tests for:
- `monthBounds` valid/leap-year/invalid inputs.
- `windowLastLocalDate` & `filterEvents` midnight-ending exclusion (`20:30–00:00` on Dec 18 excluded from Dec 19).
- `savedKey`, `isEventSaved`, `toggleSavedKey` across BOTH `tentative → confirmed` AND `confirmed → tentative` transitions.
- `mergeArchiveEvents` dual-key deduplication (active wins over archive, tentative→confirmed replacement).
- `filterEvents` with `dateRange`, `includeEnded`, and `savedIds` (and verifying `forIcs: true` ignores `includeEnded`/`dateRange`).
- `site/ics-render.mjs` direct import + `netlify/lib/ics-render.mjs` re-export, custom `calendarName` escaping/folding, `isValidIcsTimestamp` valid vs invalid (`"2026-02-30"`, `""`, `null`), and deterministic `DTSTAMP`.

- [ ] **Step 2: Run Node tests to verify they fail**

Run: `node --test tests/*.mjs`
Expected: FAIL (missing exports and new view behavior).

- [ ] **Step 3: Implement `site/ics-render.mjs`, re-export in `netlify/lib/ics-render.mjs`, and update `site/filter-engine.mjs`**

- Move implementation from `netlify/lib/ics-render.mjs` to `site/ics-render.mjs` importing `./filter-engine.mjs`, export `isValidIcsTimestamp`, support optional `calendarName` / `calendarDescription` in `renderCalendarIcs`.
- Replace `netlify/lib/ics-render.mjs` with `export { isValidIcsTimestamp, renderCalendarIcs, safeDownloadSlug } from "../../site/ics-render.mjs";`.
- Implement the new exports and `filterEvents` extensions in `site/filter-engine.mjs` per spec §2.1 & §6.

- [ ] **Step 4: Run Node tests and syntax checks**

Run: `node --test tests/*.mjs && node --check site/ics-render.mjs && node --check netlify/lib/ics-render.mjs && node --check site/filter-engine.mjs`
Expected: PASS (all Node tests green, zero syntax errors).

- [ ] **Step 5: Commit**

```bash
git add site/ics-render.mjs netlify/lib/ics-render.mjs site/filter-engine.mjs tests/test_dynamic_ics.mjs
git commit -m "feat(engine): shared site ICS renderer, unified events view, midnight bounds, and saved/archive helpers"
```

---

### Task 4: Combined Events UI, Lazy Archive, Favorites, Clickable Titles & Safety Gates

**Files:**
- Modify: `site/index.html`
- Modify: `site/style.css`
- Modify: `site/app.mjs`
- Modify: `tests/test_site_safety.py`
- Modify: `.github/workflows/ci.yml`
- Modify: `AGENTS.md`
- Modify: `.site/project.md`

**Interfaces:**
- Consumes: all exports from `site/filter-engine.mjs` and `site/ics-render.mjs` (Task 3), plus `site/data/archive.json` (Task 2).
- Produces: Unified `Events` view (`#tab-events` / `#panel-events`), collapsible calendar drawer (`#toggle-calendar` / `#calendar-body`), `#calendar-scope`, sibling `#archive-status`, `#saved-filter` (`chip chip-saved scene-shared` outside `#scene-chips`), `#download-saved`, clickable card titles via `externalLink()`, cross-tab `localStorage` sync, and updated CI/safety gates.

- [ ] **Step 1: Update safety tests first in `tests/test_site_safety.py`**

Add `"ics-render.mjs"` to `FRONTEND_MODULES` in `tests/test_site_safety.py` and add assertions confirming:
- `#tab-events` and `#panel-events` exist (and `#tab-list`/`#tab-calendar` are removed).
- `#saved-filter` exists outside `#scene-chips` with `scene-shared` class.
- `#archive-status` is not nested inside `#calendar-scope`.

- [ ] **Step 2: Run safety tests to verify new assertions fail**

Run: `python3 -m unittest tests.test_site_safety -v`
Expected: FAIL on missing `#tab-events`, `#saved-filter`, `#archive-status`.

- [ ] **Step 3: Implement HTML, CSS, and JS updates**

- **`site/index.html`**:
  - Wrap `#scene-chips` + sibling `#saved-filter` (`class="chip chip-saved scene-shared"`, `aria-pressed="false"`) in `.chips-row`.
  - Add `<button type="button" class="button" id="download-saved" hidden>Download saved (.ics)</button>` in `.ticket-stub .stub-actions`.
  - Replace `#tab-list` + `#tab-calendar` and `#panel-list` + `#panel-calendar` with `#tab-events` ("Events") + `#panel-events` containing `.calendar-shell` (`#toggle-calendar`, `#calendar-body` with `#prev-month`, `#month-title`, `#today-month`, `#next-month`, `#month-grid`), `#calendar-scope`, sibling `#archive-status`, and `#events-list`.
- **`site/style.css`**:
  - Style `.chips-row`, `.chip-saved`, `.calendar-shell`, `.calendar-bar`, `.calendar-scope`, `.status-banner`, `.past-day`, `.tag-past`, `.card-title a` (with `::after { content: " ↗"; }`), `.save-button`, and mobile (`<= 680px`) responsive adjustments.
- **`site/app.mjs`**:
  - Implement all spec §§2–5 behaviors:
    - `state` additions: `tab: "events"`, `monthPinned: false`, `calendarOpen`, `lastUpdated: ""`, `archive: []`, `archiveLoaded`, `archiveLoading`, `archiveError`, `saved: new Set()`, `savedOnly: false`, `showEndedSaved: false`.
    - `readUrl()` normalizing `when = "all"` when `month`/`day` present; `viewUrl()` passing `month: state.monthPinned ? state.month : ""`.
    - `loadSaved()` / `saveSaved()` (`rva-arts-hub:saved-v1`, type/length/500 cap, `try/catch`) + `storage` listener triggering `ensureArchiveLoaded()` when `savedOnly && saved.size > 0` + `render()` + modal refresh.
    - `ensureArchiveLoaded({ force })` with `response.ok`, `Array.isArray(raw)`, `resolveEffectiveWindow(event) !== null` row filter, terminal `archiveError` unless `force`, and `if (state.tab === "events") render()` in `finally`.
    - `eventCard()` with clickable `<h3>` via `externalLink()`, `Past` tag when `!isActiveAt`, `Save`/`Saved` button in `.card-links`, removing redundant footer `"Event details"` link.
    - `renderCalendar()` with per-day active/past split (today & future strictly active-only), `windowLastLocalDate`, and focus preservation across sync/async `replaceChildren` (removing legacy `querySelector('[data-day="${state.day}"]').focus()` from click handler).
    - `renderEvents()` combining calendar, scope bar, archive/ended-saved status bar, and day-grouped list with bounded range-start clamping.
    - `renderEventModal()` resolving from `state.events` then `state.archive`, preserving server `downloadLink` for active events and client-side `renderCalendarIcs` download button for archived events when `resolveIcsWindow(event) !== null`.
    - `showOnMap()` clearing `savedOnly` / `showEndedSaved` when excluding target.
    - `#download-saved` click handler generating `rva-saved-events.ics` via `renderCalendarIcs` with validated `state.lastUpdated`.
- **Docs & CI**:
  - Add `site/ics-render.mjs` to `node --check` loop in `.github/workflows/ci.yml` and `AGENTS.md`.
  - Update `.site/project.md` description bullet to mention the combined calendar-list archive view and saved favorites.

- [ ] **Step 4: Run full automated verification suite**

Run:
```bash
python3 -m unittest discover -s tests -v
node --test tests/*.mjs
for f in site/app.mjs site/filter-engine.mjs site/ics-render.mjs netlify/lib/ics-render.mjs netlify/functions/calendar-ics.mjs scripts/gh-pages-redirect/redirect.js; do
  node --check "$f" || exit 1
done
```
Expected: All Python tests, Node tests, and syntax checks PASS.

- [ ] **Step 5: Browser verification**

Serve `site/` locally (`python3 -m http.server -d site`) and verify in headless browser (`agent-browser` or Chromium) across desktop and mobile (`390x844`):
- Default Events view renders calendar above list on desktop and collapsed calendar toggle on mobile.
- Clicking a card title points to `event.url` with `target="_blank"` and `rel="noopener noreferrer"`; no duplicate footer "Event details" link.
- Clicking a day trims list; clicking again deselects cleanly with zero console errors and preserved keyboard focus.
- Paging to a past month lazy-loads `data/archive.json` once, shows Archive scope bar, and `Show all upcoming` resets cleanly.
- Saving an event persists across reload, updates `Saved (N)` count, shows `Download saved (.ics)` and produces valid VCALENDAR output, and `Saved` → `Show ended saved` → day click → `Show all upcoming` clears `showEndedSaved` while keeping `savedOnly`.

- [ ] **Step 6: Commit**

```bash
git add site/index.html site/style.css site/app.mjs tests/test_site_safety.py .github/workflows/ci.yml AGENTS.md .site/project.md
git commit -m "feat(site): combine calendar and list view, add lazy archive, saved favorites, and clickable titles"
```
