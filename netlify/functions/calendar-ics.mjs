import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  MAX_QUERY_BYTES, SUPPORTED_ICS_PARAMS, filterEvents, isIcsEligible, parseQueryState,
} from "../../site/filter-engine.mjs";
import { renderCalendarIcs, safeDownloadSlug } from "../lib/ics-render.mjs";

export const config = { path: "/calendar.ics" };

const encoder = new TextEncoder();
const headers = {
  "Netlify-Vary": "query=" + SUPPORTED_ICS_PARAMS.join("|"),
  "X-Robots-Tag": "noindex, nofollow",
  "X-Content-Type-Options": "nosniff",
};

async function readBundledData() {
  let raw;
  try {
    raw = await readFile(path.resolve(process.cwd(), "site/data/events.json"), "utf8");
  } catch {
    raw = await readFile(fileURLToPath(new URL("../../site/data/events.json", import.meta.url)), "utf8");
  }
  return JSON.parse(raw);
}

function errorResponse(request, status, message, extraHeaders) {
  return new Response(request.method === "HEAD" ? null : message + "\n", {
    status,
    headers: {
      ...headers,
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      "Netlify-CDN-Cache-Control": "no-store",
      ...extraHeaders,
    },
  });
}

export function createHandler({ loadEvents = readBundledData, now = Date.now } = {}) {
  let cached;
  const getEvents = () => {
    cached ??= Promise.resolve().then(loadEvents).catch((error) => {
      cached = undefined;
      throw error;
    });
    return cached;
  };
  return async function calendarIcs(request) {
    if (request.method !== "GET" && request.method !== "HEAD") {
      return errorResponse(request, 405, "Method Not Allowed", { Allow: "GET, HEAD" });
    }
    const rawQuery = request.url.match(/^[^?#]*\?([^#]*)/)?.[1] ?? "";
    if (encoder.encode(rawQuery).length > MAX_QUERY_BYTES) {
      return errorResponse(request, 400, "Calendar query is too long");
    }
    const state = parseQueryState("?" + rawQuery);
    if (state.event === null) return errorResponse(request, 404, "Calendar event not found");
    try {
      const { events, lastUpdated } = await getEvents();
      if (!Array.isArray(events) || events.some((event) => !event || typeof event !== "object" || Array.isArray(event))) {
        throw new TypeError("events data needs an events array");
      }
      const nowMs = now();
      let selected;
      let singleEvent;
      if (state.event) {
        singleEvent = events.find((event) => event.uid === state.event || event.id === state.event);
        if (!singleEvent || !isIcsEligible(singleEvent, nowMs, { includeEnded: true })) {
          return errorResponse(request, 404, "Calendar event not found");
        }
        selected = [singleEvent];
      } else {
        selected = filterEvents(events, state, { nowMs, forIcs: true });
      }

      const calendar = renderCalendarIcs(selected, { lastUpdated });
      const disposition = state.download
        ? 'attachment; filename="' + safeDownloadSlug(singleEvent?.title) + '.ics"'
        : 'inline; filename="rva-indie-arts.ics"';
      return new Response(request.method === "HEAD" ? null : calendar, {
        headers: {
          ...headers,
          "Content-Type": "text/calendar; charset=utf-8",
          "Content-Disposition": disposition,
          "Cache-Control": "public, max-age=300",
          "Netlify-CDN-Cache-Control": "public, durable, s-maxage=900, stale-while-revalidate=3600",
        },
      });
    } catch {
      return errorResponse(request, 500, "Calendar data unavailable");
    }
  };
}

export default createHandler();
