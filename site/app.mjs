import {
  MAX_TAG_CHARS, NEIGHBORHOODS, NEIGHBORHOOD_IDS, SCENES, SCENE_IDS,
  addDays, buildCanonicalQuery, canonicalVenueParam, dateWindow,
  describeFilterSummary, effectiveCost, eventKey, extractTags, filterEvents, googleCalendarUrl,
  isActiveAt, isEventSaved, isIcsEligible, isSafeHttpUrl, matchesCost, matchesTags, matchesVenue,
  mergeArchiveEvents, monthBounds, parseQueryState, resolveEffectiveWindow, resolveIcsWindow,
  richmondNow, toggleSavedKey, windowLastLocalDate,
} from "./filter-engine.mjs";
import { isValidIcsTimestamp, renderCalendarIcs, safeDownloadSlug } from "./ics-render.mjs";

const TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const CANONICAL_ORIGIN = "https://rva-arts-hub.netlify.app";
const SAVED_STORAGE_KEY = "rva-arts-hub:saved-v1";
const MAX_SAVED_ITEMS = 500;
const MAX_SAVED_KEY_CHARS = 200;
const STALE_DAYS = 7;
const RICHMOND = [37.5407, -77.436];
const PRICE_PRESETS = [10, 20, 35];
const neighborhoodLabels = new Map(NEIGHBORHOODS.map(({ id, label }) => [id, label]));

const state = {
  events: [],
  archive: [],
  venues: new Map(),
  health: null,
  lastUpdated: "",
  loaded: false,
  loadError: false,
  archiveLoaded: false,
  archiveLoading: false,
  archiveError: false,
  filters: defaultFilters(),
  customPrice: false,
  tab: "events",
  month: "",
  monthPinned: false,
  day: "",
  calendarOpen: true,
  saved: new Set(),
  savedOnly: false,
  showEndedSaved: false,
  savedNotice: "",
  event: "",
  modalPushed: false,
  map: null,
  markers: null,
};

const byId = (id) => document.getElementById(id);
const dialog = byId("event-modal");
let suppressCloseHistory = false;
let archivePromise = null;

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

function loadSaved() {
  let raw = null;
  try {
    raw = localStorage.getItem(SAVED_STORAGE_KEY);
  } catch {
    return;
  }
  const next = new Set();
  if (raw) {
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        for (const item of parsed) {
          if (typeof item === "string" && item.length > 0 && item.length <= MAX_SAVED_KEY_CHARS) {
            next.add(item);
            if (next.size >= MAX_SAVED_ITEMS) break;
          }
        }
      }
    } catch {
      // Ignore corrupted localStorage values and start clean.
    }
  }
  state.saved = next;
}

function persistSaved() {
  try {
    localStorage.setItem(SAVED_STORAGE_KEY, JSON.stringify([...state.saved].slice(0, MAX_SAVED_ITEMS)));
  } catch {
    // Storage can be blocked; saved state still works for this visit.
  }
}

function toggleEventSaved(event) {
  const result = toggleSavedKey(event, state.saved, { maxSize: MAX_SAVED_ITEMS });
  if (result === null) {
    state.savedNotice = `Saved list is full (${MAX_SAVED_ITEMS} events max). Unsave an event to add another.`;
    render();
    if (dialog.open || state.event) {
      byId("event-copy-status").textContent = state.savedNotice;
    }
    return;
  }
  state.savedNotice = "";
  persistSaved();
  render();
  if (dialog.open || state.event) renderEventModal();
}

function isMobileViewport() {
  return typeof window.matchMedia === "function" && window.matchMedia("(max-width: 680px)").matches;
}

function readUrl({ initCalendar = false } = {}) {
  const { scenes, neighborhoods, maxCost, cost, venue, tags, q, when, view, month, day, event } = parseQueryState(location.search);
  const normalizedWhen = month || day ? "all" : when;
  state.filters = { scenes, neighborhoods, maxCost, cost, venue, tags, q, when: normalizedWhen };
  state.tab = view;
  state.monthPinned = Boolean(month);
  state.month = month || day.slice(0, 7) || richmondNow().date.slice(0, 7);
  state.day = day.startsWith(state.month) ? day : "";
  if (initCalendar) {
    state.calendarOpen = !isMobileViewport() || Boolean(month || state.day);
  } else if (month || state.day) {
    state.calendarOpen = true;
  }
  state.event = event || "";
  state.modalPushed = Boolean(history.state?.eventModal);
  state.customPrice = maxCost !== null && !PRICE_PRESETS.includes(maxCost);
  updateFilterInputs();
}

function viewUrl() {
  const { query } = buildCanonicalQuery({
    ...state.filters,
    view: state.tab,
    month: state.monthPinned ? state.month : "",
    day: state.day,
    event: state.event,
  });
  return location.pathname + (query ? `?${query}` : "") + location.hash;
}

function syncUrl() {
  const nextUrl = viewUrl();
  if (nextUrl !== location.pathname + location.search + location.hash) {
    history.replaceState(history.state, "", nextUrl);
  }
}

function ensureArchiveLoaded({ force = false } = {}) {
  if (state.archiveLoaded || state.archiveLoading || (state.archiveError && !force)) {
    return archivePromise || Promise.resolve();
  }
  state.archiveLoading = true;
  state.archiveError = false;
  if (state.tab === "events") render();
  archivePromise = (async () => {
    try {
      const response = await fetch("data/archive.json", { cache: "no-cache" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      const raw = Array.isArray(data) ? data : data?.events;
      if (!Array.isArray(raw)) throw new TypeError("Invalid archive payload");
      state.archive = raw
        .filter((event) => {
          if (!event || typeof event !== "object" || !Object.hasOwn(SCENES, event.scene)
            || typeof event.title !== "string") return false;
          try {
            return resolveEffectiveWindow(event) !== null;
          } catch {
            return false;
          }
        })
        .sort((a, b) =>
          `${a.date || "9999-12-31"} ${a.startTime || ""}`.localeCompare(`${b.date || "9999-12-31"} ${b.startTime || ""}`),
        );
      state.archiveLoaded = true;
    } catch {
      state.archiveError = true;
    } finally {
      state.archiveLoading = false;
      archivePromise = null;
      if (state.tab === "events") render();
      if (state.event) renderEventModal();
    }
  })();
  return archivePromise;
}

function eventTitle(event) {
  return event.status === "cancelled" ? `[CANCELLED] ${event.title}` : event.title;
}

function eventMeta(event, timing, nowMs = Date.now()) {
  const price = effectiveCost(event);
  const neighborhood = neighborhoodLabels.get(event.neighborhood);
  const past = !isActiveAt(event, nowMs);
  return el("div", { className: "card-meta" }, [
    scenePill(event.scene),
    neighborhood ? el("span", { className: "tag", text: neighborhood }) : null,
    el("span", { className: "mono", text: timing }),
    past ? el("span", { className: "tag tag-past", text: "Past" }) : null,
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

function saveButton(event, className = "link-button save-button") {
  if (!eventKey(event)) return null;
  const saved = isEventSaved(event, state.saved);
  const btn = action(saved ? "★ Saved" : "☆ Save", () => toggleEventSaved(event), className);
  btn.setAttribute("aria-pressed", String(saved));
  btn.setAttribute("aria-label", saved ? `Remove ${event.title} from saved` : `Save ${event.title}`);
  return btn;
}

function eventCard(event, inPopup = false, nowMs = Date.now()) {
  const tags = extractTags(event);
  const titleText = eventTitle(event);
  const titleLink = externalLink(event.url, titleText);
  const heading = titleLink
    ? el("h3", { className: "card-title" }, [titleLink])
    : el("h3", { className: "card-title", text: titleText });
  return el("article", { className: `card scene-${event.scene}` }, [
    eventMeta(event, inPopup ? eventTiming(event) : isDateTBA(event) ? "Date TBA" : timeRange(event), nowMs),
    heading,
    ...eventDescription(event, !inPopup),
    el("div", { className: "card-footer" }, [
      tags.length ? el("div", { className: "tags" }, tags.map((text) => el("span", { className: "tag", text }))) : null,
      el("div", { className: "card-links" }, [
        saveButton(event),
        eventKey(event) ? action("Share / Details", () => openEvent(event), "link-button") : null,
      ]),
    ]),
  ]);
}

function emptyMessage() {
  if (!state.loaded) return "Loading events…";
  if (state.loadError) return "Event data could not be loaded. Try again later.";
  if (state.savedOnly) {
    return state.saved.size === 0
      ? "No saved events yet. Click Save on any event to bookmark it."
      : "No saved events match these filters.";
  }
  return "No events match these filters.";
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

function resolveViewScope(nowMs) {
  const today = richmondNow(nowMs).date;
  const todayMonth = today.slice(0, 7);
  const savedIds = state.savedOnly ? state.saved : null;
  const bounds = monthBounds(state.month);

  if (state.day) {
    const isPast = state.day < today;
    return {
      today,
      todayMonth,
      pool: isPast ? mergeArchiveEvents(state.events, state.archive) : state.events,
      dateRange: [state.day, state.day],
      includeEnded: isPast,
      isArchiveScope: isPast,
      savedIds,
      mode: "day",
    };
  }
  if (state.monthPinned && bounds) {
    const [first, last] = bounds;
    if (state.month < todayMonth) {
      return {
        today,
        todayMonth,
        pool: mergeArchiveEvents(state.events, state.archive),
        dateRange: [first, last],
        includeEnded: true,
        isArchiveScope: true,
        savedIds,
        mode: "month",
      };
    }
    const rangeStart = state.month === todayMonth ? today : first;
    return {
      today,
      todayMonth,
      pool: state.events,
      dateRange: [rangeStart, last],
      includeEnded: false,
      isArchiveScope: false,
      savedIds,
      mode: "month",
    };
  }
  if (state.filters.when !== "all") {
    return {
      today,
      todayMonth,
      pool: state.events,
      dateRange: dateWindow(state.filters.when, today),
      includeEnded: false,
      isArchiveScope: false,
      savedIds,
      mode: "when",
    };
  }
  if (state.savedOnly && state.showEndedSaved) {
    return {
      today,
      todayMonth,
      pool: mergeArchiveEvents(state.events, state.archive),
      dateRange: null,
      includeEnded: true,
      isArchiveScope: false,
      savedIds,
      mode: "saved-all",
    };
  }
  return {
    today,
    todayMonth,
    pool: state.events,
    dateRange: null,
    includeEnded: false,
    isArchiveScope: false,
    savedIds,
    mode: "upcoming",
  };
}

function renderList(events, scope, nowMs) {
  const { today, dateRange, includeEnded, mode } = scope;
  const groups = new Map();
  for (const event of events) {
    let key;
    if (mode === "day") {
      key = state.day;
    } else if (isDateTBA(event)) {
      key = "tba";
    } else if (dateRange) {
      key = event.date < dateRange[0] ? dateRange[0] : event.date;
    } else if (includeEnded) {
      key = isActiveAt(event, nowMs) && event.date < today ? today : event.date;
    } else {
      key = event.date < today ? today : event.date;
    }
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(event);
  }
  const sections = [...groups.keys()].sort().map((key) =>
    el("section", { className: "day-group" }, [
      dateRail(key),
      el("div", { className: "day-cards" }, groups.get(key).map((event) => eventCard(event, false, nowMs))),
    ]),
  );
  byId("events-list").replaceChildren(...(sections.length ? sections : [el("p", { text: emptyMessage() })]));
}

function eventsByDay(events, first, last) {
  const days = new Map();
  for (const event of events) {
    const window = resolveEffectiveWindow(event);
    if (!window) continue;
    const endDate = windowLastLocalDate(window);
    if (!endDate || endDate < first || window.startLocal.date > last) continue;
    const start = window.startLocal.date > first ? window.startLocal.date : first;
    const end = endDate < last ? endDate : last;
    for (let day = start; day <= end; day = addDays(day, 1)) {
      if (!days.has(day)) days.set(day, []);
      days.get(day).push(event);
      if (day === end) break;
    }
  }
  return days;
}

function resetToAllUpcoming() {
  state.month = richmondNow().date.slice(0, 7);
  state.monthPinned = false;
  state.day = "";
  state.showEndedSaved = false;
  state.filters.when = "all";
  updateFilterInputs();
  filtersChanged();
}

function renderScopeAndStatus(scope, nowMs) {
  const scopeBar = byId("calendar-scope");
  if (state.day) {
    const label = `Showing ${dayLabel(state.day, scope.today)}${state.day < scope.today ? " · Archive" : ""}`;
    scopeBar.replaceChildren(
      el("strong", { text: label }),
      el("div", { className: "scope-actions" }, [
        action("Show full month", () => {
          state.monthPinned = true;
          state.day = "";
          if (state.month < scope.todayMonth) ensureArchiveLoaded({ force: true });
          filtersChanged();
        }, "button ghost"),
        action("Show all upcoming", resetToAllUpcoming, "button"),
      ]),
    );
    scopeBar.hidden = false;
  } else if (state.monthPinned) {
    const monthName = formatDay(`${state.month}-01`, { month: "long", year: "numeric" });
    const label = `Showing ${monthName}${state.month < scope.todayMonth ? " · Archive" : ""}`;
    scopeBar.replaceChildren(
      el("strong", { text: label }),
      el("div", { className: "scope-actions" }, [
        action("Show all upcoming", resetToAllUpcoming, "button"),
      ]),
    );
    scopeBar.hidden = false;
  } else {
    scopeBar.replaceChildren();
    scopeBar.hidden = true;
  }

  const statusBar = byId("archive-status");
  const items = [];
  if (state.savedNotice) {
    items.push(el("span", { text: state.savedNotice }));
  }
  const wantsArchive = scope.isArchiveScope || state.month < scope.todayMonth || state.savedOnly;
  if (state.archiveLoading && wantsArchive) {
    items.push(el("span", { text: "Loading past events…" }));
  } else if (state.archiveError && wantsArchive) {
    items.push(
      el("span", { text: "Past event archive could not be loaded." }),
      action("Retry", () => ensureArchiveLoaded({ force: true }), "button ghost"),
    );
  }
  if (state.savedOnly && !state.monthPinned && !state.day && state.filters.when === "all") {
    const endedSaved = mergeArchiveEvents(state.events, state.archive)
      .filter((event) => isEventSaved(event, state.saved) && !isActiveAt(event, nowMs));
    if (endedSaved.length > 0) {
      const noun = endedSaved.length === 1 ? "saved event has" : "saved events have";
      items.push(
        el("span", { text: `${endedSaved.length} ${noun} already ended.` }),
        action(
          state.showEndedSaved ? "Hide ended saved" : "Show ended saved",
          () => {
            state.showEndedSaved = !state.showEndedSaved;
            render();
          },
          "button ghost",
        ),
      );
    }
  }
  statusBar.replaceChildren(...items);
  statusBar.hidden = items.length === 0;
}

function renderCalendar(scope, nowMs) {
  const { today, todayMonth, savedIds } = scope;
  const bounds = monthBounds(state.month) || monthBounds(todayMonth);
  const [first, last] = bounds;

  const toggle = byId("toggle-calendar");
  toggle.setAttribute("aria-expanded", String(state.calendarOpen));
  toggle.textContent = state.calendarOpen ? "Hide calendar" : "Show calendar";
  byId("calendar-body").hidden = !state.calendarOpen;

  const monthName = formatDay(first, { month: "long", year: "numeric" });
  const summary = state.day
    ? dayLabel(state.day, today)
    : state.monthPinned
      ? monthName
      : `${monthName} · Pick a day or page months to trim the list`;
  byId("calendar-summary").textContent = summary;

  byId("prev-month").disabled = state.month === "0001-01";
  byId("next-month").disabled = state.month === "9999-12";
  byId("month-title").textContent = monthName;
  byId("today-month").hidden = state.month === todayMonth && !state.monthPinned && !state.day;

  if (!state.calendarOpen) return;

  const gridFilters = { ...state.filters, when: "all" };
  const activeForGrid = filterEvents(state.events, gridFilters, { nowMs, savedIds });
  const activeDays = eventsByDay(activeForGrid, first, last);

  const pastPool = mergeArchiveEvents(state.events, state.archive);
  const pastForGrid = filterEvents(pastPool, gridFilters, { nowMs, includeEnded: true, savedIds });
  const pastDays = eventsByDay(pastForGrid, first, last);

  const grid = byId("month-grid");
  const focusedDay = grid.contains(document.activeElement)
    ? document.activeElement.closest("button[data-day]")?.dataset.day ?? null
    : null;

  const cells = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map((name) =>
    el("div", { className: "weekday", text: name }),
  );
  for (let i = utcDate(first).getUTCDay(); i > 0; i -= 1) cells.push(el("div"));
  for (let day = first; day.startsWith(state.month); day = addDays(day, 1)) {
    const isPastDay = day < today;
    const list = (isPastDay ? pastDays.get(day) : activeDays.get(day)) || [];
    const chips = list.slice(0, 3).map((event) =>
      el("span", { className: `event-chip scene-${event.scene}` }, [
        el("strong", { text: SCENES[event.scene].short }),
        el("span", { className: "event-title", text: ` ${event.title}` }),
      ]),
    );
    const classes = ["day"];
    if (day === today) classes.push("today");
    if (isPastDay) classes.push("past-day");
    const button = el("button", { className: classes.join(" ") }, [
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
  grid.replaceChildren(...cells);
  if (focusedDay) {
    grid.querySelector(`[data-day="${focusedDay}"]`)?.focus();
  }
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

function renderFilters(scope, nowMs) {
  const { scenes, neighborhoods, maxCost, cost, venue, tags, q, when } = state.filters;
  const allScenes = scenes.size === SCENE_IDS.length;
  const counts = new Map(SCENE_IDS.map((id) => [id, 0]));
  const filterOpts = state.tab === "map"
    ? { nowMs, savedIds: scope.savedIds }
    : { nowMs, includeEnded: scope.includeEnded, dateRange: scope.dateRange, savedIds: scope.savedIds };
  const pool = state.tab === "map" ? state.events : scope.pool;
  const allMatches = filterEvents(pool, { ...state.filters, scenes: SCENE_IDS }, filterOpts);
  for (const event of allMatches) {
    counts.set(event.scene, counts.get(event.scene) + 1);
  }
  for (const chip of byId("scene-chips").children) {
    const id = chip.dataset.scene;
    chip.setAttribute("aria-pressed", String(id ? !allScenes && scenes.has(id) : allScenes));
    chip.firstElementChild.textContent = id ? counts.get(id) : allMatches.length;
  }

  const savedUpcomingCount = state.events.filter(
    (event) => isActiveAt(event, nowMs) && isEventSaved(event, state.saved),
  ).length;
  const savedBtn = byId("saved-filter");
  savedBtn.setAttribute("aria-pressed", String(state.savedOnly));
  byId("saved-count").textContent = String(savedUpcomingCount);

  const venues = new Map();
  const neighborhoodCounts = new Map();
  const styles = new Map();
  for (const event of pool) {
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
    && !venue && !tags.length && !q.trim() && when === "all" && !state.customPrice
    && !state.savedOnly && !state.monthPinned && !state.day;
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

  byId("saved-filter").addEventListener("click", () => {
    state.savedOnly = !state.savedOnly;
    if (!state.savedOnly) {
      state.showEndedSaved = false;
    } else if (state.saved.size > 0) {
      ensureArchiveLoaded({ force: true });
    }
    render();
  });

  byId("when").addEventListener("change", (event) => {
    state.filters.when = event.target.value;
    state.day = "";
    state.monthPinned = false;
    state.month = richmondNow().date.slice(0, 7);
    filtersChanged();
  });
  for (const key of ["venue", "q"]) {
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
    state.savedOnly = false;
    state.showEndedSaved = false;
    state.monthPinned = false;
    state.day = "";
    state.month = richmondNow().date.slice(0, 7);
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

function downloadIcsFile(events, filename, options = {}) {
  const lastUpdated = isValidIcsTimestamp(state.lastUpdated)
    ? state.lastUpdated
    : new Date().toISOString();
  const ics = renderCalendarIcs(events, { lastUpdated, ...options });
  const blob = new Blob([ics], { type: "text/calendar;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = el("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function savedEligibleEvents(nowMs = Date.now()) {
  return state.events.filter((event) => isEventSaved(event, state.saved) && isIcsEligible(event, nowMs));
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

  const savedEligible = savedEligibleEvents(nowMs);
  const downloadSaved = byId("download-saved");
  downloadSaved.hidden = !state.loaded || savedEligible.length === 0;
  downloadSaved.textContent = `Download saved (.ics) (${savedEligible.length})`;

  byId("window-note").hidden = when === "all" && !state.monthPinned && !state.day && !state.savedOnly;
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

function renderMap(events, target, nowMs) {
  const leaflet = window.L;
  if (!leaflet) {
    byId("map-note").textContent = "The map library could not be loaded. The Events view has every event.";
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
    }).bindPopup(el("div", { className: "popup-events" }, list.map((event) => eventCard(event, true, nowMs))), {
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
    ? `${unmapped} matching event${unmapped === 1 ? " has" : "s have"} no map location; see the Events view.`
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
  if (state.savedOnly && !isEventSaved(event, state.saved)) {
    state.savedOnly = false;
    state.showEndedSaved = false;
  }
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

  const activeEvent = state.events.find(({ uid, id }) => uid === state.event || id === state.event);
  const archivedEvent = activeEvent
    ? null
    : state.archive.find(({ uid, id }) => uid === state.event || id === state.event);
  const event = activeEvent || archivedEvent;

  if (!event && !state.archiveLoaded && !state.archiveError) {
    ensureArchiveLoaded();
  }

  byId("event-copy-value").hidden = true;
  byId("event-copy-status").textContent = "";
  byId("event-title").textContent = event
    ? eventTitle(event)
    : state.archiveLoading ? "Loading event…" : "Event unavailable";
  const body = byId("event-body");
  if (!event) {
    body.replaceChildren(el("p", {
      text: state.archiveLoading
        ? "Looking up this event in the past-event archive…"
        : state.loadError
          ? "Event data could not be loaded. Try again later."
          : "This event could not be found. Close this window to browse upcoming events.",
    }));
  } else {
    const nowMs = Date.now();
    const eventUrl = `${calendarOrigin()}/?event=${encodeURIComponent(eventKey(event))}`;
    const google = event.uid ? externalLink(googleCalendarUrl(event), "Add to Google Calendar") : null;
    const details = externalLink(event.url, "Event details");
    google?.classList.add("button");
    details?.classList.add("button", "ghost");
    let icsAction = null;
    if (activeEvent && event.uid) {
      icsAction = downloadLink(event.uid);
    } else if (archivedEvent && resolveIcsWindow(event) !== null) {
      icsAction = action("Download .ics", () => {
        downloadIcsFile([event], `${safeDownloadSlug(event.title)}.ics`);
      });
    }
    body.replaceChildren(
      eventMeta(event, eventTiming(event), nowMs),
      ...eventDescription(event, true).filter(Boolean),
      el("div", { className: "stub-actions" }, [
        action("Copy event link", () => copyLink(eventUrl, "event-"), "button primary"),
        saveButton(event, "button"),
        icsAction,
        google,
        activeEvent && venueFor(event) && isActiveAt(event, nowMs)
          ? action("Show on Map", () => showOnMap(event))
          : null,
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
  const scope = resolveViewScope(nowMs);
  if (state.tab === "events" && (scope.isArchiveScope || state.month < scope.todayMonth)) {
    ensureArchiveLoaded();
  }
  const events = state.tab === "map"
    ? filterEvents(state.events, state.filters, { nowMs, savedIds: scope.savedIds })
    : filterEvents(scope.pool, state.filters, {
      nowMs,
      includeEnded: scope.includeEnded,
      dateRange: scope.dateRange,
      savedIds: scope.savedIds,
    });
  renderFilters(scope, nowMs);
  renderTicket(events, nowMs);
  if (state.tab === "events") {
    renderCalendar(scope, nowMs);
    renderScopeAndStatus(scope, nowMs);
    renderList(events, scope, nowMs);
  }
  if (state.tab === "map") renderMap(events, target, nowMs);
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
  state.monthPinned = true;
  state.day = "";
  state.filters.when = "all";
  updateFilterInputs();
  if (state.month < richmondNow().date.slice(0, 7)) {
    ensureArchiveLoaded({ force: true });
  }
  filtersChanged();
  if (byId(delta < 0 ? "prev-month" : "next-month").disabled) {
    byId(delta < 0 ? "next-month" : "prev-month").focus();
  }
}

async function init() {
  loadSaved();
  setupTheme();
  setupFilters();
  setupTabs();
  setupDialog();
  setupSubmission();
  readUrl({ initCalendar: true });
  render();

  window.addEventListener("popstate", () => {
    readUrl();
    render();
    renderEventModal();
  });
  window.addEventListener("storage", (event) => {
    if (event.key !== SAVED_STORAGE_KEY) return;
    loadSaved();
    if (state.savedOnly && state.saved.size > 0) ensureArchiveLoaded();
    render();
    if (dialog.open || state.event) renderEventModal();
  });

  byId("toggle-calendar").addEventListener("click", () => {
    state.calendarOpen = !state.calendarOpen;
    render();
  });
  byId("prev-month").addEventListener("click", () => shiftMonth(-1));
  byId("next-month").addEventListener("click", () => shiftMonth(1));
  byId("today-month").addEventListener("click", resetToAllUpcoming);
  byId("month-grid").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-day]");
    if (!button) return;
    const clickedDay = button.dataset.day;
    state.day = state.day === clickedDay ? "" : clickedDay;
    state.month = clickedDay.slice(0, 7);
    state.filters.when = "all";
    updateFilterInputs();
    if (state.day && state.day < richmondNow().date) {
      ensureArchiveLoaded({ force: true });
    }
    filtersChanged();
  });

  byId("copy-url").addEventListener("click", () => copyLink(byId("feed-url").textContent));
  byId("copy-view").addEventListener("click", () => copyLink(new URL(viewUrl(), location.href).href));
  byId("download-saved").addEventListener("click", () => {
    const eligible = savedEligibleEvents();
    if (!eligible.length) {
      byId("copy-status").textContent = "No upcoming calendar-ready saved events to export.";
      return;
    }
    downloadIcsFile(eligible, "rva-saved-events.ics", {
      calendarName: "RVA Indie Arts — Saved Events",
    });
    const noun = eligible.length === 1 ? "saved event" : "saved events";
    byId("copy-status").textContent = `Downloaded ${eligible.length} ${noun} (.ics).`;
  });

  byId("legend").replaceChildren(
    ...SCENE_IDS.map((id) => el("li", {}, [scenePill(id)])),
    el("li", {}, [el("span", { className: "pill scene-shared", text: "Shared venue" })]),
  );

  const [data, venues, health] = await Promise.all(
    ["events", "venues", "health"].map((name) => fetchJson(`data/${name}.json`)),
  );
  const events = Array.isArray(data) ? data : data?.events;
  state.loadError = !Array.isArray(events);
  state.lastUpdated = isValidIcsTimestamp(data?.lastUpdated) ? data.lastUpdated : "";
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
