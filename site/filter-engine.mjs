export const SCENES = {
  burlesque: { label: "Burlesque", short: "Burl" },
  dance: { label: "Social Dance", short: "Dance" },
  "figure-drawing": { label: "Figure Drawing", short: "Draw" },
  film: { label: "Indie Film", short: "Film" },
  comedy: { label: "Comedy & Improv", short: "Comedy" },
  makers: { label: "Makers & Galleries", short: "Makers" },
  "drag-circus": { label: "Drag & Circus", short: "Drag" },
  lit: { label: "Spoken Word & Lit", short: "Lit" },
};

export const SCENE_IDS = Object.keys(SCENES);
export const NEIGHBORHOODS = [
  { id: "arts-district", label: "Arts District & Downtown" },
  { id: "scotts-addition", label: "Scott's Addition" },
  { id: "the-fan", label: "The Fan" },
  { id: "museum-district", label: "Museum District" },
  { id: "carytown", label: "Carytown" },
  { id: "manchester", label: "Manchester" },
  { id: "shockoe", label: "Shockoe Bottom & Slip" },
  { id: "church-hill", label: "Church Hill & East End" },
  { id: "northside", label: "Northside & Lakeside" },
  { id: "near-west-end", label: "Near West End" },
  { id: "southside", label: "Southside & Forest Hill" },
  { id: "greater-rva", label: "Greater RVA" },
];
export const NEIGHBORHOOD_IDS = NEIGHBORHOODS.map(({ id }) => id);

export const WHEN_VALUES = ["all", "tonight", "weekend", "week", "month"];
export const SUPPORTED_ICS_PARAMS = ["scenes", "scene", "neighborhood", "maxCost", "cost", "venue", "tag", "q", "event", "download"];
export const MAX_QUERY_BYTES = 2048;
export const MAX_TAG_CHARS = 200;
export const MAX_NEIGHBORHOOD_CHARS = 240;

const MAX_VENUE_CHARS = 120;
const MAX_EVENT_CHARS = 200;

const TIME_ZONE = "America/New_York";
const DAY_MS = 24 * 60 * 60 * 1000;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const CLOCK = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
const COST_VALUES = ["all", "free", "paid"];
const VIEWS = ["events", "map", "health"];
const LEGACY_VIEW_ALIASES = new Map([["list", "events"], ["calendar", "events"]]);
const encoder = new TextEncoder();

const richmondClock = new Intl.DateTimeFormat("en-CA", {
  timeZone: TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

export function isSafeHttpUrl(url) {
  if (typeof url !== "string" || /[\x00-\x20\x7f\u0085\u2028\u2029\\]/.test(url)
    || !/^https?:\/\/[^/?#]+/i.test(url)) return false;
  try {
    return Boolean(new URL(url).hostname);
  } catch {
    return false;
  }
}

function richmondLocal(instant) {
  const parts = Object.fromEntries(richmondClock.formatToParts(instant)
    .map(({ type, value }) => [type, value]));
  const date = [parts.year.padStart(4, "0"), parts.month, parts.day].join("-");
  const time = [parts.hour, parts.minute, parts.second].join(":");
  return { date, time };
}

export function richmondNow(date = new Date()) {
  const local = richmondLocal(date);
  return { date: local.date, time: local.time.slice(0, 5) };
}

function utcDay(date) {
  return Date.parse(date + "T00:00:00Z");
}

function validDate(date) {
  if (typeof date !== "string" || !DATE.test(date) || date.startsWith("0000")) return false;
  const ms = utcDay(date);
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === date;
}

export function addDays(date, days) {
  return new Date(utcDay(date) + days * DAY_MS).toISOString().split("T")[0];
}

export function monthBounds(month) {
  if (typeof month !== "string" || !/^\d{4}-\d{2}$/.test(month)) return null;
  const first = month + "-01";
  if (!validDate(first)) return null;
  const lastDate = new Date(utcDay(first));
  lastDate.setUTCMonth(lastDate.getUTCMonth() + 1, 0);
  return [first, lastDate.toISOString().slice(0, 10)];
}

export function windowLastLocalDate(window) {
  if (!window) return null;
  if (!window.allDay && window.endLocal.time === "00:00:00"
    && window.endLocal.date > window.startLocal.date) {
    return addDays(window.endLocal.date, -1);
  }
  return window.endLocal.date;
}

function offsetAt(instant) {
  const { date, time } = richmondLocal(instant);
  return Date.parse(date + "T" + time + "Z") - instant;
}

function localInstants(date, time) {
  const wallMs = Date.parse(date + "T" + time + "Z");
  const before = wallMs - offsetAt(wallMs - DAY_MS);
  const after = wallMs - offsetAt(wallMs + DAY_MS);
  if (before === after || offsetAt(after) !== wallMs - after) return [before];
  if (offsetAt(before) !== wallMs - before) return [after];
  // On fall-back both instants exist. In a spring gap the pre-transition
  // offset above gives Python's fold=0 normalization forward.
  return [before, after];
}

export function resolveEffectiveWindow(event) {
  const { date, endDate, startTime, endTime } = event;
  if (event.dateTBA || !validDate(date)
    || (endDate != null && (!validDate(endDate) || endDate < date))
    || [startTime, endTime].some((clock) => clock != null
      && (typeof clock !== "string" || !CLOCK.test(clock)))) return null;

  try {
    const allDay = startTime == null;
    const [startUtcMs] = localInstants(date, allDay ? "00:00:00" : startTime + ":00");
    let endUtcMs;
    if (allDay || (endTime == null && endDate > date)) {
      [endUtcMs] = localInstants(endDate ?? date, "23:59:59");
    } else if (endTime == null) {
      endUtcMs = startUtcMs + 2 * 60 * 60 * 1000;
    } else {
      if (endDate === date && endTime <= startTime) return null;
      const endDay = endDate ?? (endTime <= startTime ? addDays(date, 1) : date);
      if (!validDate(endDay)) return null;
      endUtcMs = localInstants(endDay, endTime + ":00").find((instant) => instant > startUtcMs);
    }
    if (!(endUtcMs > startUtcMs)) return null;

    const startLocal = richmondLocal(startUtcMs);
    const endLocal = richmondLocal(endUtcMs);
    const endFold = Number(localInstants(endLocal.date, endLocal.time)[1] === endUtcMs);
    const endDateExclusive = allDay ? addDays(endLocal.date, 1) : null;
    if (allDay && !validDate(endDateExclusive)) return null;
    return {
      allDay, startUtcMs, endUtcMs, startLocal, endLocal, endFold,
      endDateExclusive,
    };
  } catch {
    return null;
  }
}

export function isActiveAt(event, nowMs = Date.now()) {
  return Boolean(event.dateTBA) || resolveEffectiveWindow(event)?.endUtcMs >= nowMs;
}

export function resolveIcsWindow(event) {
  if (typeof event.uid !== "string" || !event.uid || /[\x00-\x20\x7f\u0085\u2028\u2029]/.test(event.uid)
    || event.status === "tentative" || event.tentative === true) return null;
  return resolveEffectiveWindow(event);
}

export function isIcsEligible(event, nowMs = Date.now(), { includeEnded = false } = {}) {
  const window = resolveIcsWindow(event);
  return window !== null && (includeEnded || window.endUtcMs >= nowMs);
}

export function effectiveCost(event) {
  if (Number.isFinite(event.costValue) && event.costValue >= 0) return event.costValue;
  const text = String(event.cost || "").trim();
  const tickets = text
    .replace(/\$\s*\d[\d,]*(?:\.\d{1,2})?\s*off\b/gi, "")
    .replace(/\+\s*\$\s*\d[\d,]*(?:\.\d{1,2})?\s*(?:fee|fees|tax|service\s+fee)\b/gi, "");
  const prices = [...tickets.matchAll(/\$\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?/g)]
    .map(([, dollars, cents = "0"]) => Number(dollars.replaceAll(",", "") + "." + cents))
    .filter(Number.isFinite);
  if (prices.length) return Math.min(...prices);
  return /\b(free|no\s+cover|no\s+charge|complimentary)\b/i.test(text) ? 0 : null;
}

export function matchesCost(event, { maxCost = null, cost = "all" }) {
  if (maxCost === null && cost === "all") return true;
  const price = effectiveCost(event);
  if (maxCost !== null) return price !== null && price <= maxCost;
  if (cost === "free") return price === 0;
  return price === null ? /\bpaid\b/i.test(String(event.cost || "")) : price > 0;
}

function normalizedTags(values) {
  return [...new Set(values.filter((value) => typeof value === "string")
    .map((value) => value.trim().toLowerCase()).filter(Boolean))];
}

function dedupeQueryTags(values) {
  const byFolded = new Map();
  for (const value of values) {
    const trimmed = value.trim();
    if (!trimmed) continue;
    const folded = trimmed.toLowerCase();
    if (!byFolded.has(folded)) {
      byFolded.set(folded, folded.length <= trimmed.length ? folded : trimmed);
    }
  }
  return [...byFolded.values()];
}

function shortToken(text) {
  if (text.length <= MAX_VENUE_CHARS) return text;
  let h1 = 0x811c9dc5;
  let h2 = 0x01000193;
  for (const byte of encoder.encode(text)) {
    h1 = Math.imul(h1 ^ byte, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (byte + 1), 0x85ebca6b) >>> 0;
  }
  const hash = h1.toString(16).padStart(8, "0") + h2.toString(16).padStart(8, "0");
  let cut = MAX_VENUE_CHARS - hash.length - 1;
  const last = text.charCodeAt(cut - 1);
  if (last >= 0xd800 && last <= 0xdbff) cut -= 1;
  return text.slice(0, cut).trimEnd() + "-" + hash;
}

export function extractTags(event) {
  return normalizedTags([
    ...(Array.isArray(event.tags) ? event.tags : []),
    ...(Array.isArray(event.danceStyles) ? event.danceStyles : []),
    event.eventType, event.level,
  ]);
}

export function matchesTags(event, tags) {
  const wanted = normalizedTags(tags);
  if (!wanted.length) return true;
  const eventTags = extractTags(event);
  return wanted.some((tag) => eventTags.includes(tag));
}

export function normalizeVenueText(text) {
  return String(text ?? "").normalize("NFKC").toLowerCase().replace(/['’]/g, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ").trim();
}

export function canonicalVenueParam(event) {
  const raw = typeof event.venueKey === "string" && event.venueKey
    ? event.venueKey
    : normalizeVenueText(event.location);
  return shortToken(raw);
}

function venueMatcher(venueParam, allEvents) {
  if (!venueParam) return () => true;
  const norm = normalizeVenueText(venueParam);
  const sameName = (event) => Boolean(norm) && normalizeVenueText(event.location) === norm;
  const keys = new Set(allEvents.filter((event) => Boolean(event.venueKey) && sameName(event))
    .map((event) => event.venueKey));
  return (event) => canonicalVenueParam(event) === venueParam || sameName(event)
    || (Boolean(event.venueKey) && (keys.has(event.venueKey)
      || (Boolean(norm) && normalizeVenueText(event.venueKey) === norm)));
}

export function matchesVenue(event, venueParam, allEvents) {
  return venueMatcher(venueParam, allEvents)(event);
}

export function parseQueryState(search) {
  const params = new URLSearchParams(search);
  const scalar = (name) => params.getAll(name).map((value) => value.trim()).filter(Boolean).at(-1) ?? "";
  const bounded = (name, limit) => {
    const value = scalar(name);
    return value.length <= limit ? value : "";
  };
  const option = (name, values, fallback) => {
    const value = scalar(name);
    return values.includes(value) ? value : fallback;
  };
  const sceneParam = params.has("scenes") ? "scenes" : "scene";
  const requested = new Set(params.getAll(sceneParam).join(",").split(",").map((value) => value.trim()));
  const scenes = SCENE_IDS.filter((id) => requested.has(id));
  const rawNeighborhoods = params.getAll("neighborhood").join(",");
  const requestedNeighborhoods = rawNeighborhoods.length <= MAX_NEIGHBORHOOD_CHARS
    ? rawNeighborhoods.split(",").map((value) => value.trim()) : [];

  const rawMax = scalar("maxCost");
  const number = rawMax === "" ? NaN : Number(rawMax);
  const maxCost = Number.isFinite(number) && number >= 0 && number <= 10000 ? number : null;
  const rawTags = params.getAll("tag").join(",");
  const tags = dedupeQueryTags(rawTags.split(","));
  const month = scalar("month");
  const day = scalar("day");
  const event = scalar("event");
  const rawView = scalar("view");
  const mappedView = LEGACY_VIEW_ALIASES.get(rawView) ?? rawView;
  const view = VIEWS.includes(mappedView) ? mappedView : "events";
  return {
    scenes: new Set(scenes.length ? scenes : SCENE_IDS),
    neighborhoods: NEIGHBORHOOD_IDS.filter((id) => requestedNeighborhoods.includes(id)),
    maxCost,
    cost: maxCost === null ? option("cost", COST_VALUES, "all") : "all",
    venue: bounded("venue", MAX_VENUE_CHARS),
    tags: rawTags.length <= MAX_TAG_CHARS && tags.length <= 10 ? tags : [],
    q: bounded("q", 100),
    event: event.length <= MAX_EVENT_CHARS ? event : null,
    download: scalar("download") === "1",
    when: option("when", WHEN_VALUES, "all"),
    view,
    month: /^\d{4}-\d{2}$/.test(month) && validDate(month + "-01") ? month : "",
    day: validDate(day) ? day : "",
  };
}

export function buildCanonicalQuery(state, { forIcs = false } = {}) {
  const { scenes, neighborhoods = [], maxCost, cost, venue, tags, q, when, view, month, day, event, download } = state;
  const params = new URLSearchParams();
  const selected = new Set(scenes ?? SCENE_IDS);
  const subset = SCENE_IDS.filter((id) => selected.has(id));
  if (subset.length && subset.length < SCENE_IDS.length) params.set("scenes", subset.join(","));
  const neighborhoodSubset = NEIGHBORHOOD_IDS.filter((id) => neighborhoods.includes(id));
  if (neighborhoodSubset.length) params.set("neighborhood", neighborhoodSubset.join(","));
  if (maxCost != null) params.set("maxCost", maxCost);
  else if (cost && cost !== "all") params.set("cost", cost);
  if (venue) params.set("venue", venue);
  if (tags?.length) params.set("tag", tags.join(","));
  if (q?.trim()) params.set("q", q.trim());
  if (event) params.set("event", event);
  if (download) params.set("download", "1");
  if (!forIcs) {
    const normalizedView = LEGACY_VIEW_ALIASES.get(view) ?? (view || "events");
    if (when && when !== "all") params.set("when", when);
    if (normalizedView !== "events") params.set("view", normalizedView);
    if (normalizedView === "events" && month) params.set("month", month);
    if (normalizedView === "events" && day) params.set("day", day);
  }
  const query = params.toString();
  const byteLength = encoder.encode(query).length;
  return { query, byteLength, exceedsLimit: byteLength > MAX_QUERY_BYTES };
}

export function dateWindow(when, today) {
  if (when === "tonight") return [today, today];
  if (when === "week") return [today, addDays(today, 6)];
  if (when === "month") {
    const next = new Date(utcDay(today.slice(0, 7) + "-01"));
    next.setUTCMonth(next.getUTCMonth() + 1, 0);
    return [today, next.toISOString().slice(0, 10)];
  }
  const daysToSunday = (7 - new Date(utcDay(today)).getUTCDay()) % 7;
  return [addDays(today, Math.max(0, daysToSunday - 2)), addDays(today, daysToSunday)];
}

export function savedKey(event) {
  return event?.id || event?.uid || "";
}

export function isEventSaved(event, savedIds) {
  if (!event || !savedIds || savedIds.size === 0) return false;
  return Boolean((event.id && savedIds.has(event.id)) || (event.uid && savedIds.has(event.uid)));
}

export function toggleSavedKey(event, savedIds, { maxSize = 500 } = {}) {
  if (!event || !savedIds) return false;
  if (isEventSaved(event, savedIds)) {
    if (event.id) savedIds.delete(event.id);
    if (event.uid) savedIds.delete(event.uid);
    return false;
  }
  if (savedIds.size >= maxSize) return null;
  const key = savedKey(event);
  if (!key) return false;
  savedIds.add(key);
  return true;
}

export function mergeArchiveEvents(activeEvents = [], archiveEvents = []) {
  const seenIds = new Set();
  const seenUids = new Set();
  const merged = [];
  for (const list of [activeEvents, archiveEvents]) {
    for (const event of list) {
      if (!event) continue;
      if ((event.id && seenIds.has(event.id)) || (event.uid && seenUids.has(event.uid))) continue;
      if (event.id) seenIds.add(event.id);
      if (event.uid) seenUids.add(event.uid);
      merged.push(event);
    }
  }
  return merged.sort((a, b) =>
    `${a.date || "9999-12-31"} ${a.startTime || ""}`.localeCompare(`${b.date || "9999-12-31"} ${b.startTime || ""}`),
  );
}

export function filterEvents(
  events,
  state,
  { nowMs = Date.now(), forIcs = false, includeEnded = false, dateRange = null, savedIds = null } = {},
) {
  const { scenes = SCENE_IDS, neighborhoods = [], venue, tags = [], q = "", when = "all" } = state;
  const selected = new Set(scenes);
  const needle = q.trim().toLowerCase();
  const range = !forIcs
    ? (dateRange ?? (when !== "all" ? dateWindow(when, richmondNow(nowMs).date) : null))
    : null;
  const atVenue = venueMatcher(venue, events);
  return events.filter((event) => {
    if (savedIds && !isEventSaved(event, savedIds)) return false;
    if (!selected.has(event.scene) || !matchesCost(event, state) || !atVenue(event)) return false;
    if (neighborhoods.length && !neighborhoods.includes(event.neighborhood || "")) return false;
    if (!matchesTags(event, tags)) return false;
    if (needle && ![event.title, event.location, event.address, event.description, event.instructor,
      SCENES[event.scene].label, ...extractTags(event)].filter(Boolean)
      .join(" ").toLowerCase().includes(needle)) return false;
    if (forIcs) return isIcsEligible(event, nowMs);
    if (!range) return includeEnded ? true : isActiveAt(event, nowMs);
    const window = resolveEffectiveWindow(event);
    return window !== null && (includeEnded || window.endUtcMs >= nowMs)
      && window.startLocal.date <= range[1] && windowLastLocalDate(window) >= range[0];
  });
}

export function describeFilterSummary(state, events = []) {
  const { scenes = SCENE_IDS, neighborhoods = [], maxCost, cost, venue, tags, q } = state;
  const selection = new Set(scenes);
  const labels = SCENE_IDS.filter((id) => selection.has(id)).map((id) => SCENES[id].label);
  const parts = [labels.length && labels.length < SCENE_IDS.length ? labels.join(", ") : "All scenes"];
  const neighborhoodLabels = NEIGHBORHOODS.filter(({ id }) => neighborhoods.includes(id)).map(({ label }) => label);
  if (neighborhoodLabels.length) parts.push(neighborhoodLabels.join(", "));
  if (maxCost != null) parts.push("$" + maxCost + " or less");
  else if (cost === "free" || cost === "paid") parts.push(cost === "free" ? "Free" : "Paid");
  if (venue) parts.push(events.find((event) => canonicalVenueParam(event) === venue && event.location)?.location ?? venue);
  if (tags?.length) parts.push(tags.join(", "));
  if (q) parts.push(q);
  return parts.join(" · ");
}

export function eventKey(event) {
  return event.uid || event.id;
}

function compactUtc(ms) {
  return new Date(ms).toISOString().slice(0, 19).replace(/[-:]/g, "") + "Z";
}

export function googleCalendarUrl(event) {
  const window = resolveIcsWindow(event);
  if (!window) return null;
  const dates = window.allDay
    ? [window.startLocal.date, window.endDateExclusive].map((date) => date.replaceAll("-", ""))
    : [compactUtc(window.startUtcMs), compactUtc(window.endUtcMs)];
  const params = new URLSearchParams({
    action: "TEMPLATE", text: event.title ?? "", dates: dates.join("/"),
    location: [event.location, event.address].filter(Boolean).join(", "),
    details: [event.description, isSafeHttpUrl(event.url) ? event.url : null].filter(Boolean).join("\n\n"),
  });
  return "https://calendar.google.com/calendar/render?" + params;
}
