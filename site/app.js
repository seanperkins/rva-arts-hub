"use strict";

const SCENES = {
  burlesque: {
    label: "Burlesque",
    short: "Burl",
    marker: "#9b1b3f",
    url: "https://seanperkins.github.io/rva-burlesque-calendar/",
  },
  dance: {
    label: "Social Dance",
    short: "Dance",
    marker: "#5b3cc4",
    url: "https://seanperkins.github.io/rva-dance-calendar/",
  },
  "figure-drawing": {
    label: "Figure Drawing",
    short: "Draw",
    marker: "#1d5bbf",
    url: "https://seanperkins.github.io/rva-figure-drawing/",
  },
};
const SCENE_IDS = Object.keys(SCENES);
const WHEN = ["all", "tonight", "weekend", "week", "month"];
const COST = ["all", "free", "paid"];
const TIME_ZONE = "America/New_York";
const TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const FEED_FILE = /^calendar(-[a-z-]+)?\.ics$/;
const DAY_MS = 86400000;
const STALE_DAYS = 7;
const RICHMOND = [37.5407, -77.436];
const SHARED_MARKER = "#1d1a17";

const state = {
  events: [],
  venues: new Map(),
  health: null,
  loadError: false,
  filters: { scenes: new Set(SCENE_IDS), when: "all", cost: "all", q: "" },
  tab: "list",
  month: "",
  day: "",
  map: null,
  markers: null,
};

const byId = (id) => document.getElementById(id);

/* ---------- DOM and link helpers ---------- */

function safeHref(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

function el(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = options.text;
  node.append(...children.filter(Boolean));
  return node;
}

function externalLink(url, text) {
  const href = safeHref(url);
  if (!href) return el("span", { text });
  const link = el("a", { text });
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function scenePill(scene) {
  return el("span", { className: `pill scene-${scene}`, text: SCENES[scene].label });
}

/* ---------- Dates (all calendar dates are Richmond wall-clock strings) ---------- */

function richmondNow() {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone: TIME_ZONE,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    })
      .formatToParts(new Date())
      .map((part) => [part.type, part.value]),
  );
  return { date: `${parts.year}-${parts.month}-${parts.day}`, time: `${parts.hour}:${parts.minute}` };
}

function utcDate(iso) {
  return new Date(`${iso}T00:00:00Z`);
}

function addDays(iso, days) {
  return new Date(utcDate(iso).getTime() + days * DAY_MS).toISOString().slice(0, 10);
}

function formatDay(iso, options) {
  return new Intl.DateTimeFormat("en-US", { timeZone: "UTC", ...options }).format(utcDate(iso));
}

function dayLabel(iso, today) {
  const full = formatDay(iso, { weekday: "long", month: "long", day: "numeric" });
  if (iso === today) return `Today · ${full}`;
  if (iso === addDays(today, 1)) return `Tomorrow · ${full}`;
  return full;
}

function formatClock(value) {
  const [hours, minutes] = value.split(":").map(Number);
  return `${hours % 12 || 12}:${String(minutes).padStart(2, "0")} ${hours < 12 ? "AM" : "PM"}`;
}

function timeRange(event) {
  if (!event.startTime) return "All day";
  if (!event.endTime) return formatClock(event.startTime);
  return `${formatClock(event.startTime)} – ${formatClock(event.endTime)}`;
}

function isDateTBA(event) {
  return event.dateTBA === true || !event.date;
}

function lastDay(event) {
  return event.endDate || event.date;
}

function hasEnded(event, now) {
  if (isDateTBA(event)) return false;
  let day = lastDay(event);
  let time = event.endTime;
  if (event.startTime && !time) {
    const [hours, minutes] = event.startTime.split(":").map(Number);
    const end = hours + 2;
    if (end >= 24) day = addDays(day, 1);
    time = `${String(end % 24).padStart(2, "0")}:${String(minutes).padStart(2, "0")}`;
  } else if (!event.endDate && event.startTime && time <= event.startTime) {
    day = addDays(day, 1);
  }
  return day < now.date || (day === now.date && (time || "23:59") <= now.time);
}

/* ---------- Filters and URL ---------- */

function parseFilters(search) {
  const params = new URLSearchParams(search);
  const scenes = (params.get("scenes") || "").split(",").filter((id) => SCENE_IDS.includes(id));
  return {
    scenes: new Set(scenes.length ? scenes : SCENE_IDS),
    when: WHEN.includes(params.get("when")) ? params.get("when") : "all",
    cost: COST.includes(params.get("cost")) ? params.get("cost") : "all",
    q: (params.get("q") || "").slice(0, 100),
  };
}

function syncUrl() {
  const { scenes, when, cost, q } = state.filters;
  const params = new URLSearchParams();
  if (scenes.size < SCENE_IDS.length) params.set("scenes", SCENE_IDS.filter((id) => scenes.has(id)).join(","));
  if (when !== "all") params.set("when", when);
  if (cost !== "all") params.set("cost", cost);
  if (q) params.set("q", q);
  const query = params.toString();
  history.replaceState(null, "", query ? `?${query}` : location.pathname);
}

function dateWindow(when, today) {
  if (when === "tonight") return [today, today];
  if (when === "week") return [today, addDays(today, 6)];
  if (when === "month") {
    const date = utcDate(today);
    const end = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 0));
    return [today, end.toISOString().slice(0, 10)];
  }
  const weekday = utcDate(today).getUTCDay();
  const sunday = addDays(today, (7 - weekday) % 7);
  const friday = addDays(sunday, -2);
  return [friday > today ? friday : today, sunday];
}

function costKind(event) {
  const text = String(event.cost || "");
  if (typeof event.costValue === "number") return event.costValue > 0 ? "paid" : "free";
  if (/\$\s*[1-9]|\bpaid\b/i.test(text)) return "paid";
  return /\bfree\b/i.test(text) ? "free" : "unknown";
}

function searchText(event) {
  return [
    event.title,
    event.location,
    event.address,
    event.description,
    event.instructor,
    SCENES[event.scene].label,
    ...eventTags(event),
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

function eventTags(event) {
  return [...(event.tags || []), ...(event.danceStyles || [])].map(String);
}

function filteredEvents() {
  const { scenes, when, cost, q } = state.filters;
  const now = richmondNow();
  const range = when === "all" ? null : dateWindow(when, now.date);
  const needle = q.trim().toLowerCase();
  return state.events.filter(
    (event) =>
      scenes.has(event.scene) &&
      !hasEnded(event, now) &&
      (!range || (!isDateTBA(event) && event.date <= range[1] && lastDay(event) >= range[0])) &&
      (cost === "all" || costKind(event) === cost) &&
      (!needle || searchText(event).includes(needle)),
  );
}

/* ---------- Event cards and list view ---------- */

function eventCard(event) {
  const cancelled = event.status === "cancelled";
  const title = cancelled ? `[CANCELLED] ${event.title}` : event.title;
  const place = [event.location, event.address].filter(Boolean).join(" · ");
  const tags = eventTags(event);
  const scene = SCENES[event.scene];
  return el("article", { className: `card scene-${event.scene}${cancelled ? " cancelled" : ""}` }, [
    el("div", { className: "row meta" }, [
      scenePill(event.scene),
      el("span", { text: isDateTBA(event) ? "Date TBA" : timeRange(event) }),
      event.cost ? el("span", { className: "tag", text: event.cost }) : null,
      event.status === "tentative" || event.tentative ? el("span", { className: "tag", text: "Tentative" }) : null,
      event.status === "projected" ? el("span", { className: "tag", text: "Expected (recurring)" }) : null,
    ]),
    el("h4", { text: title }),
    place ? el("p", { className: "meta", text: place }) : null,
    tags.length ? el("div", { className: "row" }, tags.map((tag) => el("span", { className: "tag", text: tag }))) : null,
    event.description ? el("p", { text: event.description }) : null,
    el("p", { className: "row" }, [
      safeHref(event.url) ? externalLink(event.url, "Event details") : null,
      externalLink(safeHref(event.verticalUrl) || scene.url, `${scene.label} calendar`),
    ]),
  ]);
}

function emptyMessage() {
  return state.loadError
    ? "Event data could not be loaded. Try again later, or use the individual calendars below."
    : "No events match these filters.";
}

function renderList(events) {
  const today = richmondNow().date;
  const groups = new Map();
  for (const event of events) {
    const key = isDateTBA(event) ? "tba" : event.date < today ? today : event.date;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(event);
  }
  const sections = [...groups.keys()].sort().map((key) =>
    el("section", {}, [
      el("h3", { className: "date-heading", text: key === "tba" ? "Date TBA" : dayLabel(key, today) }),
      ...groups.get(key).map(eventCard),
    ]),
  );
  byId("panel-list").replaceChildren(...(sections.length ? sections : [el("p", { text: emptyMessage() })]));
}

/* ---------- Calendar view ---------- */

function eventsByDay(events) {
  const days = new Map();
  for (const event of events) {
    if (isDateTBA(event)) continue;
    const end = lastDay(event);
    for (let day = event.date, i = 0; day <= end && i < 62; day = addDays(day, 1), i += 1) {
      if (!days.has(day)) days.set(day, []);
      days.get(day).push(event);
    }
  }
  return days;
}

function renderCalendar(events) {
  const today = richmondNow().date;
  const days = eventsByDay(events);
  const first = `${state.month}-01`;
  byId("month-title").textContent = formatDay(first, { month: "long", year: "numeric" });

  const cells = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map((name) =>
    el("div", { className: "weekday", text: name }),
  );
  for (let i = utcDate(first).getUTCDay(); i > 0; i -= 1) cells.push(el("div"));
  for (let day = first; day.startsWith(state.month); day = addDays(day, 1)) {
    const list = days.get(day) || [];
    const chips = list.slice(0, 3).map((event) =>
      el("span", { className: `event-chip scene-${event.scene}` }, [
        el("strong", { text: SCENES[event.scene].short }),
        el("span", { className: "event-title", text: ` ${event.title}` }),
      ]),
    );
    const button = el("button", { className: `day${day === today ? " today" : ""}` }, [
      el("span", { className: "day-number", text: String(Number(day.slice(8))) }),
      ...chips,
      list.length > 3 ? el("span", { className: "meta", text: `+${list.length - 3} more` }) : null,
    ]);
    button.type = "button";
    button.dataset.day = day;
    button.setAttribute("aria-pressed", String(day === state.day));
    button.setAttribute(
      "aria-label",
      `${formatDay(day, { month: "long", day: "numeric" })}, ${list.length} event${list.length === 1 ? "" : "s"}`,
    );
    cells.push(button);
  }
  byId("month-grid").replaceChildren(...cells);

  const selected = state.day ? days.get(state.day) || [] : [];
  byId("day-events").replaceChildren(
    ...(state.day
      ? [
          el("h3", { className: "date-heading", text: dayLabel(state.day, today) }),
          ...(selected.length ? selected.map(eventCard) : [el("p", { text: emptyMessage() })]),
        ]
      : [el("p", { className: "note", text: "Pick a day to see its events." })]),
  );
}

function shiftMonth(delta) {
  const date = utcDate(`${state.month}-01`);
  date.setUTCMonth(date.getUTCMonth() + delta);
  state.month = date.toISOString().slice(0, 7);
  state.day = "";
  renderCalendar(filteredEvents());
}

/* ---------- Map view ---------- */

function addressKey(address) {
  return String(address || "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

function indexVenues(data) {
  const venues = new Map();
  for (const [key, venue] of Object.entries(data || {})) {
    if (!venue || !Number.isFinite(venue.lat) || !Number.isFinite(venue.lng)) continue;
    venues.set(key, venue);
    venues.set(addressKey(venue.address || key), venue);
  }
  return venues;
}

function venueFor(event) {
  return state.venues.get(event.venueKey) || state.venues.get(addressKey(event.address));
}

function popupEvent(event) {
  const today = richmondNow().date;
  const when = isDateTBA(event) ? "Date TBA" : `${dayLabel(event.date, today)}, ${timeRange(event)}`;
  const title = event.status === "cancelled" ? `[CANCELLED] ${event.title}` : event.title;
  return el("div", { className: "popup-event" }, [
    scenePill(event.scene),
    el("p", {}, [externalLink(event.url, title)]),
    el("p", { text: when }),
    el("p", { text: event.location || event.address || "" }),
  ]);
}

function renderMap(events) {
  if (!window.L) {
    byId("map-note").textContent = "The map library could not be loaded. The list view has every event.";
    return;
  }
  if (!state.map) {
    state.map = L.map("map").setView(RICHMOND, 12);
    L.tileLayer(TILE_URL, {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(state.map);
    state.markers = L.layerGroup().addTo(state.map);
  }
  state.map.invalidateSize();
  state.markers.clearLayers();

  const groups = new Map();
  let unmapped = 0;
  for (const event of events) {
    const venue = venueFor(event);
    if (!venue) {
      unmapped += 1;
      continue;
    }
    const key = `${venue.lat},${venue.lng}`;
    if (!groups.has(key)) groups.set(key, { venue, events: [] });
    groups.get(key).events.push(event);
  }
  for (const { venue, events: list } of groups.values()) {
    const shared = list.some((event) => event.scene !== list[0].scene);
    L.circleMarker([venue.lat, venue.lng], {
      radius: 10,
      color: "#ffffff",
      weight: 2,
      fillColor: shared ? SHARED_MARKER : SCENES[list[0].scene].marker,
      fillOpacity: 0.95,
    })
      .bindPopup(el("div", {}, list.map(popupEvent)), { maxHeight: 260 })
      .addTo(state.markers);
  }
  byId("map-note").textContent = unmapped
    ? `${unmapped} matching event${unmapped === 1 ? " has" : "s have"} no map location; see the list view.`
    : "";
}

/* ---------- Health view ---------- */

function relativeAge(timestamp) {
  const then = Date.parse(timestamp);
  if (Number.isNaN(then)) return { text: "never", stale: true };
  const minutes = Math.max(0, Math.floor((Date.now() - then) / 60000));
  const stale = minutes > STALE_DAYS * 24 * 60;
  if (minutes < 60) return { text: `${minutes} min ago`, stale };
  if (minutes < 48 * 60) return { text: `${Math.floor(minutes / 60)} h ago`, stale };
  return { text: `${Math.floor(minutes / 1440)} days ago`, stale };
}

function statusText(status) {
  const value = String(status || "unknown");
  let tone = "warn";
  if (["ok", "success", "fresh", "empty"].includes(value)) tone = "ok";
  if (["failed", "error"].includes(value)) tone = "bad";
  return el("span", { className: `status-${tone}`, text: value });
}

function entries(value, idKey) {
  if (Array.isArray(value)) return value.filter(Boolean);
  return Object.entries(value || {}).map(([id, item]) => ({ [idKey]: id, ...item }));
}

function sourceTable(sources) {
  const head = el("tr", {}, ["Source", "Status", "Events", "Last success"].map((text) => el("th", { text })));
  const rows = sources.map((source) => {
    const age = relativeAge(source.lastSuccessAt);
    return el("tr", {}, [
      el("td", { text: source.source || source.id || "?" }),
      el("td", {}, [statusText(source.status), source.error ? el("div", { text: String(source.error) }) : null]),
      el("td", { text: String(source.eventCount ?? source.count ?? "–") }),
      el("td", { className: age.stale ? "status-warn" : "", text: age.text }),
    ]);
  });
  return el("details", {}, [
    el("summary", { text: `${sources.length} source${sources.length === 1 ? "" : "s"}` }),
    el("div", { className: "table-wrap" }, [el("table", {}, [head, ...rows])]),
  ]);
}

function healthCard(scene, data) {
  const info = SCENES[scene];
  const children = [el("h3", {}, [scenePill(scene)])];
  if (data) {
    const age = relativeAge(data.lastSuccessAt || data.lastUpdated);
    const count = data.eventCount ?? data.count;
    const sources = entries(data.sources, "id");
    children.push(
      el("p", {}, ["Status: ", statusText(data.status)]),
      el("p", { text: `Last success: ${age.text}` }),
      age.stale
        ? el("p", { className: "status-warn", text: `Stale: no successful refresh in over ${STALE_DAYS} days.` })
        : null,
      count === undefined ? null : el("p", { text: `Events: ${count}` }),
      sources.length ? sourceTable(sources) : null,
    );
  } else {
    children.push(el("p", { className: "status-warn", text: "No health data for this scene." }));
  }
  children.push(el("p", {}, [externalLink(info.url, `${info.label} calendar`)]));
  return el("article", { className: `card scene-${scene}` }, children);
}

// Accepts per-scene summaries, or the core's flat source list tagged with `scene`.
function sceneHealth(id) {
  const summary = entries(state.health?.scenes, "scene").find((item) => (item.scene || item.id) === id);
  const sources = entries(state.health?.sources, "id").filter((source) => source.scene === id);
  if (summary) return { sources, ...summary };
  if (!sources.length) return null;
  const failed = sources.filter((source) => source.status === "failed").length;
  let status = "ok";
  if (failed) status = failed === sources.length ? "failed" : "degraded";
  else if (sources.some((source) => source.status === "cached-fallback")) status = "cached-fallback";
  return {
    status,
    sources,
    eventCount: sources.reduce((sum, source) => sum + (source.eventCount || 0), 0),
    lastSuccessAt: sources.map((source) => source.lastSuccessAt || "").sort().pop(),
  };
}

function renderHealth() {
  byId("panel-health").replaceChildren(
    el("h2", { text: "Source health" }),
    el("div", { className: "health-grid" }, SCENE_IDS.map((id) => healthCard(id, sceneHealth(id)))),
  );
}

/* ---------- Subscribe panel ---------- */

function showFeed() {
  const url = new URL(`data/${byId("feed").value}`, location.href).href;
  byId("webcal").href = url.replace(/^https?:/, "webcal:");
  byId("feed-url").value = url;
  byId("feed-status").textContent = "";
}

function setupFeeds(feeds) {
  const usable = (Array.isArray(feeds) ? feeds : []).filter((feed) => feed && FEED_FILE.test(feed.file));
  if (!usable.length) {
    byId("feed-status").textContent = "The calendar feed list is unavailable right now.";
    return;
  }
  const select = byId("feed");
  select.replaceChildren(
    ...usable.map((feed) => {
      const count = Number.isInteger(feed.count) ? ` (${feed.count})` : "";
      const option = el("option", { text: `${feed.name || feed.slug || "Combined"}${count}` });
      option.value = feed.file;
      return option;
    }),
  );
  select.disabled = false;
  byId("copy-url").disabled = false;
  byId("webcal").hidden = false;
  byId("feed-url").hidden = false;
  select.addEventListener("change", showFeed);
  showFeed();
}

async function copyFeedUrl() {
  const field = byId("feed-url");
  try {
    await navigator.clipboard.writeText(field.value);
    byId("feed-status").textContent = "Copied.";
  } catch {
    field.select();
    byId("feed-status").textContent = "Press Ctrl+C or ⌘C to copy the selected URL.";
  }
}

/* ---------- Rendering, tabs, theme ---------- */

function render() {
  if (state.tab === "health") {
    renderHealth();
    return;
  }
  const events = filteredEvents();
  byId("count").textContent = `${events.length} event${events.length === 1 ? "" : "s"}`;
  if (state.tab === "list") renderList(events);
  if (state.tab === "calendar") renderCalendar(events);
  if (state.tab === "map") renderMap(events);
}

function selectTab(tab) {
  state.tab = tab.id.replace("tab-", "");
  for (const other of document.querySelectorAll('[role="tab"]')) {
    const active = other === tab;
    other.setAttribute("aria-selected", String(active));
    other.tabIndex = active ? 0 : -1;
    byId(other.getAttribute("aria-controls")).hidden = !active;
  }
  byId("filters").hidden = state.tab === "health";
  render();
}

function setupTabs() {
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const next = tabs[(index + step + tabs.length) % tabs.length];
      next.focus();
      selectTab(next);
    });
  });
}

function filtersChanged() {
  syncUrl();
  render();
}

function setupFilters() {
  state.filters = parseFilters(location.search);
  const chips = SCENE_IDS.map((id) => {
    const chip = el("button", { className: `chip scene-${id}`, text: SCENES[id].label });
    chip.type = "button";
    chip.addEventListener("click", () => {
      const { scenes } = state.filters;
      if (!scenes.delete(id)) scenes.add(id);
      // Turning the last scene off resets to all of them.
      if (!scenes.size) SCENE_IDS.forEach((scene) => scenes.add(scene));
      chips.forEach((other, i) => other.setAttribute("aria-pressed", String(scenes.has(SCENE_IDS[i]))));
      filtersChanged();
    });
    chip.setAttribute("aria-pressed", String(state.filters.scenes.has(id)));
    return chip;
  });
  byId("scene-chips").replaceChildren(...chips);
  for (const key of ["when", "cost", "q"]) {
    const input = byId(key);
    input.value = state.filters[key];
    input.addEventListener("input", () => {
      state.filters[key] = input.value;
      filtersChanged();
    });
  }
  byId("filters").addEventListener("submit", (event) => event.preventDefault());
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  byId("theme-toggle").textContent = theme === "dark" ? "Light mode" : "Dark mode";
}

function setupTheme() {
  let saved = null;
  try {
    saved = localStorage.getItem("theme");
  } catch {
    // Storage can be blocked; the system preference still applies.
  }
  const system = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  applyTheme(saved === "dark" || saved === "light" ? saved : system);
  byId("theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(next);
    try {
      localStorage.setItem("theme", next);
    } catch {
      // Storage can be blocked; the choice then lasts for this visit only.
    }
  });
}

async function fetchJson(path) {
  try {
    const response = await fetch(path, { cache: "no-cache" });
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

async function init() {
  setupTheme();
  setupTabs();
  setupFilters();
  state.month = richmondNow().date.slice(0, 7);
  byId("prev-month").addEventListener("click", () => shiftMonth(-1));
  byId("next-month").addEventListener("click", () => shiftMonth(1));
  byId("month-grid").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-day]");
    if (!button) return;
    state.day = button.dataset.day;
    renderCalendar(filteredEvents());
    byId("month-grid").querySelector(`[data-day="${state.day}"]`).focus();
  });
  byId("copy-url").addEventListener("click", copyFeedUrl);
  byId("legend").replaceChildren(
    ...SCENE_IDS.map((id) => el("li", {}, [scenePill(id)])),
    el("li", {}, [el("span", { className: "pill scene-shared", text: "Shared venue" })]),
  );

  const [data, venues, health, feeds] = await Promise.all(
    ["events", "venues", "health", "feeds"].map((name) => fetchJson(`data/${name}.json`)),
  );
  const events = Array.isArray(data) ? data : data?.events;
  state.loadError = !Array.isArray(events);
  state.events = (Array.isArray(events) ? events : [])
    .filter((event) => event && Object.hasOwn(SCENES, event.scene))
    .sort((a, b) =>
      `${a.date || "9999-12-31"} ${a.startTime || ""}`.localeCompare(`${b.date || "9999-12-31"} ${b.startTime || ""}`),
    );
  state.venues = indexVenues(venues);
  state.health = health;
  if (data?.lastUpdated) byId("updated").textContent = `Data updated ${relativeAge(data.lastUpdated).text}`;
  setupFeeds(feeds);
  render();
}

init();
