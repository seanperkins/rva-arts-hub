import {
  MAX_TAG_CHARS, NEIGHBORHOODS, NEIGHBORHOOD_IDS, SCENES, SCENE_IDS,
  addDays, buildCanonicalQuery, canonicalVenueParam,
  describeFilterSummary, effectiveCost, eventKey, extractTags, filterEvents, googleCalendarUrl,
  isActiveAt, isSafeHttpUrl, matchesCost, matchesTags, matchesVenue, parseQueryState,
  resolveEffectiveWindow, richmondNow,
} from "./filter-engine.mjs";

const TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const CANONICAL_ORIGIN = "https://rva-arts-hub.netlify.app";
const STALE_DAYS = 7;
const RICHMOND = [37.5407, -77.436];
const PRICE_PRESETS = [10, 20, 35];
const neighborhoodLabels = new Map(NEIGHBORHOODS.map(({ id, label }) => [id, label]));

const state = {
  events: [],
  venues: new Map(),
  health: null,
  loaded: false,
  loadError: false,
  filters: defaultFilters(),
  customPrice: false,
  tab: "list",
  month: "",
  day: "",
  event: "",
  modalPushed: false,
  map: null,
  markers: null,
};

const byId = (id) => document.getElementById(id);
const dialog = byId("event-modal");
let suppressCloseHistory = false;

function safeHref(url) {
  return isSafeHttpUrl(url) ? url : null;
}

function el(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = options.text;
  node.append(...children.filter(Boolean));
  return node;
}

function action(text, handler, className = "button") {
  const button = el("button", { className, text });
  button.type = "button";
  button.addEventListener("click", handler);
  return button;
}

function externalLink(url, text) {
  const href = safeHref(url);
  if (!href) return null;
  const link = el("a", { text });
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function scenePill(scene) {
  return el("span", { className: `pill scene-${scene}`, text: SCENES[scene].label });
}

function utcDate(iso) {
  return new Date(`${iso}T00:00:00Z`);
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
  return Boolean(event.dateTBA) || !event.date;
}

function defaultFilters() {
  const { scenes, neighborhoods, maxCost, cost, venue, tags, q, when } = parseQueryState("");
  return { scenes, neighborhoods, maxCost, cost, venue, tags, q, when };
}

function readUrl() {
  const { scenes, neighborhoods, maxCost, cost, venue, tags, q, when, view, month, day, event } = parseQueryState(location.search);
  state.filters = { scenes, neighborhoods, maxCost, cost, venue, tags, q, when };
  state.tab = view;
  state.month = month || day.slice(0, 7) || richmondNow().date.slice(0, 7);
  state.day = day.startsWith(state.month) ? day : "";
  state.event = event;
  state.modalPushed = Boolean(history.state?.eventModal);
  state.customPrice = maxCost !== null && !PRICE_PRESETS.includes(maxCost);
  updateFilterInputs();
}

function viewUrl() {
  const { query } = buildCanonicalQuery({
    ...state.filters, view: state.tab, month: state.month, day: state.day, event: state.event,
  });
  return location.pathname + (query ? `?${query}` : "") + location.hash;
}

function syncUrl() {
  const nextUrl = viewUrl();
  if (nextUrl !== location.pathname + location.search + location.hash) {
    history.replaceState(history.state, "", nextUrl);
  }
}

function eventTitle(event) {
  return event.status === "cancelled" ? `[CANCELLED] ${event.title}` : event.title;
}

function eventMeta(event, timing) {
  const price = effectiveCost(event);
  const neighborhood = neighborhoodLabels.get(event.neighborhood);
  return el("div", { className: "card-meta" }, [
    scenePill(event.scene),
    neighborhood ? el("span", { className: "tag", text: neighborhood }) : null,
    el("span", { className: "mono", text: timing }),
    event.status === "tentative" || event.tentative ? el("span", { className: "tag", text: "Tentative" }) : null,
    event.status === "projected" ? el("span", { className: "tag", text: "Expected (recurring)" }) : null,
    event.cost || price !== null
      ? el("span", { className: "price", text: event.cost || (price === 0 ? "Free" : `$${price}`) }) : null,
  ]);
}

function eventDescription(event, showDescription) {
  const place = [event.location, event.address].filter(Boolean).join(" · ");
  return [
    place ? el("p", { className: "venue", text: place }) : null,
    showDescription && event.description ? el("p", { className: "desc", text: event.description }) : null,
  ];
}

function eventTiming(event) {
  if (isDateTBA(event) || !Number.isFinite(utcDate(event.date).getTime())) return "Date TBA";
  return `${dayLabel(event.date, richmondNow().date)} · ${timeRange(event)}`;
}

function eventCard(event, inPopup = false) {
  const tags = extractTags(event);
  return el("article", { className: `card scene-${event.scene}` }, [
    eventMeta(event, inPopup ? eventTiming(event) : isDateTBA(event) ? "Date TBA" : timeRange(event)),
    el("h3", { text: eventTitle(event) }),
    ...eventDescription(event, !inPopup),
    el("div", { className: "card-footer" }, [
      tags.length ? el("div", { className: "tags" }, tags.map((text) => el("span", { className: "tag", text }))) : null,
      el("div", { className: "card-links" }, [
        eventKey(event) ? action("Share / Details", () => openEvent(event), "link-button") : null,
        externalLink(event.url, "Event details"),
      ]),
    ]),
  ]);
}

function emptyMessage() {
  if (!state.loaded) return "Loading events…";
  return state.loadError ? "Event data could not be loaded. Try again later." : "No events match these filters.";
}

function dateRail(date) {
  if (date === "tba") return el("h2", { className: "day-rail", text: "Date TBA" });
  const title = el("h2", { className: "day-rail" }, [
    el("span", { className: "dow", text: formatDay(date, { weekday: "short" }) }),
    el("span", { className: "dom", text: date.slice(-2) }),
    el("span", { className: "mon", text: formatDay(date, { month: "short" }) }),
  ]);
  title.setAttribute("aria-label", formatDay(date, { weekday: "long", month: "long", day: "numeric" }));
  return title;
}

function renderList(events, today) {
  const groups = new Map();
  for (const event of events) {
    const key = isDateTBA(event) ? "tba" : event.date < today ? today : event.date;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(event);
  }
  const sections = [...groups.keys()].sort().map((key) =>
    el("section", { className: "day-group" }, [
      dateRail(key),
      el("div", { className: "day-cards" }, groups.get(key).map((event) => eventCard(event))),
    ]),
  );
  byId("panel-list").replaceChildren(...(sections.length ? sections : [el("p", { text: emptyMessage() })]));
}

function eventsByDay(events, first, last) {
  const days = new Map();
  for (const event of events) {
    const window = resolveEffectiveWindow(event);
    if (!window) continue;
    const start = window.startLocal.date > first ? window.startLocal.date : first;
    const end = window.endLocal.date < last ? window.endLocal.date : last;
    for (let day = start; day <= end; day = addDays(day, 1)) {
      if (!days.has(day)) days.set(day, []);
      days.get(day).push(event);
      if (day === end) break;
    }
  }
  return days;
}

function renderCalendar(events, today) {
  const first = `${state.month}-01`;
  const lastDate = utcDate(first);
  lastDate.setUTCMonth(lastDate.getUTCMonth() + 1, 0);
  const last = lastDate.toISOString().slice(0, 10);
  const days = eventsByDay(events, first, last);
  byId("prev-month").disabled = state.month === "0001-01";
  byId("next-month").disabled = state.month === "9999-12";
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
          ...(selected.length ? selected.map((event) => eventCard(event)) : [el("p", { text: emptyMessage() })]),
        ]
      : [el("p", { className: "note", text: "Pick a day to see its events." })]),
  );
}

function indexVenues(data) {
  const venues = new Map();
  for (const [key, venue] of Object.entries(data || {})) {
    if (!venue || !Number.isFinite(venue.lat) || !Number.isFinite(venue.lng)) continue;
    venues.set(key, venue);
  }
  return venues;
}

function venueFor(event) {
  return state.venues.get(event.venueKey);
}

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
  if (value === "empty") return el("span", { className: "tag status-empty", text: "No upcoming events" });
  let tone = "warn";
  if (value === "ok") tone = "ok";
  if (value === "failed") tone = "bad";
  return el("span", { className: `status-${tone}`, text: value });
}

function sourceTable(sources) {
  const head = el("tr", {}, ["Source", "Status", "Events", "Last success"].map((text) => el("th", { text })));
  const rows = sources.map((source) => {
    const age = relativeAge(source.lastSuccessAt);
    return el("tr", {}, [
      el("td", { text: source.source }),
      el("td", {}, [statusText(source.status), source.error ? el("div", { text: String(source.error) }) : null]),
      el("td", { text: String(source.eventCount) }),
      el("td", { className: age.stale ? "status-warn" : "", text: age.text }),
    ]);
  });
  return el("details", {}, [
    el("summary", { text: `${sources.length} source${sources.length === 1 ? "" : "s"}` }),
    el("div", { className: "table-wrap" }, [el("table", {}, [head, ...rows])]),
  ]);
}

function healthCard(scene, data) {
  const children = [el("h3", {}, [scenePill(scene)])];
  if (data) {
    const age = relativeAge(data.lastSuccessAt);
    const sources = data.sources || [];
    children.push(
      el("p", {}, ["Status: ", statusText(data.status)]),
      el("p", { text: `Last success: ${age.text}` }),
      age.stale
        ? el("p", { className: "status-warn", text: `Stale: no successful refresh in over ${STALE_DAYS} days.` })
        : null,
      data.eventCount === undefined ? null : el("p", { text: `Events: ${data.eventCount}` }),
      sources.length ? sourceTable(sources) : null,
    );
  } else {
    children.push(el("p", { className: "status-warn", text: "No health data for this scene." }));
  }
  return el("article", { className: `card scene-${scene}` }, children);
}

function renderHealth() {
  byId("panel-health").replaceChildren(
    el("h2", { text: "Source health" }),
    el("div", { className: "health-grid" }, SCENE_IDS.map((id) => healthCard(id, state.health?.scenes?.[id]))),
  );
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  byId("theme-toggle").textContent = theme === "dark" ? "Light mode" : "Dark mode";
  if (state.tab === "map") render();
}

function setupTheme() {
  let saved = null;
  try {
    saved = localStorage.getItem("theme");
  } catch {
    // Storage can be blocked; use the default theme.
  }
  applyTheme(saved === "dark" ? "dark" : "light");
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


function option(value, text) {
  const node = el("option", { text });
  node.value = value;
  return node;
}

function updateChoices(select, entries, selected, placeholder, selectedLabel = selected) {
  const choices = [...entries].sort((a, b) => a[1].localeCompare(b[1]));
  select.replaceChildren(option("", placeholder), ...choices.map(([value, label]) => option(value, label)));
  if (selected && !entries.has(selected)) select.append(option(selected, selectedLabel));
  select.value = selected;
}

function updateFilterInputs() {
  const { cost, maxCost, neighborhoods, when, q } = state.filters;
  byId("price").value = state.customPrice ? "custom" : maxCost !== null ? String(maxCost) : cost;
  byId("custom-price").hidden = !state.customPrice;
  byId("max-cost").value = maxCost ?? "";
  byId("when").value = when;
  byId("q").value = q;
  byId("neighborhood").value = neighborhoods.join(",");
}

function renderFilters(nowMs) {
  const { scenes, neighborhoods, maxCost, cost, venue, tags, q, when } = state.filters;
  const allScenes = scenes.size === SCENE_IDS.length;
  const counts = new Map(SCENE_IDS.map((id) => [id, 0]));
  const allMatches = filterEvents(state.events, { ...state.filters, scenes: SCENE_IDS }, { nowMs });
  for (const event of allMatches) {
    counts.set(event.scene, counts.get(event.scene) + 1);
  }
  for (const chip of byId("scene-chips").children) {
    const id = chip.dataset.scene;
    chip.setAttribute("aria-pressed", String(id ? !allScenes && scenes.has(id) : allScenes));
    chip.firstElementChild.textContent = id ? counts.get(id) : allMatches.length;
  }

  const venues = new Map();
  const neighborhoodCounts = new Map();
  const styles = new Map();
  for (const event of state.events) {
    if (!scenes.has(event.scene)) continue;
    if (neighborhoodLabels.has(event.neighborhood)) {
      neighborhoodCounts.set(event.neighborhood, (neighborhoodCounts.get(event.neighborhood) || 0) + 1);
    }
    const key = canonicalVenueParam(event);
    if (key) {
      if (!venues.has(key)) venues.set(key, { label: event.location || key, count: 0 });
      venues.get(key).count += 1;
    }
    for (const tag of extractTags(event)) {
      if (!tag.includes(",") && tag.length <= MAX_TAG_CHARS) styles.set(tag, tag);
    }
  }
  const venueLabels = new Map([...venues].map(([key, { label, count }]) => [key, `${label} (${count})`]));
  updateChoices(byId("venue"), venueLabels, venue, "All venues");
  const neighborhoodChoices = new Map([...neighborhoodCounts].map(([id, count]) => [id, `${neighborhoodLabels.get(id)} (${count})`]));
  const selectedLabel = neighborhoods.length === 1
    ? `${neighborhoodLabels.get(neighborhoods[0])} (0)`
    : neighborhoods.map((id) => neighborhoodLabels.get(id)).join(" + ");
  updateChoices(byId("neighborhood"), neighborhoodChoices, neighborhoods.join(","), "All neighborhoods", selectedLabel);
  updateChoices(byId("tag"), styles, tags.join(","), "Any style", tags.join(", "));
  byId("reset-filters").hidden = allScenes && !neighborhoods.length && maxCost === null && cost === "all"
    && !venue && !tags.length && !q.trim() && when === "all" && !state.customPrice;
}

function filtersChanged() {
  syncUrl();
  render();
}

function setupFilters() {
  const chips = ["", ...SCENE_IDS].map((id) => {
    const chip = action(id ? SCENES[id].label : "All", () => {
      const { scenes } = state.filters;
      if (!id) {
        state.filters.scenes = new Set(SCENE_IDS);
      } else if (scenes.size === SCENE_IDS.length) {
        state.filters.scenes = new Set([id]);
      } else {
        if (!scenes.delete(id)) scenes.add(id);
        if (!scenes.size) state.filters.scenes = new Set(SCENE_IDS);
      }
      filtersChanged();
    }, `chip scene-${id || "shared"}`);
    chip.dataset.scene = id;
    chip.append(el("span", { className: "chip-count" }));
    return chip;
  });
  byId("scene-chips").replaceChildren(...chips);
  for (const key of ["when", "venue", "q"]) {
    const input = byId(key);
    input.addEventListener(key === "q" ? "input" : "change", () => {
      state.filters[key] = input.value;
      filtersChanged();
    });
  }
  byId("neighborhood").addEventListener("change", (event) => {
    const selected = event.target.value.split(",");
    state.filters.neighborhoods = NEIGHBORHOOD_IDS.filter((id) => selected.includes(id));
    filtersChanged();
  });
  byId("tag").addEventListener("change", (event) => {
    state.filters.tags = event.target.value ? event.target.value.split(",") : [];
    filtersChanged();
  });
  byId("price").addEventListener("change", (event) => {
    const price = event.target.value;
    state.customPrice = price === "custom";
    const preset = PRICE_PRESETS.includes(Number(price));
    state.filters.cost = preset || state.customPrice ? "all" : price;
    if (!state.customPrice) state.filters.maxCost = preset ? Number(price) : null;
    updateFilterInputs();
    if (state.customPrice) byId("max-cost").focus();
    filtersChanged();
  });
  byId("max-cost").addEventListener("input", (event) => {
    const input = event.target;
    if (!input.validity.valid) {
      input.reportValidity();
      return;
    }
    state.filters.maxCost = input.value === "" ? null : input.valueAsNumber;
    filtersChanged();
  });
  byId("reset-filters").addEventListener("click", () => {
    state.filters = defaultFilters();
    state.customPrice = false;
    updateFilterInputs();
    filtersChanged();
    byId("price").focus();
  });
  byId("filters").addEventListener("submit", (event) => event.preventDefault());
}

function calendarOrigin() {
  return ["http:", "https:"].includes(location.protocol) && !location.hostname.endsWith(".github.io")
    ? location.origin : CANONICAL_ORIGIN;
}

function subscribeHref(calendarUrl) {
  return calendarUrl.replace(/^https?:\/\//, "webcal://");
}

function renderTicket(events, nowMs) {
  const { scenes, neighborhoods, maxCost, cost, venue, tags, q, when } = state.filters;
  const filterOnlyState = { scenes, neighborhoods, maxCost, cost, venue, tags, q };
  const { query, exceedsLimit } = buildCanonicalQuery(filterOnlyState, { forIcs: true });
  const url = `${calendarOrigin()}/calendar.ics${query ? `?${query}` : ""}`;
  const feed = filterEvents(state.events, filterOnlyState, { nowMs, forIcs: true });
  const enabled = state.loaded && !exceedsLimit;
  byId("count").textContent = state.loaded ? `${events.length} ${events.length === 1 ? "event" : "events"} shown` : "Loading events…";
  byId("feed-count").textContent = state.loaded
    ? `${feed.length} upcoming calendar ${feed.length === 1 ? "event" : "events"}` : "";
  const feedUrl = byId("feed-url");
  feedUrl.textContent = enabled ? url : "";
  feedUrl.hidden = !enabled;
  feedUrl.title = describeFilterSummary(filterOnlyState, state.events);
  const subscribe = byId("webcal");
  if (enabled) subscribe.href = subscribeHref(url);
  else subscribe.removeAttribute("href");
  subscribe.setAttribute("aria-disabled", String(!enabled));
  byId("copy-url").disabled = !enabled;
  byId("window-note").hidden = when === "all";
  byId("feed-limit").hidden = !exceedsLimit;
  byId("rss").href = scenes.size === 1 ? `data/feed-${[...scenes][0]}.xml` : "data/feed.xml";
  byId("copy-status").textContent = "";
  byId("copy-value").hidden = true;
}

async function copyLink(url, prefix = "") {
  const status = byId(`${prefix}copy-status`);
  const field = byId(`${prefix}copy-value`);
  try {
    await navigator.clipboard.writeText(url);
    field.hidden = true;
    status.textContent = "Link copied.";
  } catch {
    field.value = url;
    field.hidden = false;
    field.select();
    status.textContent = "Press Ctrl+C or ⌘C to copy the selected URL.";
  }
}

function renderMap(events, target) {
  const leaflet = window.L;
  if (!leaflet) {
    byId("map-note").textContent = "The map library could not be loaded. The list view has every event.";
    return;
  }
  if (!state.map) {
    state.map = leaflet.map("map", { attributionControl: false }).setView(RICHMOND, 12);
    leaflet.tileLayer(TILE_URL, { maxZoom: 19 }).addTo(state.map);
    state.markers = leaflet.layerGroup().addTo(state.map);
    const credit = byId("map-credit");
    credit.append("© ", externalLink("https://www.openstreetmap.org/copyright", "OpenStreetMap contributors"));
    credit.hidden = false;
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

  const theme = getComputedStyle(document.documentElement);
  let targetMarker;
  for (const { venue, events: list } of groups.values()) {
    const scene = list.some((event) => event.scene !== list[0].scene) ? "shared" : list[0].scene;
    const marker = leaflet.circleMarker([venue.lat, venue.lng], {
      radius: 10,
      color: "#ffffff",
      weight: 2,
      fillColor: theme.getPropertyValue(`--stamp-${scene}`).trim(),
      fillOpacity: 0.95,
    }).bindPopup(el("div", { className: "popup-events" }, list.map((event) => eventCard(event, true))), {
      maxHeight: 260,
      maxWidth: 300,
    }).addTo(state.markers);
    if (target && list.includes(target)) targetMarker = marker;
  }
  if (targetMarker) {
    state.map.panTo(targetMarker.getLatLng(), { animate: false });
    targetMarker.openPopup();
  }
  byId("map-note").textContent = unmapped
    ? `${unmapped} matching event${unmapped === 1 ? " has" : "s have"} no map location; see the list view.`
    : "";
}

function closeEventForNavigation() {
  if (dialog.open) {
    suppressCloseHistory = true;
    dialog.close();
  }
}

function showOnMap(event) {
  closeEventForNavigation();
  const nowMs = Date.now();
  const filters = state.filters;
  filters.scenes.add(event.scene);
  if (!matchesCost(event, filters)) {
    filters.maxCost = null;
    filters.cost = "all";
    state.customPrice = false;
  }
  if (!matchesVenue(event, filters.venue, state.events)) filters.venue = "";
  if (filters.neighborhoods.length && !filters.neighborhoods.includes(event.neighborhood)) filters.neighborhoods = [];
  if (!matchesTags(event, filters.tags)) filters.tags = [];
  if (!filterEvents([event], { q: filters.q }, { nowMs }).length) filters.q = "";
  if (!filterEvents([event], { when: filters.when }, { nowMs }).length) filters.when = "all";
  state.tab = "map";
  state.event = "";
  state.modalPushed = false;
  history.replaceState(null, "", viewUrl());
  updateFilterInputs();
  render(event);
  byId("tab-map").focus();
}

function downloadLink(uid) {
  const link = el("a", { className: "button", text: "Download .ics" });
  link.href = `${calendarOrigin()}/calendar.ics?event=${encodeURIComponent(uid)}&download=1`;
  link.rel = "nofollow";
  return link;
}

function renderEventModal() {
  if (!state.event) {
    closeEventForNavigation();
    return;
  }
  if (!state.loaded) return;

  const event = state.events.find(({ uid, id }) => uid === state.event || id === state.event);
  byId("event-copy-value").hidden = true;
  byId("event-copy-status").textContent = "";
  byId("event-title").textContent = event ? eventTitle(event) : "Event unavailable";
  const body = byId("event-body");
  if (!event) {
    body.replaceChildren(el("p", { text: state.loadError
      ? "Event data could not be loaded. Try again later."
      : "This event could not be found. Close this window to browse upcoming events." }));
  } else {
    const eventUrl = `${calendarOrigin()}/?event=${encodeURIComponent(eventKey(event))}`;
    const google = event.uid ? externalLink(googleCalendarUrl(event), "Add to Google Calendar") : null;
    const details = externalLink(event.url, "Event details");
    google?.classList.add("button");
    details?.classList.add("button", "ghost");
    body.replaceChildren(
      eventMeta(event, eventTiming(event)),
      ...eventDescription(event, true).filter(Boolean),
      el("div", { className: "stub-actions" }, [
        action("Copy event link", () => copyLink(eventUrl, "event-"), "button primary"),
        event.uid ? downloadLink(event.uid) : null,
        google,
        venueFor(event) && isActiveAt(event, Date.now()) ? action("Show on Map", () => showOnMap(event)) : null,
        details,
      ]),
    );
  }
  if (!dialog.open) dialog.showModal();
}

function openEvent(event) {
  state.event = eventKey(event);
  history.pushState({ eventModal: true }, "", viewUrl());
  state.modalPushed = true;
  renderEventModal();
}

function closeOnBackdrop(modal) {
  modal.addEventListener("click", (event) => {
    if (event.target !== modal) return;
    const box = modal.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right
      || event.clientY < box.top || event.clientY > box.bottom) modal.close();
  });
}

function setupDialog() {
  byId("close-event").addEventListener("click", () => dialog.close());
  closeOnBackdrop(dialog);
  dialog.addEventListener("close", () => {
    if (suppressCloseHistory) {
      suppressCloseHistory = false;
      return;
    }
    if (state.modalPushed) {
      history.back();
    } else {
      state.event = "";
      syncUrl();
    }
  });
}

function setupSubmission() {
  const modal = byId("submit-modal");
  const form = byId("submit-form");
  const status = byId("submit-status");
  const submit = form.querySelector('button[type="submit"]');
  let inFlight = false;
  form.noValidate = true;

  for (const id of ["open-submit", "footer-submit"]) {
    byId(id).addEventListener("click", () => modal.showModal());
  }
  byId("close-submit").addEventListener("click", () => modal.close());
  closeOnBackdrop(modal);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (inFlight) return;

    const title = form.elements.namedItem("title").value.trim();
    const url = form.elements.namedItem("url").value.trim();
    if (!title || (url && !isSafeHttpUrl(url))) {
      status.textContent = title ? "Enter an event URL starting with http:// or https://." : "Enter a title.";
      return;
    }
    status.textContent = "";
    if (!form.reportValidity()) return;
    if (location.protocol === "file:" || location.hostname.endsWith(".github.io")) {
      status.textContent = `Submit shows and venues at ${CANONICAL_ORIGIN}/`;
      return;
    }

    const params = new URLSearchParams(new FormData(form));
    params.set("form-name", "event-submission");
    inFlight = true;
    submit.disabled = true;
    status.textContent = "Sending…";
    try {
      const response = await fetch("/", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: params.toString(),
      });
      if (!response.ok) throw new Error(`Submission failed (${response.status})`);
      form.reset();
      status.textContent = "Thanks! Your submission was sent for review.";
    } catch {
      status.textContent = "Your submission could not be sent. Please try again.";
    } finally {
      inFlight = false;
      submit.disabled = false;
    }
  });
}

const tabs = [...document.querySelectorAll('[role="tab"]')];

function render(target) {
  for (const tab of tabs) {
    const active = tab.id === `tab-${state.tab}`;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    byId(tab.getAttribute("aria-controls")).hidden = !active;
  }
  byId("control-deck").hidden = state.tab === "health";
  if (state.tab === "health") {
    renderHealth();
    return;
  }
  const nowMs = Date.now();
  const events = filterEvents(state.events, state.filters, { nowMs });
  const today = richmondNow(nowMs).date;
  renderFilters(nowMs);
  renderTicket(events, nowMs);
  if (state.tab === "list") renderList(events, today);
  if (state.tab === "calendar") renderCalendar(events, today);
  if (state.tab === "map") renderMap(events, target);
}

function selectTab(tab) {
  state.tab = tab.id.replace("tab-", "");
  syncUrl();
  render();
}

function setupTabs() {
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

function shiftMonth(delta) {
  const date = utcDate(`${state.month}-01`);
  date.setUTCMonth(date.getUTCMonth() + delta);
  state.month = date.toISOString().slice(0, 7);
  state.day = "";
  filtersChanged();
  if (byId(delta < 0 ? "prev-month" : "next-month").disabled) {
    byId(delta < 0 ? "next-month" : "prev-month").focus();
  }
}

async function init() {
  setupTheme();
  setupFilters();
  setupTabs();
  setupDialog();
  setupSubmission();
  readUrl();
  render();
  window.addEventListener("popstate", () => {
    readUrl();
    render();
    renderEventModal();
  });
  byId("prev-month").addEventListener("click", () => shiftMonth(-1));
  byId("next-month").addEventListener("click", () => shiftMonth(1));
  byId("month-grid").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-day]");
    if (!button) return;
    state.day = button.dataset.day;
    filtersChanged();
    byId("month-grid").querySelector(`[data-day="${state.day}"]`).focus();
  });
  byId("copy-url").addEventListener("click", () => copyLink(byId("feed-url").textContent));
  byId("copy-view").addEventListener("click", () => copyLink(new URL(viewUrl(), location.href).href));
  byId("legend").replaceChildren(
    ...SCENE_IDS.map((id) => el("li", {}, [scenePill(id)])),
    el("li", {}, [el("span", { className: "pill scene-shared", text: "Shared venue" })]),
  );
  const [data, venues, health] = await Promise.all(
    ["events", "venues", "health"].map((name) => fetchJson(`data/${name}.json`)),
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
  state.loaded = true;
  if (data?.lastUpdated) byId("updated").textContent = `Updated ${relativeAge(data.lastUpdated).text}`;
  render();
  renderEventModal();
}

init();
