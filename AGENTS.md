# Agent notes

Read `README.md` for layout and commands. The design spec under `docs/superpowers/specs/` is authoritative.

## Verify

```bash
python3 -m unittest discover -s tests -v
node --test tests/*.mjs
for f in site/app.mjs site/filter-engine.mjs site/ics-render.mjs netlify/lib/ics-render.mjs netlify/functions/calendar-ics.mjs scripts/gh-pages-redirect/redirect.js; do
  node --check "$f" || exit 1
done
```

## Security invariants (`tests/test_site_safety.py`)

- Build DOM with `createElement` and `textContent` only. No HTML-string sinks, including through Leaflet: pass popups a node, never a string.
- No inline scripts, `<style>` blocks or `style` attributes; the CSP forbids them.
- The static Netlify submission form uses a CSS-hidden honeypot and CSP `form-action 'self'`.
- Outbound HTTP links go through `externalLink()` in `site/app.mjs`, which applies `safeHref()` and `rel="noopener noreferrer"`. Calendar subscription and download links use the trusted `/calendar.ics` endpoint and `rel="nofollow"`.
- Leaflet stays pinned at 1.9.4 with SRI. Changing the tile host means changing the CSP too.
- Third-party actions are pinned to full commit SHAs.

## Data the frontend reads (`site/data/`)

- `events.json`: `{lastUpdated, events: [...]}`, with `scene` (`burlesque`, `dance`, `figure-drawing`, `film`, `comedy`, `makers`, `drag-circus`, `lit`), `venueKey`, `neighborhood` (a canonical slug or `""`), and `uid` for calendar-eligible events.
- `venues.json`: `{<venue key>: {lat, lng, address}}`.
- `health.json`: `{scenes: {<scene>: {status, lastSuccessAt, lastUpdated, eventCount, sources: [{source, status, eventCount, lastSuccessAt, error}]}}}`. Timestamps only; ages are computed in the browser.

`site/filter-engine.mjs` defines the filters used by the frontend and by `netlify/functions/calendar-ics.mjs`.
The `scenes/` directory holds the scene registry, native scene sources, and manually reviewed events. `hub_lib/neighborhoods.py` holds the neighborhood registry and classifier. Keep both registries in sync with the frontend filter engine and the static submission form.
