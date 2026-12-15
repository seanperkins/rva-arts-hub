# RVA Indie Arts Hub v3 Implementation Plan

**Spec:** `docs/superpowers/specs/2026-12-14-rva-scenes-neighborhoods-and-submit-design.md` (Rev 7, commit `b3a6d72`, unanimously approved target `plan-571908f27a97`)
**Locked Invariants:** `.tmp/spec-debate-v3/plan-invariants.md`

## Execution Strategy

Two waves of strictly file-disjoint parallel tracks run in `.worktrees/<track>` via local `swarm` workers, merged onto `main` after each wave, followed by cold cross-vendor diff verification (`swarm panel spawn`) and live rollout (`Netlify Forms` + `breezy` native scrape + `personal-site` manifest sync).

## Wave 1 (Parallel, File-Disjoint)

### Track 1 — `w-core`: `rva_calendar_core` Extensions & `FeedJsonDriver`
- **Files:**
  - `rva_calendar_core/drivers/feed_json.py` (create)
  - `rva_calendar_core/drivers/claude_browser.py` (modify)
  - `rva_calendar_core/drivers/__init__.py` (modify)
  - `rva_calendar_core/geocode.py` (modify)
  - `rva_calendar_core/cache.py` (modify)
  - `rva_calendar_core/validate.py` (modify)
  - `rva_calendar_core/pipeline.py` (modify)
  - `tests/test_feed_json.py` (create)
  - `tests/test_drivers.py` (modify)
  - `tests/test_core_extensions.py` (create)
- **Requirements:**
  1. `FeedJsonDriver`: direct `_PinnedHTTPSConnection(http.client.HTTPSConnection)` (no `urllib.request`, no env proxy), explicit 5-hop HTTPS-only same-host redirect loop closing `resp.close()` + `conn.close()` without draining redirect body, daemon DNS thread with lock-reserved `MAX_STUCK_DNS_THREADS = 2` (released on `start()` error and in worker `finally:`), IPv6-guarded `ipv4_mapped` + strict global-unicast check rejecting multicast/private/loopback/link-local/reserved/unspecified, dual-stack connect + TLS handshake timeout refresh + `check_hostname=True`/`CERT_REQUIRED` + original `Host`/`SNI`, ref-counted `_DeadlineSocket` + `_DeadlineRawIO(io.RawIOBase)` (`readable() -> True`, idempotent `close()`, survives `HTTPConnection.getresponse()` detach on `Connection: close`), 5 MiB chunked cap, immutable-`bytes` per-run URL memoization, fail-closed `ScrapeError`, Tribe Events + Squarespace parsers with shared word-boundary `includeKeywords`/`excludeKeywords`, `TICKETING_DOMAINS` URL priority, `urljoin` + `is_safe_http_url` + `host_allowed` re-check, cost parsing, and `source`/`sourceUrl` provenance using human `url`.
  2. `ClaudeBrowserDriver(session: str | None = None)`: validate `^[a-zA-Z0-9_-]{1,64}$`, reject `"default"` (case-insensitive) with `ValueError`; inject `AGENT_BROWSER_SESSION` and `AGENT_BROWSER_IDLE_TIMEOUT_MS="600000"` into `browser_env`; route `_close_browser(session=self.session)` to `["agent-browser", "--session", session, "close"]` with `AGENT_BROWSER_SESSION=session` when set, keeping exact bare `["agent-browser", "close"]` when `session is None`.
  3. `Geocoder.__init__`: add optional `cache_path: Path | None = None` and `seed_venues_path: Path | None = None` (default `None`, preserving existing behavior; when `cache_path` is set, seed missing normalized keys read-only from `seed_venues_path` and persist updates to `cache_path`).
  4. `cache.py` / `validate.py` / `pipeline.py`: add `is_fallback_expired(last_success_at, now_utc, max_age_days=MAX_FALLBACK_AGE_DAYS) -> bool`, add optional `accounted_sources: set[str] | None = None` to `validate_events` / `_regression_errors`, extend `VerticalConfig` with backwards-compatible optional fields (`profile: str | Profile`, `data_subdir`, `sources_file`, `cache_dir_override`, `write_feeds`, `merge_mode`, `default_cache_ttl_hours`), wire `merge_mode="replace"` + `accounted_sources` (clean `"empty"` and proven `is_fallback_expired` sources only) and verify `only_sources` preserves `"ok"` + non-expired `"cached-fallback"` rows and `health.json`.
- **Verification:** `python3 -m unittest discover -s tests -v`

### Track 2 — `w-neighborhoods`: Neighborhood Classifier & Shared JS/ICS Filter Engine
- **Files:**
  - `hub_lib/__init__.py` (create)
  - `hub_lib/neighborhoods.py` (create)
  - `site/filter-engine.mjs` (modify)
  - `netlify/lib/ics-render.mjs` (modify)
  - `netlify/functions/calendar-ics.mjs` (modify if needed)
  - `tests/test_neighborhoods.py` (create)
  - `tests/test_dynamic_ics.mjs` (modify)
- **Requirements:**
  1. `hub_lib/neighborhoods.py`: canonical 12-neighborhood registry (`NEIGHBORHOODS`, `NEIGHBORHOOD_IDS`) + deterministic `classify_neighborhood(event, venues)` implementing Step 0 manual override, Step 1 normalized street/venue landmark lookup (all seed & border venues from Spec §3.2), Step 2 coarse/city-only address guard (no street digit skips Step 3 polygons), Step 3 11-polygon central Richmond partition covering `[37.50..37.59, -77.52..-77.40]` with inclusive edges, Step 4 word-boundary text & unambiguous outer municipalities/ZIPs, Step 5 outer metro box (`37.25..37.80`, `-77.75..-77.15`) → `"greater-rva"` or `""`.
  2. `site/filter-engine.mjs`: 8 canonical `SCENES` / `SCENE_IDS`, 12 canonical `NEIGHBORHOODS` / `NEIGHBORHOOD_IDS`, `MAX_NEIGHBORHOOD_CHARS = 240`, `SUPPORTED_ICS_PARAMS` including `"neighborhood"`, strict case-sensitive key + exact lowercase slug parsing in `parseQueryState`, canonical `buildCanonicalQuery`, `filterEvents` defaulting `neighborhoods = []`.
  3. `netlify/lib/ics-render.mjs:130`: update description to `"Indie arts events across Richmond, VA."`. Verify `netlify/functions/calendar-ics.mjs` derives `Netlify-Vary` from `SUPPORTED_ICS_PARAMS`, passes `neighborhoods` to `filterEvents`, and keeps `?event=` bypassing collection filters.
- **Verification:** `python3 -m unittest tests/test_neighborhoods.py -v && node --test tests/*.mjs && node --check site/filter-engine.mjs && node --check netlify/lib/ics-render.mjs && node --check netlify/functions/calendar-ics.mjs`

### Track 3 — `w-native`: 5 Native Scenes, `scenes/registry.py`, `scrape_native.py`, `update_native.py` & LaunchAgent
- **Files:**
  - `scenes/__init__.py` (create)
  - `scenes/registry.py` (create)
  - `scenes/film/sources.json` (create)
  - `scenes/comedy/sources.json` (create)
  - `scenes/makers/sources.json` (create)
  - `scenes/drag-circus/sources.json` (create)
  - `scenes/lit/sources.json` (create)
  - `scenes/manual-events.json` (create)
  - `scripts/scrape_native.py` (create)
  - `scripts/update_native.py` (create)
  - `scripts/launchd/com.rva-arts-hub.native-scenes.plist` (create)
- **Requirements:**
  1. `scenes/registry.py`: `ALL_SCENES` (8 scenes with slugs, labels, shorts, kind), `NATIVE_SCENES` (5 `VerticalConfig` factories with `Profile(slug, _ARTS_STATUSES, True, True)`, `data_subdir="data"`, `sources_file="sources.json"`, `cache_dir_override=REPO_ROOT / ".cache" / "native" / slug`, `write_feeds=False`, `merge_mode="replace"`, `default_cache_ttl_hours=36`), shared native browser prompt template (ticket-page price lookup, `agent-browser get attr @eN href` + `open` + `wait --load networkidle` + `snapshot`, direct-ticket-URL preference, graceful secondary-page fallback).
  2. All 5 `scenes/<slug>/sources.json` files matching Spec §2.3 verbatim (including `url` vs `feedUrl` split, `cacheTtlHours: 36`, strict Gallery5 `film > comedy > drag-circus > lit > makers` and Poe `lit > makers` disjoint `excludeKeywords` supersets).
  3. `scenes/manual-events.json`: initial `{"events": []}`.
  4. `scripts/scrape_native.py`: CLI (`--scene`, `--sources`, `--structured-only`, `--browser-session` matching `^rva-native-[a-zA-Z0-9_-]{1,52}$`, `--force`, `--allow-regression`, `--stats`, `--clear-cache`, `--dry-run`), single shared `FeedJsonDriver()` + `ClaudeBrowserDriver(session=...)` + `Geocoder(cache_path=..., seed_venues_path=...)` (`None` in `--dry-run`), per-scene crash isolation, `finally:` best-effort `agent-browser --session <session> close`.
  5. `scripts/update_native.py` + `scripts/launchd/com.rva-arts-hub.native-scenes.plist`: `REPO_ROOT` anchoring + `os.chdir(REPO_ROOT)`, `PipelineLock(REPO_ROOT / ".cache/native-update.lock", stale_seconds=10800)`, per-owner unique `rva-native-<pid>-<8hex>` session persisted/cleared in `.cache/native/active-session.json` inside `lock.run_fenced(...)` (malformed JSON tolerated, regex-validated before argv), startup reaping of prior session + `.cache/native/stage-*` via `shutil.rmtree`, scoped interrupted-run recovery under `lock.run_fenced(...)`, `scrape_native.py` launched with `start_new_session=True` + 7200s timeout killing child process group only (`os.killpg(proc.pid, ...)` never pgid 0), `os.lstat` `S_ISREG` + `shutil.copyfile`, fenced publish (`git fetch`, upstream overlap check, `reset --hard origin/main`, `clean -fd -- scenes/*/data`, copy staged back, `100644` + strict regex check, `git diff --cached --quiet`, commit, push without force/rebase), `finally:` closing own session first then clearing `active-session.json` and rolling back checkout strictly inside `lock.run_fenced(...)` (catching `LockHeldError` without touching checkout).

## Wave 2 (Parallel After Wave 1 Merge to `main`, File-Disjoint)

### Track 4 — `w-aggregate`: `scripts/aggregate.py`, GitHub Workflows & Integration Tests
- **Files:**
  - `scripts/aggregate.py` (modify)
  - `.github/workflows/update-hub.yml` (modify)
  - `.github/workflows/deploy.yml` (modify)
  - `.github/workflows/_deploy-pages.yml` (modify)
  - `tests/test_native_scenes.py` (create)
  - `tests/test_hub_aggregate.py` (modify)
- **Requirements:**
  1. `scripts/aggregate.py`: read 3 verticals + 5 native scenes passing native `Profile` objects; ingest `scenes/manual-events.json` (graceful runtime degradation on unreadable/malformed JSON, expiry pruning, `dance` defaults with explicit `startTime`, explicit `is_safe_http_url` on `url`/`sourceUrl` before `venues.json` merge, reject `lat`/`lng` overwriting existing `venueKey` coords, per-row validation, per-scene dedup only); classify every event with `hub_lib.neighborhoods.classify_neighborhood`; preserve all-failed guard when native files don't exist yet; report scene `status="failed"` when all configured sources fail with 0 events; always emit 8 per-scene ICS/RSS feeds; update `HUB_DESCRIPTION`.
  2. Workflows: `_deploy-pages.yml` drops `inputs.ref` and checks out `ref: main` under `concurrency: { group: "pages", cancel-in-progress: false }`; `deploy.yml` adds `if: github.ref == 'refs/heads/main'` and drops `ref`; `update-hub.yml` adds `concurrency: { group: "update-hub", cancel-in-progress: false }`, `push` trigger on `['scenes/*/data/**', 'scenes/manual-events.json']` with `github.actor != 'github-actions[bot]'`, `ref: main` checkout, 3-attempt non-ff push retry loop, and drops `commit_sha`/`ref`.
  3. Comprehensive `tests/test_native_scenes.py` + `tests/test_hub_aggregate.py` covering every Spec §6.1 requirement including Gallery5 `"Cinema Variety"` + structural config-invariant disjointness test across all 5 `sources.json`, `update_native.py` fenced publish/rollback/lock-loss/symlink/recovery/session tests, `dance` manual event fixture, and 8-scene aggregation.
- **Verification:** `python3 -m unittest discover -s tests -v`

### Track 5 — `w-ui`: 8-Scene Playbill UI, Neighborhood Filter, Netlify Forms & Safety Tests
- **Files:**
  - `site/index.html` (modify)
  - `site/style.css` (modify)
  - `site/app.mjs` (modify)
  - `tests/test_site_safety.py` (modify)
  - `AGENTS.md` (modify)
  - `.site/project.md` (modify)
- **Requirements:**
  1. `site/index.html`: 8-scene metadata & masthead dek; `<select id="neighborhood">` in filter bar; `#open-submit` & `#footer-submit` triggers; static `<dialog id="submit-modal">` + `<form id="submit-form" name="event-submission" method="POST" data-netlify="true" netlify-honeypot="bot-field">` with `.hp-field`, exact 8 canonical scenes + `other`, exact 12 canonical neighborhoods + `""`; add `form-action 'self'` to CSP `<meta>`.
  2. `site/style.css`: all 16 WCAG AA (`>= 4.5:1` vs `#ffffff`) `--stamp-*` colors (light & dark), `.hp-field` visually hidden rule, responsive 8-chip & `#submit-modal` styling.
  3. `site/app.mjs`: wire `neighborhoods` through all state/URL/filter/ticket/map paths; `<select id="neighborhood">` single-vs-multi combined synthetic `<option>`; `"All"` + 8 scene toggle/solo chips with 8-of-8 normalization back to `All`; `"empty"` neutral Source Health badge; `#submit-form` AJAX POST with `inFlight` guard, `isSafeHttpUrl`, non-Netlify origin notice, `finally` re-enable; `textContent`-only DOM construction throughout.
  4. `tests/test_site_safety.py`: programmatic WCAG `>= 4.5:1` check for all 16 `--stamp-*` colors, `.hp-field`, CSP `form-action 'self'`, static Netlify Form markup, 3-way parity of `#submit-form` `<select>` options against Python `SCENES`/`NEIGHBORHOODS`, updated `WorkflowTest` for latest-`main` Pages checkout + `main`-ref guards + `update-hub.yml` concurrency/retry.
  5. Update `AGENTS.md` and `.site/project.md`.
- **Verification:** `python3 -m unittest tests/test_site_safety.py -v && node --check site/app.mjs`

## Integration, Cold Diff Verification & Live Rollout

1. Merge Wave 1 tracks (`w-core`, `w-neighborhoods`, `w-native`) onto `main`, remove Wave 1 worktrees, run full verification suite.
2. Cut Wave 2 worktrees (`w-aggregate`, `w-ui`), run in parallel, merge onto `main`, remove Wave 2 worktrees, run full verification suite (`python3 -m unittest discover -s tests -v && node --test tests/*.mjs` + 5-file `node --check`).
3. Run cold cross-vendor diff verification panel (`swarm panel check --base 75852ba` + `swarm panel spawn` using fresh cold verifier sessions) until `swarm verdicts --sha <HEAD>` exits `0`.
4. Enable Netlify Form Detection (`netlify-project-services-updater` `operation: "update-forms"`, `forms: "enabled"`), push `main` to `origin`, confirm CI + Netlify deploy, provision `/Users/breezy/sites/rva-arts-hub-native` + LaunchAgent on `breezy`, run live `scrape_native.py` + push native data, verify live production (8 scenes, `/calendar.ics?neighborhood=...`, Netlify Forms end-to-end POST + cleanup), and sync `.site/project.md` into `personal-site`.
