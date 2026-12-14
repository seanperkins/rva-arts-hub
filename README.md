# RVA Indie Arts Hub

One calendar for Richmond, VA burlesque, social dance and figure drawing:
<https://seanperkins.github.io/rva-arts-hub/>

## Layout

| Path | What it is |
|---|---|
| `rva_calendar_core/` | Shared Python core (stdlib only) used by the hub and the three calendars |
| `scripts/aggregate.py` | Pulls the three calendars into `site/data/` |
| `site/` | Zero-build static frontend published to GitHub Pages |
| `.github/workflows/` | CI, deploy on push, daily data refresh |
| `scripts/launchd/` | Optional macOS schedule for a local refresh |

Design: `docs/superpowers/specs/2026-12-13-rva-indie-arts-hub-design.md`.

## Run it

```bash
python3 scripts/aggregate.py --mode local   # sibling checkouts; --mode remote reads the live sites
python3 -m http.server -d site 8000         # then open http://localhost:8000
python3 -m unittest discover -s tests -v    # offline tests
```

Tests need Python 3.11+ and Node (for the JavaScript checks).

## Calendars that feed the hub

- [Burlesque](https://seanperkins.github.io/rva-burlesque-calendar/)
- [Social dance](https://seanperkins.github.io/rva-dance-calendar/)
- [Figure drawing](https://seanperkins.github.io/rva-figure-drawing/)

Each calendar stays independently deployable. Its `scripts/_core_bootstrap.py` finds the core in this order:

1. `RVA_CALENDAR_CORE_PATH`
2. an installed `rva_calendar_core` package
3. a sibling `rva-arts-hub` checkout
4. otherwise it exits with an error
