import { isSafeHttpUrl, resolveIcsWindow } from "./filter-engine.mjs";

const TIME_ZONE = "America/New_York";
const DEFAULT_CALENDAR_NAME = "RVA Indie Arts Hub";
const DEFAULT_CALENDAR_DESC = "Indie arts events across Richmond, VA.";
const encoder = new TextEncoder();
const VTIMEZONE = [
  "BEGIN:VTIMEZONE",
  "TZID:America/New_York",
  "BEGIN:DAYLIGHT",
  "TZOFFSETFROM:-0500",
  "TZOFFSETTO:-0400",
  "TZNAME:EDT",
  "DTSTART:20070311T020000",
  "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
  "END:DAYLIGHT",
  "BEGIN:STANDARD",
  "TZOFFSETFROM:-0400",
  "TZOFFSETTO:-0500",
  "TZNAME:EST",
  "DTSTART:20071104T020000",
  "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
  "END:STANDARD",
  "END:VTIMEZONE",
];

function escapeIcsText(value) {
  return String(value || "")
    .replaceAll("\r\n", "\n")
    .replace(/[\x00-\x08\x0b-\x1f\x7f\u0085\u2028\u2029]/g, "")
    .replaceAll("\\", "\\\\")
    .replaceAll(";", "\\;")
    .replaceAll(",", "\\,")
    .replaceAll("\n", "\\n");
}

function foldIcsLine(line) {
  const lines = [];
  let chunk = "";
  let bytes = 0;
  for (const char of line) {
    const width = encoder.encode(char).length;
    if (bytes + width > 75) {
      lines.push(chunk);
      chunk = " ";
      bytes = 1;
    }
    chunk += char;
    bytes += width;
  }
  lines.push(chunk);
  return lines.join("\r\n");
}

function utcTimestamp(ms) {
  return new Date(ms).toISOString().slice(0, 19).replace(/[-:]/g, "") + "Z";
}

function parseIcsTimestampMs(lastUpdated) {
  const match = typeof lastUpdated === "string" && lastUpdated.match(
    /^(\d{4}-\d{2}-\d{2})(?:[T ]((?:[01]\d|2[0-3]):[0-5]\d)(?::([0-5]\d)(?:[.,]\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$/,
  );
  if (!match) return null;
  const [, day, minute = "00:00", second = "00", zone = "Z"] = match;
  const midnight = new Date(day + "T00:00:00Z");
  const ms = Date.parse([day, "T", minute, ":", second, zone].join(""));
  if (Number.isFinite(ms) && !day.startsWith("0000")
    && midnight.toISOString().slice(0, 10) === day) return ms;
  return null;
}

export function isValidIcsTimestamp(value) {
  return parseIcsTimestampMs(value) !== null;
}

function formatIcsTimestamp(lastUpdated) {
  const ms = parseIcsTimestampMs(lastUpdated);
  if (ms !== null) return utcTimestamp(ms);
  throw new TypeError("events data needs a valid lastUpdated");
}

function timeProperty(name, local) {
  return [name, ";TZID=", TIME_ZONE, ":", local.date.replaceAll("-", ""),
    "T", local.time.replaceAll(":", "")].join("");
}

function titleCase(value) {
  return String(value).replace(/\p{Cased}+/gu, (word) => {
    const [first] = word;
    return first.toUpperCase() + word.toLowerCase().slice(first.length);
  });
}

function description(event, url) {
  const { eventType, danceStyles, level, cost } = event;
  const metadata = [
    eventType && titleCase(eventType),
    Array.isArray(danceStyles) && danceStyles.map((style) => titleCase(String(style).replaceAll("-", " "))).join(", "),
    level && level !== "all-levels" && titleCase(level),
  ].filter(Boolean).join(" • ");
  return [
    event.description, metadata, cost && "Cost: " + cost, url && "More info: " + url,
  ].filter(Boolean).join("\n\n");
}

function buildVevent(event, stamp) {
  const window = resolveIcsWindow(event);
  if (!window) return [];
  const lines = ["BEGIN:VEVENT", "UID:" + event.uid, "DTSTAMP:" + stamp];
  if (window.allDay) {
    lines.push("DTSTART;VALUE=DATE:" + window.startLocal.date.replaceAll("-", ""),
      "DTEND;VALUE=DATE:" + window.endDateExclusive.replaceAll("-", ""));
  } else {
    lines.push(timeProperty("DTSTART", window.startLocal), window.endFold
      ? "DTEND:" + utcTimestamp(window.endUtcMs) : timeProperty("DTEND", window.endLocal));
  }
  const cancelled = event.status === "cancelled";
  const title = cancelled ? "[CANCELLED] " + event.title : event.title;
  const location = [event.location, event.address].filter(Boolean).join(", ");
  const url = isSafeHttpUrl(event.url) ? event.url : "";
  const details = description(event, url);
  lines.push("SUMMARY:" + escapeIcsText(title));
  if (location) lines.push("LOCATION:" + escapeIcsText(location));
  if (details) lines.push("DESCRIPTION:" + escapeIcsText(details));
  if (url) lines.push("URL:" + url);
  if (cancelled) lines.push("STATUS:CANCELLED");
  else if (event.status === "projected") lines.push("STATUS:TENTATIVE");
  lines.push("END:VEVENT");
  return lines;
}

export function renderCalendarIcs(
  events,
  { lastUpdated, calendarName = DEFAULT_CALENDAR_NAME, calendarDescription = DEFAULT_CALENDAR_DESC },
) {
  const stamp = formatIcsTimestamp(lastUpdated);
  const lines = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//RVA Indie Arts Hub//Calendar//EN",
    "CALSCALE:GREGORIAN",
    "METHOD:PUBLISH",
    "X-WR-CALNAME:" + escapeIcsText(calendarName),
    "X-WR-CALDESC:" + escapeIcsText(calendarDescription),
    "X-WR-TIMEZONE:" + TIME_ZONE,
    ...VTIMEZONE,
  ];
  for (const event of events) lines.push(...buildVevent(event, stamp));
  lines.push("END:VCALENDAR", "");
  return lines.map(foldIcsLine).join("\r\n");
}

export function safeDownloadSlug(title) {
  return String(title ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "-")
    .replace(/^-/, "").slice(0, 60).replace(/-$/, "") || "rva-indie-arts";
}
