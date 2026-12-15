---
schemaVersion: 1
slug: rva-arts-hub
title: "RVA Indie Arts Hub"
tagline: "Eight Richmond indie arts scenes on one calendar, with neighborhood filters."
why: "Richmond's indie arts listings are spread across venue calendars and community sites. The hub brings them together so it's easier to find a show nearby."
kind: data
tags: ["rva", "calendar", "python"]
launched: 2026-12-14
links:
  play: https://rva-arts-hub.netlify.app
  repo: https://github.com/seanperkins/rva-arts-hub
cover: ./cover.png
coverAlt: "RVA Indie Arts Hub playbill header showing eight scene filter chips, neighborhood and price filters, a live ICS subscription ticket stub, and the Events, Map, and Source Health tabs."
screenshots:
  - src: ./shots/calendar-list.png
    alt: "Combined month calendar above the day-grouped event list with Saturday, December 19 selected, scene-colored calendar chips, clickable external event titles, and Saved toggles."
    device: desktop
  - src: ./shots/map-view.png
    alt: "Interactive Richmond venue map with color-coded scene markers, an open event popup at Coalition Theater in the Arts District, and the eight-scene legend."
    device: desktop
  - src: ./shots/mobile-dark.png
    alt: "Mobile dark-mode view with the calendar collapsed behind a Show calendar toggle above date-grouped event cards with clickable titles and Saved bookmarks."
    device: phone
palette:
  source: "site/style.css (Richmond Playbill light and dark themes)."
  light:
    ground: "#ede4d3"
    surface: "#fcf9f2"
    ink: "#191512"
    muted: "#5a5149"
    rule: "#d4c8b6"
    accent: "#9e1b3b"
  dark:
    ground: "#12100e"
    surface: "#221e1a"
    ink: "#f4ede2"
    muted: "#beb4a6"
    rule: "#3b342d"
    accent: "#f5829e"
facts:
  platform: ["web", "ICS", "RSS"]
  tech: ["Python", "JavaScript", "Leaflet", "Netlify"]
  builtWith: "Python and vanilla JS, written with Claude Code"
---

- Covers Richmond burlesque, social dance, figure drawing, indie film, comedy & improv, makers & galleries, drag & circus, and spoken word & lit in a combined calendar-and-list view (with a rolling 12-month archive) plus an interactive map.
- Lets visitors bookmark favorite shows locally and download a personal `.ics` calendar of saved events.
- Filters listings and live calendar subscriptions by neighborhood.
- Accepts community submissions for shows and recurring venues for review.
- Generates dynamic live-filtered ICS subscriptions and shareable event deep-links on the fly.
- Shows the health and age of every upstream source.
