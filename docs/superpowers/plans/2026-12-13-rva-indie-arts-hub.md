# RVA Indie Arts Hub & Shared Self-Healing Calendar Core — Implementation Plan

Spec: `docs/superpowers/specs/2026-12-13-rva-indie-arts-hub-design.md` (Rev 5, locked `6aa9e62` / `plan-58650cd7caf8`)

## Execution Waves & Parallel Tracks

### Wave 1 — Shared Core & Hub Frontend/Workflows (Parallel in `rva-arts-hub`)

- **Track 1 (`w-core-engine`) — Shared Python Calendar Core (`rva_calendar_core`)**
  - Worktree: `/Users/sean/sites/rva-arts-hub/.worktrees/core-engine` (branch `swarm/core-engine`)
  - Owned files:
    - `pyproject.toml`
    - `rva_calendar_core/__init__.py`
    - `rva_calendar_core/schema.py`
    - `rva_calendar_core/validate.py`
    - `rva_calendar_core/merge.py`
    - `rva_calendar_core/cache.py`
    - `rva_calendar_core/health.py`
    - `rva_calendar_core/ics.py`
    - `rva_calendar_core/rss.py`
    - `rva_calendar_core/geocode.py`
    - `rva_calendar_core/lock.py`
    - `rva_calendar_core/pipeline.py`
    - `rva_calendar_core/cli.py`
    - `rva_calendar_core/drivers/__init__.py`
    - `rva_calendar_core/drivers/base.py`
    - `rva_calendar_core/drivers/claude_browser.py`
    - `rva_calendar_core/drivers/playwright_js.py`
    - `tests/test_schema_validate.py`
    - `tests/test_merge.py`
    - `tests/test_ics_rss.py`
    - `tests/test_geocode_cache_health.py`
    - `tests/test_drivers.py`
  - Verification: `python3 -m unittest discover -s tests -v` (all 5 test modules green, zero external deps).

- **Track 2 (`w-hub-site`) — Hub Zero-Build Frontend, Workflows, Docs & Static Safety Tests**
  - Worktree: `/Users/sean/sites/rva-arts-hub/.worktrees/hub-site` (branch `swarm/hub-site`)
  - Owned files:
    - `site/index.html`
    - `site/style.css`
    - `site/app.js`
    - `.github/workflows/_deploy-pages.yml`
    - `.github/workflows/ci.yml`
    - `.github/workflows/deploy.yml`
    - `.github/workflows/update-hub.yml`
    - `scripts/launchd/com.rva-arts-hub.update.plist`
    - `README.md`
    - `AGENTS.md`
    - `.site/project.md`
    - `tests/test_site_safety.py`
  - Verification: `python3 -m unittest tests/test_site_safety.py -v && node --check site/app.js`.

Coordinator merges Track 1 and Track 2 onto `rva-arts-hub` `main` before starting Wave 2.

### Wave 2 — Hub Aggregator & All 3 Vertical Repo Migrations (4 Parallel Tracks)

- **Track 3 (`w-hub-agg`) — Unified Atomic Hub Aggregator (`rva-arts-hub`)**
  - Worktree: `/Users/sean/sites/rva-arts-hub/.worktrees/hub-agg` (branch `swarm/hub-agg`)
  - Owned files:
    - `scripts/aggregate.py`
    - `scripts/update_hub.sh`
    - `tests/test_hub_aggregate.py`
  - Verification: `python3 -m unittest discover -s tests -v`.

- **Track 4 (`w-mig-burlesque`) — `rva-burlesque-calendar` Parity Migration**
  - Worktree: `/Users/sean/sites/rva-burlesque-calendar/.worktrees/hub-migration` (branch `swarm/hub-migration`)
  - Owned files:
    - `.gitignore`, `.site/project.md`
    - `scripts/_core_bootstrap.py`, `scripts/calendar_config.py`, `scripts/validate.py`, `scripts/run_pipeline.py`
    - `scripts/sources.json`, `scripts/scrape.py`, `scripts/generate_ics.py`, `scripts/generate_rss.py`, `scripts/geocode.py`, `scripts/update.sh`
    - `scripts/scrapers/{__init__,base,cache,claude_scraper,merge}.py`
    - `site/index.html`, `site/app.js`, `site/style.css`
    - `tests/test_pipeline.py`
  - Verification: `RVA_CALENDAR_CORE_PATH=/Users/sean/sites/rva-arts-hub python3 -m unittest discover -s tests -v && node --check site/app.js`.

- **Track 5 (`w-mig-dance`) — `rva-dance-calendar` Parity Migration**
  - Worktree: `/Users/sean/sites/rva-dance-calendar/.worktrees/hub-migration` (branch `swarm/hub-migration`)
  - Owned files:
    - `.gitignore`, `.site/project.md`
    - `scripts/_core_bootstrap.py`, `scripts/calendar_config.py`, `scripts/validate.py`, `scripts/validate.sh`, `scripts/run_pipeline.py`
    - `scripts/sources.json`, `scripts/scrape.py`, `scripts/merge.py`, `scripts/generate_ics.py`, `scripts/generate_rss.py`, `scripts/geocode.py`, `scripts/update.sh`, `scripts/notify.sh`
    - `scripts/launchd/com.rva-dance.update.plist`
    - `site/index.html`, `site/app.js`, `site/style.css`
    - `tests/test_pipeline.py`
  - Verification: `RVA_CALENDAR_CORE_PATH=/Users/sean/sites/rva-arts-hub python3 -m unittest discover -s tests -v && node --check site/app.js`.

- **Track 6 (`w-mig-figure`) — `rva-figure-drawing-calendar` Parity Migration & Map View**
  - Worktree: `/Users/sean/sites/rva-figure-drawing-calendar/.worktrees/hub-migration` (branch `swarm/hub-migration`)
  - Owned files:
    - `.gitignore`, `.site/project.md`
    - `scripts/_core_bootstrap.py`, `scripts/calendar_config.py`, `scripts/validate.py`, `scripts/run_pipeline.py`, `scripts/geocode.py`
    - `scripts/sources.json`, `scripts/scrape.py`, `scripts/generate-ics.py`, `scripts/generate-rss.py`, `scripts/update.sh`
    - `scripts/scrapers/{__init__,base,cache,claude_scraper}.py`
    - `site/index.html`, `site/app.js`, `site/style.css`, `site/data/venues.json`
    - `tests/test_pipeline.py`
  - Verification: `RVA_CALENDAR_CORE_PATH=/Users/sean/sites/rva-arts-hub python3 -m unittest discover -s tests -v && node --check site/app.js`.

### Post-Wave-2 Integration & Phase 2 Cold Diff Panel
1. Merge Wave 2 branches cleanly onto each repo's `main` (removing worktrees after merge).
2. Regenerate deterministic vertical feeds (`calendar.ics`, `feed.xml`/`feed.rss`, `venues.json`, `health.json`) and initial Hub aggregated snapshot (`python3 scripts/aggregate.py --mode local`) so every site works out of the box.
3. Run all 4 repos' full `unittest` suites + `node --check` + byte-idempotency verification.
4. Run cold cross-vendor diff verification panel (`swarm panel check` + `swarm panel spawn`) across `rva-arts-hub` and vertical migrations until `swarm verdicts` exits `0`.
5. Retire all seats, remove disposable `.tmp/` scratch dirs, and present exact SHAs and verification evidence to Sean.
