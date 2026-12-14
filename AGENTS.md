# Agent notes

Read `README.md` for layout and commands. The design spec under `docs/superpowers/specs/` is authoritative.

## Verify

```bash
python3 -m unittest discover -s tests -v && node --check site/app.js
```

## Security invariants (`tests/test_site_safety.py`)

- Build DOM with `createElement` and `textContent` only. No HTML-string sinks, including through Leaflet: pass popups a node, never a string.
- No inline scripts, `<style>` blocks or `style` attributes; the CSP forbids them.
- Every outbound link goes through `externalLink()` in `site/app.js`, which applies `safeHref()` and `rel="noopener noreferrer"`.
- Leaflet stays pinned at 1.9.4 with SRI. Changing the tile host means changing the CSP too.
- Third-party actions are pinned to full commit SHAs.

## Data the frontend reads (`site/data/`)

- `events.json`: `{lastUpdated, events: [...]}`; each event carries `scene` (`burlesque`, `dance`, `figure-drawing`), `venueKey`, `verticalUrl`.
- `venues.json`: `{<venue key>: {lat, lng, address}}`.
- `feeds.json`: `[{slug, name, file, count}]`; `file` must match `calendar(-name)?.ics`.
- `health.json`: `{scenes: {<scene>: {status, lastSuccessAt, lastUpdated, eventCount, sources: [{source, status, eventCount, lastSuccessAt, error}]}}}`. A flat `{sources: [{scene, id, ...}]}` list is also accepted. Timestamps only; ages are computed in the browser.
