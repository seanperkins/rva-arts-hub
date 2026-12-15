import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  MAX_NEIGHBORHOOD_CHARS, NEIGHBORHOODS, NEIGHBORHOOD_IDS, SCENE_IDS,
  buildCanonicalQuery, canonicalVenueParam, dateWindow, describeFilterSummary, effectiveCost,
  eventKey, extractTags, filterEvents, googleCalendarUrl, isActiveAt, isEventSaved, isIcsEligible,
  isSafeHttpUrl, matchesCost, matchesTags, matchesVenue, mergeArchiveEvents, monthBounds,
  parseQueryState, resolveEffectiveWindow, richmondNow, savedKey, toggleSavedKey,
  windowLastLocalDate,
} from "../site/filter-engine.mjs";
import defaultHandler, { config, createHandler } from "../netlify/functions/calendar-ics.mjs";
import { isValidIcsTimestamp, renderCalendarIcs, safeDownloadSlug } from "../netlify/lib/ics-render.mjs";
import {
  isValidIcsTimestamp as siteIsValidIcsTimestamp,
  renderCalendarIcs as siteRenderCalendarIcs,
} from "../site/ics-render.mjs";

const lastUpdated = "2026-12-14T12:00:00Z";
const nowMs = Date.parse("2026-12-14T15:00:00Z");
const standard = {
  id: "event-1", uid: "event-1@rva-arts-hub", title: "Salsa, Social!", scene: "dance",
  date: "2026-12-14", startTime: "20:00", endTime: "22:00", location: "Gallery 5",
  venueKey: "200 w marshall st", address: "200 W Marshall St", description: "Come dance",
  instructor: "Ana", cost: "$12.50", danceStyles: ["Salsa", "West-Coast-Swing"],
  eventType: "social", level: "beginner", tags: [" Drop-In "], url: "https://example.org/dance?a=1&b=2",
};

const overnight = { startTime: "21:00", endTime: "01:00" };
const multiday = { endDate: "2026-12-16", endTime: null };
const allDay = { ...multiday, startTime: null };
const springGap = { date: "2027-03-14", startTime: "02:30", endTime: null };
const invalidSpring = { ...springGap, endTime: "03:00" };
const fallFold = { date: "2027-11-07", startTime: "00:30", endTime: null };

test("effective time windows use Richmond wall time and elapsed durations", () => {
  const fixtures = [
    [{}, "2026-12-15T01:00:00Z", "2026-12-15T03:00:00Z", 0],
    [overnight, "2026-12-15T02:00:00Z", "2026-12-15T06:00:00Z", 0],
    [multiday, "2026-12-15T01:00:00Z", "2026-12-17T04:59:59Z", 0],
    [allDay, "2026-12-14T05:00:00Z", "2026-12-17T04:59:59Z", 0],
    [springGap, "2027-03-14T07:30:00Z", "2027-03-14T09:30:00Z", 0],
    [fallFold, "2027-11-07T04:30:00Z", "2027-11-07T06:30:00Z", 1],
    [{ ...fallFold, startTime: "01:30" }, "2027-11-07T05:30:00Z", "2027-11-07T07:30:00Z", 0],
    [{ ...springGap, endTime: "04:00" }, "2027-03-14T07:30:00Z", "2027-03-14T08:00:00Z", 0],
  ];
  for (const [fields, start, end, endFold] of fixtures) {
    const window = resolveEffectiveWindow({ ...standard, ...fields });
    assert.equal(window.startUtcMs, Date.parse(start));
    assert.equal(window.endUtcMs, Date.parse(end));
    assert.equal(window.endFold, endFold);
  }
  for (const fields of [invalidSpring, { date: "2027-02-29" }, { startTime: "24:00" },
    { endDate: "2026-12-13" }, { ...overnight, endDate: standard.date }]) {
    assert.equal(resolveEffectiveWindow({ ...standard, ...fields }), null);
  }
  assert.deepEqual(richmondNow(new Date("2026-12-15T04:30:00Z")), { date: "2026-12-14", time: "23:30" });
});

const ended = { ...standard, id: "ended-id", uid: "ended-uid", title: "Ended", startTime: "07:00", endTime: "08:00" };
const tba = { ...standard, id: "tba-id", uid: "tba-uid", date: null, dateTBA: true };
const tentative = { ...standard, id: "tentative-id", uid: "tentative-uid", tentative: true };
const missingUid = { ...standard, id: "no-uid", uid: undefined };

test("eligibility keeps an ended event out of page results and collection feeds", () => {
  assert.equal(isActiveAt(ended, nowMs), false);
  assert.equal(isActiveAt(ended, Date.parse("2026-12-14T13:00:00Z")), true);
  assert.equal(isIcsEligible(ended, nowMs), false);
  assert.equal(isIcsEligible(ended, nowMs, { includeEnded: true }), true);
  for (const event of [tba, tentative, missingUid, { ...standard, status: "tentative" }]) {
    assert.equal(isActiveAt(event, nowMs), true);
    assert.equal(isIcsEligible(event, nowMs, { includeEnded: true }), false);
  }
  assert.equal(eventKey(standard), standard.uid);
  assert.equal(eventKey(missingUid), missingUid.id);
});

test("cost prefers a finite numeric override, then the lowest remaining ticket price", () => {
  const fixtures = [
    ["Free", 0], ["No cover", 0], ["No charge", 0], ["Complimentary", 0],
    ["Free with $15 cover", 15], ["Free for members, $15 general", 15],
    ["$1,200 VIP table", 1200], ["$25 ($5 off with student ID)", 25], ["$15 + $3 fee", 15],
    ["$10–$20", 10], ["$300 (8-week series)", 300], ["Paid (price not shown)", null],
    ["See website", null], ["$12.50 + $1 service fee", 12.5], ["$0", 0],
  ];
  for (const [cost, expected] of fixtures) {
    assert.equal(effectiveCost({ cost }), expected, cost);
  }
  assert.equal(effectiveCost({ cost: "$80", costValue: 12.5 }), 12.5);
  for (const costValue of [-1, "1", NaN, Infinity]) {
    assert.equal(effectiveCost({ cost: "$80", costValue }), 80);
  }
  assert.equal(matchesCost({ cost: "Paid (price not shown)" }, { cost: "paid" }), true);
  for (const cost of ["See website", "Varies", "Free", "No cover", "$0"]) {
    assert.equal(matchesCost({ cost }, { cost: "paid" }), false);
  }
});

test("query names are case-sensitive and repeated values follow precedence", () => {
  const query = "?scene=figure-drawing&scenes=dance&scenes=burlesque,dance&maxCost=10&maxCost=12.50&maxCost=&cost=paid"
    + "&tag=SaLsA&tag=bachata,salsa&venue=Gallery+5&venue=&q=one&q=Ana&Q=bad&event=event-1"
    + "&when=week&view=calendar&month=2026-12&day=2026-12-14&download=1";
  const state = parseQueryState(query);
  assert.deepEqual([...state.scenes], ["burlesque", "dance"]);
  assert.equal(state.maxCost, 12.5);
  assert.deepEqual(state.tags, ["salsa", "bachata"]);
  assert.equal(state.q, "Ana");
  assert.equal(state.venue, "Gallery 5");
  assert.deepEqual([...parseQueryState("?scene=dance&scene=burlesque").scenes], ["burlesque", "dance"]);
  assert.deepEqual([...parseQueryState("?Scenes=dance").scenes], SCENE_IDS);
  assert.deepEqual([...parseQueryState("?scene=dance&scenes=unknown").scenes], SCENE_IDS);
  assert.deepEqual([...parseQueryState("?scene=dance&scenes=").scenes], SCENE_IDS);

  const { query: view } = buildCanonicalQuery(state);
  assert.equal(state.view, "events");
  assert.doesNotMatch(view, /\bview=/);
  assert.match(view, /\bmonth=2026-12\b/);
  assert.match(view, /\bday=2026-12-14\b/);
  assert.deepEqual(parseQueryState(view), state);
  assert.equal(parseQueryState("?view=list").view, "events");
  assert.equal(parseQueryState("?view=calendar").view, "events");
  assert.equal(parseQueryState("?view=map").view, "map");
  assert.equal(buildCanonicalQuery({ view: "map", month: "2026-12", day: "2026-12-14" }).query, "view=map");
  const { query: ics } = buildCanonicalQuery(state, { forIcs: true });
  assert.equal(ics, "scenes=burlesque%2Cdance&maxCost=12.5&venue=Gallery+5&tag=salsa%2Cbachata&q=Ana&event=event-1&download=1");
  assert.equal(parseQueryState("?month=2027-13&day=2027-02-29").day, "");
  assert.equal(parseQueryState("?month=2027-13").month, "");
});

test("neighborhoods require exact keys and slugs and serialize in registry order", () => {
  const state = parseQueryState("?Neighborhood=manchester&neighborhood=Carytown,scotts-addition"
    + "&neighborhood=%20arts-district%20,scotts-addition,unknown");
  assert.deepEqual(state.neighborhoods, ["arts-district", "scotts-addition"]);
  const expected = "neighborhood=arts-district%2Cscotts-addition";
  assert.equal(buildCanonicalQuery(state).query, expected);
  assert.deepEqual(parseQueryState(expected), state);
  assert.deepEqual(parseQueryState("?NEIGHBORHOOD=manchester&neighborhood=Carytown").neighborhoods, []);
  assert.equal(buildCanonicalQuery({ neighborhoods: ["Carytown", "unmapped"] }).query, "");
  assert.equal(buildCanonicalQuery({
    neighborhoods: ["scotts-addition", "arts-district", "scotts-addition", "Carytown"],
  }, { forIcs: true }).query, expected);
  assert.equal(describeFilterSummary(state), "All scenes · Arts District & Downtown, Scott's Addition");
});

test("neighborhood limit counts the full decoded value before splitting or trimming", () => {
  assert.equal(MAX_NEIGHBORHOOD_CHARS, 240);
  const base = "neighborhood=carytown&neighborhood=";
  const padding = "+".repeat(MAX_NEIGHBORHOOD_CHARS - "carytown,".length);
  assert.deepEqual(parseQueryState(base + padding).neighborhoods, ["carytown"]);
  assert.deepEqual(parseQueryState(base + padding + "+").neighborhoods, []);
  assert.deepEqual(parseQueryState(base + ",".repeat(240)).neighborhoods, []);
  const all = parseQueryState("neighborhood=" + NEIGHBORHOOD_IDS.join(","));
  assert.deepEqual(all.neighborhoods, NEIGHBORHOOD_IDS);
  assert.deepEqual(parseQueryState(buildCanonicalQuery(all).query).neighborhoods, NEIGHBORHOOD_IDS);
});

test("neighborhood registry IDs, labels and order match Python", () => {
  const python = spawnSync("python3", ["-c",
    "import json; from hub_lib.neighborhoods import NEIGHBORHOODS, NEIGHBORHOOD_IDS; "
    + "print(json.dumps([NEIGHBORHOODS, NEIGHBORHOOD_IDS]))",
  ], { cwd: new URL("..", import.meta.url), encoding: "utf8" });
  assert.ifError(python.error);
  assert.equal(python.status, 0, python.stderr);
  assert.deepEqual(JSON.parse(python.stdout), [NEIGHBORHOODS, NEIGHBORHOOD_IDS]);
});

test("field limits count decoded characters and the canonical URL reports the full encoded budget", () => {
  const params = new URLSearchParams({
    q: "é".repeat(100), venue: "é".repeat(120), event: "é".repeat(200),
    tag: "a".repeat(201),
  });
  const state = parseQueryState(params.toString());
  assert.deepEqual(state.tags, []);
  assert.deepEqual(parseQueryState("tag=a,b,c,d,e,f,g,h,i,j,k").tags, []);
  assert.equal(state.q.length, 100);
  assert.equal(state.venue.length, 120);
  assert.equal(state.event.length, 200);
  const result = buildCanonicalQuery(state, { forIcs: true });
  assert.equal(result.byteLength, 2536);
  assert.equal(result.exceedsLimit, true);
  assert.equal(parseQueryState(result.query).event, state.event);
  assert.equal(new URLSearchParams(buildCanonicalQuery({ q: "é".repeat(400) }).query).get("q").length, 400);
});

test("shared filters preserve aliases across scenes and match any normalized tag", () => {
  const alias = { ...standard, id: "alias", scene: "burlesque", location: "GALLERY-5" };
  const other = { ...standard, id: "other", venueKey: "", location: "Different", cost: "No cover",
    danceStyles: ["bachata"], level: "advanced" };
  const keyless = { ...standard, id: "keyless", venueKey: "", location: "Gallery 5" };
  const event = { ...standard, location: "The performance hall" };
  const events = [event, alias, other, keyless];
  const ids = (query) => filterEvents(events, parseQueryState(query), { nowMs }).map((e) => e.id);
  assert.deepEqual(extractTags(event), ["drop-in", "salsa", "west-coast-swing", "social", "beginner"]);
  assert.deepEqual(ids("scenes=dance&venue=gallery+5"), ["event-1", "keyless"]);
  assert.deepEqual(ids("venue=200+W+Marshall+St"), ["event-1", "alias"]);
  assert.equal(canonicalVenueParam(keyless), "gallery 5");
  assert.equal(canonicalVenueParam(event), "200 w marshall st");
  assert.equal(matchesVenue(other, "Gallery 5", events), false);
  assert.deepEqual(ids("tag=beginner,bachata"), ["event-1", "alias", "other", "keyless"]);
  assert.deepEqual(ids("tag=bachata"), ["other"]);
  assert.deepEqual(ids("tag=drop-in&scenes=dance&q=performance+hall"), ["event-1"]);
  for (const q of ["ana", "social+dance", "come+dance", "200+w", "drop-in", "salsa%2C+social"]) {
    assert.ok(ids("q=" + q).includes("event-1"), q);
  }
  assert.deepEqual(ids("maxCost=0&cost=paid"), ["other"]);
  assert.deepEqual(ids("maxCost=10"), ["other"]);
  assert.deepEqual(ids("maxCost=12.50"), ["event-1", "alias", "other", "keyless"]);
  assert.deepEqual(ids("maxCost=20"), ["event-1", "alias", "other", "keyless"]);
  for (const raw of ["-1", "NaN", "Infinity", "10001"]) {
    assert.deepEqual(ids("maxCost=" + raw + "&cost=free"), ["other"]);
  }
  assert.deepEqual(ids("cost=paid"), ["event-1", "alias", "keyless"]);
  assert.match(describeFilterSummary(parseQueryState("scenes=dance&venue=200+w+marshall+st"), events), /Social Dance.*The performance hall/);
});

test("Richmond date windows apply only to the page", () => {
  const saturday = { ...standard, date: "2026-12-19" };
  const january = { ...standard, date: "2027-01-01" };
  const events = [standard, saturday, january, tba, tentative, ended];
  for (const [when, expected] of [
    ["all", [standard, saturday, january, tba, tentative]],
    ["tonight", [standard, tentative]], ["weekend", [saturday]],
    ["week", [standard, saturday, tentative]], ["month", [standard, saturday, tentative]],
  ]) {
    const state = parseQueryState("when=" + when);
    assert.deepEqual(filterEvents(events, state, { nowMs }), expected);
    assert.deepEqual(filterEvents(events, state, { nowMs, forIcs: true }), [standard, saturday, january]);
  }
});

test("Google Calendar uses UTC for timed events and an exclusive all-day end", () => {
  assert.equal(new URL(googleCalendarUrl({ ...standard, ...fallFold })).searchParams.get("dates"),
    "20271107T043000Z/20271107T063000Z");
  assert.equal(new URL(googleCalendarUrl({ ...standard, ...allDay })).searchParams.get("dates"),
    "20261214/20261217");
  assert.equal(googleCalendarUrl(missingUid), null);
});

const unsafeUrls = [
  "http:example.com", "https:///example.com", "https:////example.com",
  "https://example.org/\r\nX-EVIL:yes", "https://example.org/a b", "https://example.org\\@evil.org",
  "javascript:alert(1)", "https://example.org:65536/", "https://example.org:bad/", "https://",
  "https://example.org/\u0085", "https://example.org/\u2028", "https://example.org/\u2029",
];

test("URL validation rejects malformed authorities and serialized ICS never salvages a URL", () => {
  for (const url of [...unsafeUrls, "https://%ZZ.example/", null, 23]) {
    assert.equal(isSafeHttpUrl(url), false, String(url));
    const ics = renderCalendarIcs([{ ...standard, url }], { lastUpdated });
    assert.doesNotMatch(ics, /\r\nURL:|More info:/);
  }
  const url = "HTTPS://example.org:443/a;b?q=two%20words";
  assert.equal(isSafeHttpUrl(url), true);
  assert.ok(renderCalendarIcs([{ ...standard, url }], { lastUpdated }).includes("URL:" + url + "\r\n"));
});

test("VEVENT bytes match Python across timing, text, metadata, and status fixtures", () => {
  const fixtures = [
    {}, overnight, multiday, allDay, springGap, invalidSpring, fallFold,
    { status: "cancelled" }, { status: "projected", level: "all-levels" },
    { title: "🎨 Élan, show; encore\\!".repeat(9),
      description: "First\r\nsecond\nthird\rlone\r\nEND:VEVENT\r\nX-FAKE:injected\t\u007f\u0085\u2028\u2029\n" + "🪩 ¿Baila? ".repeat(28),
      eventType: "r&b Class", danceStyles: ["west-coast-swing", "hip-hop"], level: "all-levels" },
    ...unsafeUrls.map((url) => ({ url })),
    { uid: "" }, { dateTBA: true }, { status: "tentative" },
  ].map((fields, index) => ({ ...standard, uid: "parity-" + index, ...fields }));
  const python = spawnSync("python3", ["-c", [
    "import json, sys",
    "from rva_calendar_core.ics import feed_eligible, render_ics",
    "data = json.load(sys.stdin)",
    "items = [(event, event['uid']) for event in data['events'] if event['uid'] and feed_eligible(event, None, False)]",
    "ics = render_ics(items, prodid='test', calendar_name='test', calendar_description='', last_updated=data['lastUpdated'])",
    "sys.stdout.buffer.write(ics.encode('utf-8'))",
  ].join("\n")], { cwd: new URL("..", import.meta.url), input: JSON.stringify({ events: fixtures, lastUpdated }), encoding: "utf8" });
  assert.ifError(python.error);
  assert.equal(python.status, 0, python.stderr);
  const calendar = renderCalendarIcs(fixtures, { lastUpdated });
  const vevents = (ics) => ics.match(/BEGIN:VEVENT\r\n.*?\r\nEND:VEVENT\r\n/gs);
  assert.deepEqual(vevents(calendar), vevents(python.stdout));
  assert.match(calendar, /\r\nBEGIN:VTIMEZONE\r\nTZID:America\/New_York\r\n/);
  assert.match(calendar, /DTEND:20271107T063000Z/);
  assert.match(calendar, /STATUS:CANCELLED/);
  assert.match(calendar, /STATUS:TENTATIVE/);
  assert.doesNotMatch(calendar.replaceAll("\r\n", ""), /[\r\n]/);
  for (const line of calendar.split("\r\n")) assert.ok(Buffer.byteLength(line) <= 75, line);
  const unfolded = calendar.replaceAll("\r\n ", "");
  assert.ok(unfolded.includes("First\\nsecond\\nthirdlone\\nEND:VEVENT\\nX-FAKE:injected\t\\n" + "🪩 ¿Baila? ".repeat(28)));
  assert.doesNotMatch(unfolded, /\r\nX-FAKE:/);
});

const handler = createHandler({ now: () => nowMs,
  loadEvents: async () => ({ lastUpdated, events: [standard, ended, tba, tentative, missingUid] }) });
const request = (query = "", method = "GET") => new Request("https://example.net/calendar.ics" + query, { method });

function assertHeaders(response, status) {
  assert.equal(response.status, status);
  assert.equal(response.headers.get("Netlify-Vary"), "query=scenes|scene|neighborhood|maxCost|cost|venue|tag|q|event|download");
  assert.equal(response.headers.get("X-Robots-Tag"), "noindex, nofollow");
  assert.equal(response.headers.get("X-Content-Type-Options"), "nosniff");
  assert.equal(response.headers.get("Cache-Control"), status === 200 ? "public, max-age=300" : "no-store");
  assert.equal(response.headers.get("Netlify-CDN-Cache-Control"), status === 200
    ? "public, durable, s-maxage=900, stale-while-revalidate=3600" : "no-store");
  assert.equal(response.headers.get("Content-Type"), status === 200
    ? "text/calendar; charset=utf-8" : "text/plain; charset=utf-8");
}

test("GET serves an evergreen collection and HEAD preserves response headers and status", async () => {
  assert.deepEqual(config, { path: "/calendar.ics" });
  const query = "?scene=dance&when=weekend&tag=salsa";
  const get = await handler(request(query));
  assertHeaders(get, 200);
  assert.equal(get.headers.get("Content-Disposition"), 'inline; filename="rva-indie-arts.ics"');
  const calendar = await get.text();
  assert.ok(calendar.includes("X-WR-CALDESC:Indie arts events across Richmond\\, VA.\r\n"));
  assert.match(calendar, /UID:event-1@rva-arts-hub/);
  assert.equal(calendar.match(/BEGIN:VEVENT/g).length, 1);
  const head = await handler(request(query, "HEAD"));
  assertHeaders(head, 200);
  assert.deepEqual([...head.headers], [...get.headers]);
  assert.equal(await head.text(), "");
  const empty = await handler(request("?scenes=figure-drawing"));
  assertHeaders(empty, 200);
  const emptyText = await empty.text();
  assert.match(emptyText, /^BEGIN:VCALENDAR\r\n/);
  assert.match(emptyText, /BEGIN:VTIMEZONE/);
  assert.match(emptyText, /END:VCALENDAR\r\n$/);
  assert.doesNotMatch(emptyText, /VEVENT/);
  const ignored = await handler(request("??scenes=figure-drawing"));
  assert.match(await ignored.text(), /UID:event-1@rva-arts-hub/);
});

test("neighborhood collections combine with scene filters and preserve legacy burlesque feeds", async () => {
  assert.deepEqual(SCENE_IDS, [
    "burlesque", "dance", "figure-drawing", "film", "comedy", "makers", "drag-circus", "lit",
  ]);
  const events = [
    { ...standard, scene: "burlesque", uid: "burl", neighborhood: "arts-district" },
    { ...standard, scene: "film", uid: "film", neighborhood: "scotts-addition" },
    { ...standard, scene: "lit", uid: "lit", neighborhood: "carytown" },
    { ...standard, uid: "legacy" },
  ];
  const custom = createHandler({ loadEvents: async () => ({ lastUpdated, events }), now: () => nowMs });
  const neighborhoods = "neighborhood=arts-district,scotts-addition";
  for (const [query, expected] of [
    [neighborhoods, ["burl", "film"]],
    ["scenes=film&" + neighborhoods, ["film"]],
    ["scenes=burlesque", ["burl"]],
  ]) {
    const state = parseQueryState(query);
    assert.deepEqual(filterEvents(events, state, { nowMs }).map((event) => event.uid), expected);
    const response = await custom(request("?" + query));
    assertHeaders(response, 200);
    const calendar = await response.text();
    const uids = [...calendar.matchAll(/^UID:(.*)\r$/gm)].map(([, uid]) => uid);
    assert.deepEqual(uids, expected);
  }
  assert.deepEqual(filterEvents(events, { q: "salsa" }, { nowMs }), events);
});

test("single-event lookup accepts a UID or ID and includes an ended event despite collection filters", async () => {
  for (const key of ["ended-id", "ended-uid"]) {
    const result = await handler(request("?event=" + key + "&scenes=burlesque&neighborhood=carytown&q=unmatched"));
    assertHeaders(result, 200);
    assert.match(await result.text(), /UID:ended-uid/);
  }
  for (const key of ["unknown", "tba-uid", "tentative-id", "no-uid", "x".repeat(201)]) {
    assertHeaders(await handler(request("?event=" + key)), 404);
  }
  const head = await handler(request("?event=unknown", "HEAD"));
  assertHeaders(head, 404);
  assert.equal(await head.text(), "");
});

test("downloads use bounded ASCII attachment filenames with a collection fallback", async () => {
  const response = await handler(request("?event=event-1&download=1"));
  assert.equal(response.headers.get("Content-Disposition"), 'attachment; filename="salsa-social.ics"');
  const collection = await handler(request("?download=1"));
  assert.equal(collection.headers.get("Content-Disposition"), 'attachment; filename="rva-indie-arts.ics"');
  assert.equal(safeDownloadSlug("🪩🎨"), "rva-indie-arts");
  assert.equal(safeDownloadSlug("a".repeat(59) + " b"), "a".repeat(59));
  assert.equal(safeDownloadSlug("A Title\r\n\"; filename=bad"), "a-title-filename-bad");
});

test("HTTP errors avoid caching and raw query length is checked even for ignored fields", async () => {
  const post = await handler(request("", "POST"));
  assertHeaders(post, 405);
  assert.equal(post.headers.get("Allow"), "GET, HEAD");
  assertHeaders(await handler(request("?x=" + "a".repeat(2046))), 200);
  assertHeaders(await handler(request("?x=" + "a".repeat(2047))), 400);
  const tooLong = { method: "HEAD", url: "https://example.net/calendar.ics?x=" + "é".repeat(1024) };
  const head = await handler(tooLong);
  assertHeaders(head, 400);
  assert.equal(await head.text(), "");
  const broken = createHandler({ loadEvents: async () => JSON.parse("{broken") });
  assertHeaders(await broken(request()), 500);
  const badStamp = createHandler({ loadEvents: async () => ({ lastUpdated: "2026-02-30", events: [] }) });
  assertHeaders(await badStamp(request()), 500);
});

test("default export reads bundled site/data/events.json and resolves real UIDs", async () => {
  const bundled = JSON.parse(readFileSync(new URL("../site/data/events.json", import.meta.url), "utf8"));
  const sample = bundled.events.find((event) => typeof event.uid === "string" && event.uid);
  assert.ok(sample, "bundled events.json must include at least one event with a UID");
  const single = await defaultHandler(new Request(
    "https://rva-arts-hub.netlify.app/calendar.ics?event=" + encodeURIComponent(sample.uid),
  ));
  assertHeaders(single, 200);
  const body = await single.text();
  assert.match(body, /^BEGIN:VCALENDAR\r\n/);
  assert.ok(body.replaceAll("\r\n ", "").includes("UID:" + sample.uid));
});

test("unicode tag expansion preserves valid filters and round-trips without widening", async () => {
  const tag101 = "\u0130".repeat(101);
  const parsed = parseQueryState("?tag=" + encodeURIComponent(tag101));
  assert.deepEqual(parsed.tags, [tag101]);
  const built = buildCanonicalQuery({ tags: parsed.tags }, { forIcs: true });
  assert.equal(built.exceedsLimit, false);
  const reparsed = parseQueryState("?" + built.query);
  assert.deepEqual(reparsed.tags, [tag101]);

  const tagged = { ...standard, id: "u1", uid: "u1@rva-arts-hub", tags: [tag101] };
  const untagged = { ...standard, id: "u2", uid: "u2@rva-arts-hub", tags: [], danceStyles: [], eventType: null, level: null };
  assert.equal(matchesTags(tagged, parsed.tags), true);
  assert.equal(matchesTags(untagged, parsed.tags), false);
  const custom = createHandler({ loadEvents: async () => ({ lastUpdated, events: [tagged, untagged] }), now: () => nowMs });
  const res = await custom(request("?" + built.query));
  assertHeaders(res, 200);
  const body = await res.text();
  assert.match(body, /UID:u1@rva-arts-hub/);
  assert.doesNotMatch(body, /UID:u2@rva-arts-hub/);
});

test("oversized venue keys stay well-formed across surrogate boundaries and keep physical venues distinct", async () => {
  const longKeyA = "12345 very long richmond studio avenue north wing " + "a".repeat(100);
  const longKeyB = "12345 very long richmond studio avenue south wing " + "b".repeat(100);
  const surrogateKey = "a".repeat(102) + "\u{10428}" + "b".repeat(25);
  const studioA = { ...standard, id: "sA", uid: "sA@rva-arts-hub", location: "Art Studio", venueKey: longKeyA };
  const studioB = { ...standard, id: "sB", uid: "sB@rva-arts-hub", location: "Art Studio", venueKey: longKeyB };
  const studioC = { ...standard, id: "sC", uid: "sC@rva-arts-hub", location: "Gallery C", venueKey: surrogateKey };
  const paramA = canonicalVenueParam(studioA);
  const paramB = canonicalVenueParam(studioB);
  const paramC = canonicalVenueParam(studioC);
  assert.ok(paramA.length > 0 && paramA.length <= 120);
  assert.ok(paramC.length > 0 && paramC.length <= 120);
  assert.equal(paramC.isWellFormed(), true);
  assert.notEqual(paramA, paramB);
  assert.equal(parseQueryState("?" + buildCanonicalQuery({ venue: paramA }, { forIcs: true }).query).venue, paramA);
  const builtC = buildCanonicalQuery({ venue: paramC }, { forIcs: true });
  assert.equal(builtC.exceedsLimit, false);
  assert.equal(parseQueryState("?" + builtC.query).venue, paramC);

  const matched = filterEvents([studioA, studioB], parseQueryState("?venue=" + encodeURIComponent(paramA)), { nowMs, forIcs: true });
  assert.deepEqual(matched.map((e) => e.id), ["sA"]);
  const custom = createHandler({ loadEvents: async () => ({ lastUpdated, events: [studioA, studioC] }), now: () => nowMs });
  const res = await custom(request("?" + builtC.query));
  assertHeaders(res, 200);
  const body = await res.text();
  assert.match(body, /UID:sC@rva-arts-hub/);
  assert.doesNotMatch(body, /UID:sA@rva-arts-hub/);
});

test("warm handler memoizes successful reads and recovers after a transient load rejection", async () => {
  let attempts = 0;
  const recovering = createHandler({
    loadEvents: async () => {
      attempts += 1;
      if (attempts === 1) throw new Error("transient read failure");
      return { lastUpdated, events: [standard] };
    },
    now: () => nowMs,
  });
  assertHeaders(await recovering(request()), 500);
  const ok1 = await recovering(request());
  assertHeaders(ok1, 200);
  assert.match(await ok1.text(), /UID:event-1@rva-arts-hub/);
  const ok2 = await recovering(request());
  assertHeaders(ok2, 200);
  assert.equal(attempts, 2);
});

test("monthBounds, dateWindow, and midnight-ending windowLastLocalDate exclude next-day bleed", () => {
  assert.deepEqual(monthBounds("2026-12"), ["2026-12-01", "2026-12-31"]);
  assert.deepEqual(monthBounds("2028-02"), ["2028-02-01", "2028-02-29"]);
  assert.equal(monthBounds("2026-13"), null);
  assert.equal(monthBounds("bad"), null);
  assert.deepEqual(dateWindow("tonight", "2026-12-15"), ["2026-12-15", "2026-12-15"]);
  assert.deepEqual(dateWindow("weekend", "2026-12-15"), ["2026-12-18", "2026-12-20"]);

  const friMidnight = { ...standard, id: "fri-mid", uid: "fri-mid@rva-arts-hub", date: "2026-12-18", startTime: "20:30", endTime: "00:00" };
  const satMidnight = { ...standard, id: "sat-mid", uid: "sat-mid@rva-arts-hub", date: "2026-12-19", startTime: "20:30", endTime: "00:00" };
  const friPastMidnight = { ...standard, id: "fri-1am", uid: "fri-1am@rva-arts-hub", date: "2026-12-18", startTime: "21:00", endTime: "01:00" };
  assert.equal(windowLastLocalDate(resolveEffectiveWindow(friMidnight)), "2026-12-18");
  assert.equal(windowLastLocalDate(resolveEffectiveWindow(friPastMidnight)), "2026-12-19");

  const satOnly = filterEvents([friMidnight, satMidnight, friPastMidnight], parseQueryState(""), {
    nowMs, dateRange: ["2026-12-19", "2026-12-19"],
  });
  assert.deepEqual(satOnly.map((e) => e.id), ["sat-mid", "fri-1am"]);
});

test("saved keys survive tentative <-> confirmed transitions and compose with archive filters", () => {
  const tent = { ...standard, id: "stable-1", uid: undefined, status: "tentative", tentative: true };
  const conf = { ...standard, id: "stable-1", uid: "stable-1@rva-arts-hub", status: "confirmed" };
  const uidOnly = { ...standard, id: undefined, uid: "only-uid@rva-arts-hub" };
  assert.equal(savedKey(conf), "stable-1");
  assert.equal(savedKey(tent), "stable-1");
  assert.equal(savedKey(uidOnly), "only-uid@rva-arts-hub");

  // Save while confirmed -> stays saved if it reverts to tentative (uid dropped).
  const saved = new Set();
  assert.equal(toggleSavedKey(conf, saved), true);
  assert.equal(isEventSaved(conf, saved), true);
  assert.equal(isEventSaved(tent, saved), true);
  assert.equal(toggleSavedKey(tent, saved), false);
  assert.equal(isEventSaved(conf, saved), false);

  // Save while tentative -> stays saved when promoted to confirmed.
  assert.equal(toggleSavedKey(tent, saved), true);
  assert.equal(isEventSaved(conf, saved), true);

  // Legacy saved UID still matches confirmed and unsaves cleanly.
  const legacySaved = new Set(["stable-1@rva-arts-hub"]);
  assert.equal(isEventSaved(conf, legacySaved), true);
  assert.equal(toggleSavedKey(conf, legacySaved), false);
  assert.equal(legacySaved.size, 0);

  // Archive merge + includeEnded + dateRange + savedIds.
  const pastShow = { ...standard, id: "past-1", uid: "past-1@rva-arts-hub", date: "2026-11-10" };
  const activeCopy = { ...standard, id: "dup-1", uid: "dup-1@rva-arts-hub", title: "Live Copy", date: "2026-12-20" };
  const staleArchiveCopy = { ...standard, id: "dup-1", uid: undefined, title: "Old Tentative", date: "2026-12-20" };
  const merged = mergeArchiveEvents([activeCopy], [pastShow, staleArchiveCopy]);
  assert.deepEqual(merged.map((e) => e.title), ["Salsa, Social!", "Live Copy"]);

  const novSaved = new Set(["past-1", "dup-1"]);
  assert.deepEqual(
    filterEvents(merged, parseQueryState(""), {
      nowMs, includeEnded: true, dateRange: ["2026-11-01", "2026-11-30"], savedIds: novSaved,
    }).map((e) => e.id),
    ["past-1"],
  );
  // forIcs always ignores includeEnded and dateRange.
  assert.deepEqual(
    filterEvents(merged, parseQueryState(""), {
      nowMs, forIcs: true, includeEnded: true, dateRange: ["2026-11-01", "2026-11-30"],
    }).map((e) => e.id),
    ["dup-1"],
  );
});

test("site/ics-render.mjs shares renderer, validates timestamps, and supports custom calendarName", () => {
  assert.equal(siteRenderCalendarIcs, renderCalendarIcs);
  assert.equal(siteIsValidIcsTimestamp, isValidIcsTimestamp);
  assert.equal(isValidIcsTimestamp("2026-12-15T04:26:27Z"), true);
  assert.equal(isValidIcsTimestamp("2026-02-30"), false);
  assert.equal(isValidIcsTimestamp(""), false);
  assert.equal(isValidIcsTimestamp(null), false);

  const icsA = siteRenderCalendarIcs([standard], {
    lastUpdated,
    calendarName: "RVA Indie Arts — Saved Events",
  });
  const icsB = siteRenderCalendarIcs([standard], {
    lastUpdated,
    calendarName: "RVA Indie Arts — Saved Events",
  });
  assert.equal(icsA, icsB);
  assert.match(icsA, /X-WR-CALNAME:RVA Indie Arts — Saved Events\r\n/);
  assert.match(icsA, /DTSTAMP:20261214T120000Z\r\n/);
});

test("resolveEffectiveWindow handles 9999-12-31 safely and toggleSavedKey enforces maxSize cap", () => {
  assert.equal(resolveEffectiveWindow({ ...standard, date: "9999-12-31", startTime: null, endTime: null }), null);

  const full = new Set(Array.from({ length: 500 }, (_, i) => `k-${i}`));
  const extra = { ...standard, id: "extra-501", uid: "extra-501@rva-arts-hub" };
  assert.equal(toggleSavedKey(extra, full, { maxSize: 500 }), null);
  assert.equal(full.size, 500);
  assert.equal(isEventSaved(extra, full), false);
  // Removing an existing saved item still works when at capacity.
  assert.equal(toggleSavedKey({ id: "k-0" }, full, { maxSize: 500 }), false);
  assert.equal(full.size, 499);
});
