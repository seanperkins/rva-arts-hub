# Agent notes

Read `README.md` for layout and commands. The design spec under `docs/superpowers/specs/` is authoritative.

## Verify

```bash
python3 -m unittest discover -s tests -v
node --test tests/*.mjs
for f in site/app.mjs site/filter-engine.mjs netlify/lib/ics-render.mjs netlify/functions/calendar-ics.mjs scripts/gh-pages-redirect/redirect.js; do
  node --check "$f" || exit 1
done
```

## Security invariants (`tests/test_site_safety.py`)

- Build DOM with `createElement` and `textContent` only. No HTML-string sinks, including through Leaflet: pass popups a node, never a string.
- No inline scripts, `<style>` blocks or `style` attributes; the CSP forbids them.
- Outbound HTTP links go through `externalLink()` in `site/app.mjs`, which applies `safeHref()` and `rel="noopener noreferrer"`. Calendar subscription and download links use the trusted `/calendar.ics` endpoint and `rel="nofollow"`.
- Leaflet stays pinned at 1.9.4 with SRI. Changing the tile host means changing the CSP too.
- Third-party actions are pinned to full commit SHAs.

## Data the frontend reads (`site/data/`)

- `events.json`: `{lastUpdated, events: [...]}`, with `scene` (`burlesque`, `dance`, `figure-drawing`), `venueKey`, and `uid` for calendar-eligible events.
- `venues.json`: `{<venue key>: {lat, lng, address}}`.
- `health.json`: `{scenes: {<scene>: {status, lastSuccessAt, lastUpdated, eventCount, sources: [{source, status, eventCount, lastSuccessAt, error}]}}}`. Timestamps only; ages are computed in the browser.

`site/filter-engine.mjs` defines the filters used by the frontend and by `netlify/functions/calendar-ics.mjs`.
