"""Venue and producer newsletters (``.eml`` files or Fastmail JMAP) -> review queue.

The mail is untrusted data and may be private: links are never followed, JMAP is
read-only and always filtered, and only a locally configured model sees the text.
"""

from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import json
import re
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from ..cache import format_utc, parse_timestamp, read_json
from ..drivers.biolink import EVENT_HOSTS
from ..drivers.feed_json import _cost
from ..schema import NY, clean_text, extract_host, host_allowed, is_safe_http_url
from .flyer_ocr import (
    MAX_MODEL_EVENTS, ExtractionError, MlxClient, ModelUnavailable, cap_events, model_candidate,
    parse_model_events, strict_opener,
)
from .queue import (
    InboxQueue, QueueError, clean_url, file_lock, infer_year, private_dir, read_regular_file,
    write_private_json,
)

MAX_MESSAGE_BYTES = 2 * 1024 * 1024
MAX_JMAP_RESPONSE_BYTES = 20 * 1024 * 1024
MAX_EVENTS_PER_MESSAGE = MAX_MODEL_EVENTS
MAX_MODEL_CHARS = 12000
MAX_MESSAGES_PER_RUN = 500
QUERY_PAGE = 50
BODY_BATCH = 4
SESSION_URL = "https://api.fastmail.com/jmap/session"
_MAIL = "urn:ietf:params:jmap:mail"
_USING = ["urn:ietf:params:jmap:core", _MAIL]


@dataclass(frozen=True)
class NewsletterMessage:
    message_id: str
    subject: str
    sender: str
    date: datetime
    text: str
    links: tuple = ()


# ── Text ────────────────────────────────────────────────────────────────────

class _Text(HTMLParser):
    _BLOCKS = frozenset(
        {"br", "p", "div", "li", "tr", "table", "h1", "h2", "h3", "h4", "h5", "h6", "hr"})
    _SKIP = frozenset({"script", "style", "title"})
    _HEAD_TAGS = frozenset(
        {"head", "title", "meta", "link", "style", "script", "base", "noscript", "template"})

    def __init__(self):
        super().__init__()
        self.parts: list = []
        self.links: list = []
        self._hidden = 0
        self._in_head = False
        self._href = ""

    def handle_starttag(self, tag, attrs):
        # ``</head>`` is optional, so any body tag also ends the head.
        if tag == "head" or tag not in self._HEAD_TAGS:
            self._in_head = tag == "head"
        if tag in self._SKIP:
            self._hidden += 1
        elif tag in self._BLOCKS:
            self.parts.append("\n")
        elif tag == "a":
            self._href = clean_url(dict(attrs).get("href") or "")

    def handle_endtag(self, tag):
        if tag == "head":
            self._in_head = False
        if tag in self._SKIP:
            self._hidden = max(0, self._hidden - 1)
        elif tag in self._BLOCKS:
            self.parts.append("\n")
        elif tag == "a" and self._href:
            self.links.append(self._href)
            self.parts.append(f" <{self._href}> ")
            self._href = ""

    def handle_data(self, data):
        if not (self._hidden or self._in_head):
            self.parts.append(data.replace("\n", " "))


def html_to_text(html: str) -> tuple[str, list]:
    """Readable lines, with each anchor's URL inline as ``<url>``."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = (re.sub(r"[^\S\n]+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line), parser.links


_URL = re.compile(r"<?(https?://[^\s<>\"']+)>?")


def _message(message_id, subject, sender, moment, body, is_html, now_utc) -> NewsletterMessage:
    if not 2000 <= moment.year <= 2100:  # later date arithmetic overflows at the extremes
        moment = now_utc
    if is_html:
        text, links = html_to_text(body)
    else:
        text = body
        links = [clean_url(match[1].rstrip(".,)")) for match in _URL.finditer(body)]
    return NewsletterMessage(
        message_id, clean_text(subject or "").strip(), sender or "", moment, clean_text(text),
        tuple(dict.fromkeys(link for link in links if link)))


def parse_eml(raw: bytes, now_utc: datetime) -> NewsletterMessage:
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ValueError("message is over the size cap")
    parsed = email.message_from_bytes(raw, policy=email.policy.default)
    body = parsed.get_body(preferencelist=("html", "plain"))
    if body is None:
        raise ValueError("message has no text body")
    try:
        moment = email.utils.parsedate_to_datetime(str(parsed["Date"]))
    except (TypeError, ValueError, OverflowError):
        moment = now_utc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    message_id = str(parsed["Message-ID"] or "").strip() or hashlib.sha256(raw).hexdigest()
    return _message(message_id, str(parsed["Subject"] or ""), str(parsed["From"] or ""), moment,
                    body.get_content(), body.get_content_subtype() == "html", now_utc)


def read_eml_dir(path, now_utc: datetime) -> tuple[list, list]:
    """Return ``(messages, errors)`` for the ``.eml`` files in a folder."""
    messages, errors = [], []
    for item in sorted(Path(path).iterdir()):
        if item.suffix.lower() != ".eml":
            continue
        try:
            messages.append(parse_eml(read_regular_file(item, MAX_MESSAGE_BYTES), now_utc))
        except (OSError, ValueError, LookupError, OverflowError) as exc:
            errors.append(f"{item.name}: {exc}")
    return messages, errors


# ── Fastmail JMAP (read-only) ───────────────────────────────────────────────

class JmapError(RuntimeError):
    pass


def _fastmail_url(url) -> str:
    parts = urlsplit(url) if is_safe_http_url(url) else None
    if not (parts and parts.scheme == "https" and parts.hostname == "api.fastmail.com"
            and parts.port in (None, 443) and parts.username is None):
        raise JmapError(f"refusing to send the API token to {url!r}")
    return url


class JmapClient:
    def __init__(self, token: str, opener=None):
        if not token:
            raise JmapError("FASTMAIL_API_TOKEN is not set")
        self._token = token
        self.opener = opener or strict_opener()

    def _json(self, url: str, payload: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(_fastmail_url(url), data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=60) as response:
                raw = response.read(MAX_JMAP_RESPONSE_BYTES + 1)
            if len(raw) > MAX_JMAP_RESPONSE_BYTES:
                raise JmapError("JMAP response is over the size cap")
            return json.loads(raw)
        except (OSError, ValueError) as exc:
            raise JmapError(f"JMAP request failed: {exc}") from exc

    def _call(self, api_url: str, calls: list) -> dict:
        reply = self._json(api_url, {"using": _USING, "methodCalls": calls})
        results = {}
        for name, arguments, call_id in reply.get("methodResponses", []):
            if name == "error":
                raise JmapError(f"JMAP {call_id}: {arguments.get('type')}")
            results[call_id] = arguments
        return results

    def messages(self, now_utc: datetime, *, mailbox: str = "", to: str = "",
                 since_days: int = 30, skip=None, limit: int = MAX_MESSAGES_PER_RUN) -> list:
        """Messages in ``mailbox`` and/or sent to ``to``, newest first.

        Every page of the query is listed; bodies are fetched only for message
        ids that ``skip`` does not claim.
        """
        if not (mailbox or to):
            raise JmapError("refusing to read all mail: give a mailbox or an alias")
        session = self._json(SESSION_URL)
        try:
            api_url, account = session["apiUrl"], session["primaryAccounts"][_MAIL]
        except (KeyError, TypeError) as exc:
            raise JmapError("unexpected JMAP session document") from exc
        conditions = [{"after": format_utc(now_utc - timedelta(days=since_days))}]
        if to:
            conditions.append({"to": to})
        if mailbox:
            found = self._call(api_url, [
                ["Mailbox/get", {"accountId": account, "ids": None,
                                 "properties": ["id", "name"]}, "mailboxes"]])
            ids = [box["id"] for box in found["mailboxes"]["list"]
                   if box["name"].lower() == mailbox.lower()]
            if len(ids) != 1:
                raise JmapError(f"{len(ids)} mailboxes are named {mailbox!r}")
            conditions.append({"inMailbox": ids[0]})
        wanted = self._unseen_ids(
            api_url, account, {"operator": "AND", "conditions": conditions}, skip, limit)
        messages = []
        for start in range(0, len(wanted), BODY_BATCH):
            batch = wanted[start:start + BODY_BATCH]
            results = self._call(api_url, [["Email/get", {
                "accountId": account,
                "ids": batch,
                "properties": ["id", "messageId", "subject", "from", "receivedAt",
                               "htmlBody", "textBody", "bodyValues"],
                "fetchHTMLBodyValues": True,
                "fetchTextBodyValues": True,
                "maxBodyValueBytes": MAX_MESSAGE_BYTES,
            }, "get"]])
            messages.extend(_from_jmap(item, now_utc) for item in results["get"]["list"])
        return messages

    def _unseen_ids(self, api_url: str, account: str, query: dict, skip, limit: int) -> list:
        listed, wanted = set(), []
        while len(wanted) < limit:
            results = self._call(api_url, [
                ["Email/query", {
                    "accountId": account,
                    "filter": query,
                    "sort": [{"property": "receivedAt", "isAscending": False}],
                    "position": len(listed),
                    "limit": QUERY_PAGE,
                }, "query"],
                ["Email/get", {
                    "accountId": account,
                    "#ids": {"resultOf": "query", "name": "Email/query", "path": "/ids"},
                    "properties": ["id", "messageId"],
                }, "get"],
            ])
            page = [key for key in results["query"]["ids"] if key not in listed]
            if not page:
                break
            listed.update(page)
            message_ids = {item["id"]: _jmap_message_id(item) for item in results["get"]["list"]}
            wanted.extend(
                key for key in page
                if key in message_ids and not (skip and skip(message_ids[key])))
        return wanted[:limit]


def _jmap_message_id(item: dict) -> str:
    return (item.get("messageId") or [item.get("id", "")])[0]


def _from_jmap(item: dict, now_utc: datetime) -> NewsletterMessage:
    values = item.get("bodyValues") or {}
    parts = item.get("htmlBody") or item.get("textBody") or []
    is_html = any(part.get("type") == "text/html" for part in parts)
    body = "\n".join(values.get(part.get("partId"), {}).get("value", "") for part in parts)
    sender = (item.get("from") or [{}])[0].get("email", "")
    return _message(_jmap_message_id(item), item.get("subject"), sender,
                    parse_timestamp(item.get("receivedAt")) or now_utc, body, is_html, now_utc)


# ── Deterministic extraction ────────────────────────────────────────────────

_WEEKDAY = r"(?:mon|tues?|wed(?:nes)?|thur?s?|fri|sat(?:ur)?|sun)(?:day)?\b\.?"
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DATE = re.compile(
    rf"\b(?:(?P<weekday>{_WEEKDAY}),?\s+)?"
    r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?\s+"
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?(?![\d:])(?:,?\s+(?P<year>20\d\d))?",
    re.IGNORECASE)
_NUMERIC_DATE = re.compile(
    rf"\b(?P<weekday>{_WEEKDAY}),?\s+(?P<month>\d{{1,2}})/(?P<day>\d{{1,2}})"
    r"(?:/(?P<year>(?:20)?\d\d))?(?![\d/])",
    re.IGNORECASE)
# A date and any second day ("8-10", "8 & 9"), removed before times are read.
_DATE_TEXT = tuple(
    re.compile(
        pattern.pattern
        + r"(?:(?:[-–]|\s*(?:&|and)\s*)\d{1,2}(?:st|nd|rd|th)?(?!\d|:|\s*[ap]\.?m))?",
        re.IGNORECASE)
    for pattern in (_DATE, _NUMERIC_DATE))
_TIME = re.compile(
    r"(?<![\w$/:.])(?P<hour>1[0-2]|0?[1-9])(?::(?P<minute>[0-5]\d))?"
    r"(?:(?:\s*(?P<first>[ap])\.?m\.?)?\s*(?:-|–|—|\bto\b|\btill?\b|\buntil\b)\s*"
    r"(?P<hour2>1[0-2]|0?[1-9])(?::(?P<minute2>[0-5]\d))?)?"
    r"\s*(?P<half>[ap])\.?m\b\.?",
    re.IGNORECASE)
_LABEL = re.compile(r"^(?:where|venue|location)\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_AT = re.compile(
    r"(?:\b[Aa]t|@)\s+((?:[Tt]he\s+)?[A-Z][\w'’&.-]*(?:[ ](?:[A-Z0-9&][\w'’&.-]*|of|the|and))*)")
_ADDRESS = re.compile(
    r"\b\d{1,5} (?:[NSEW]\.? )?(?:[A-Z0-9][\w'.]* ){1,4}?"
    r"(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Boulevard|Dr|Drive|Ln|Lane|Way|Pike|Turnpike|Pl|Ct)\b\.?"
    r"(?:,? (?:Ste|Suite) \w+)?(?:, (?:Richmond|Henrico|Midlothian|Ashland|Petersburg))?"
    r"(?:,? (?:VA|Virginia))?(?: \d{5})?")
_NOT_A_TITLE = re.compile(
    r"^(?:where|when|venue|location|tickets?|rsvp|doors|buy|get|more|unsubscribe)\b", re.IGNORECASE)


def _date_match(line: str):
    return _DATE.search(line) or _NUMERIC_DATE.search(line)


def _resolve(match, anchor: date) -> tuple[str, list]:
    month = match["month"]
    number = int(month) if month.isdigit() else _MONTHS.index(month[:3].lower()) + 1
    printed = (match["weekday"] or "")[:3].lower()
    weekday = ("mon", "tue", "wed", "thu", "fri", "sat", "sun").index(printed) if printed else None
    warnings = []
    try:
        if match["year"]:
            day = date(int(match["year"]) % 100 + 2000, number, int(match["day"]))
            matches = weekday is None or day.weekday() == weekday
        else:
            day, matches = infer_year(number, int(match["day"]), anchor, weekday)
            if weekday is None:
                warnings.append("year inferred")
    except (ValueError, OverflowError):
        return "", []
    if not matches:
        warnings.append("printed weekday does not match the date")
    return day.isoformat(), warnings


def _clock(hour: str, minute: str | None, half: str) -> str:
    return f"{int(hour) % 12 + (12 if half.lower() == 'p' else 0):02d}:{minute or '00'}"


def _times(text: str) -> tuple[str | None, str | None]:
    """The show time when doors and show are both printed."""
    matches = list(_TIME.finditer(text))
    if not matches:
        return None, None

    def before(match):
        return text[max(0, match.start() - 12):match.start()].lower()

    chosen = next((m for m in matches if "show" in before(m) or "start" in before(m)), None)
    chosen = chosen or next((m for m in matches if "doors" not in before(m)), matches[0])
    half = chosen["half"].lower()
    if not chosen["hour2"]:
        return _clock(chosen["hour"], chosen["minute"], half), None
    start = _clock(chosen["hour"], chosen["minute"], chosen["first"] or half)
    end = _clock(chosen["hour2"], chosen["minute2"], half)
    if not chosen["first"] and start > end:
        start = _clock(chosen["hour"], chosen["minute"], "a" if half == "p" else "p")
    return start, end


def _inline_title(line: str) -> str:
    text = _URL.sub(" ", line)
    for pattern in (_DATE, _NUMERIC_DATE, _ADDRESS, _TIME, _AT):
        text = pattern.sub(" ", text)
    text = re.sub(r"\b(?:doors|show|from|on)\b|\$\d+(?:\.\d\d)?", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" -–—|:,.!@•")
    words = re.findall(r"[A-Za-z]{2,}", text)
    return text if len(words) >= 2 and not _NOT_A_TITLE.match(text) else ""


def _title_above(lines: list, index: int, floor: int) -> tuple[str, int]:
    for above in range(index - 1, max(floor, index - 3), -1):
        text = _URL.sub(" ", lines[above]).strip(" -–—|:,.•")
        if len(text) >= 4 and not _NOT_A_TITLE.match(text) and not _TIME.search(text):
            return text, above
    return "", index


def _event_link(url) -> str:
    """A ticketing URL, or ``""``; other mail links can identify the subscriber."""
    url = clean_url(url)
    return url if url and host_allowed(extract_host(url), EVENT_HOSTS) else ""


def extract_events(message: NewsletterMessage) -> list:
    """Return ``[(candidate, warnings), ...]``, one per dated block in the message."""
    lines = [line for line in message.text.split("\n") if line.strip()]
    anchor = message.date.astimezone(NY).date()
    dated = [index for index, line in enumerate(lines) if _date_match(line)]
    heads, floor = [], -1
    for index in dated:
        title, start = _inline_title(lines[index]), index
        if not title:
            title, start = _title_above(lines, index, floor)
        heads.append((start, index, title or message.subject))
        floor = index

    found = []
    for position, (start, index, title) in enumerate(heads):
        following = heads[position + 1][0] if position + 1 < len(heads) else len(lines)
        raw = "\n".join(lines[start:min(following, index + 8)])
        block = _URL.sub(" ", raw)
        day, warnings = _resolve(_date_match(lines[index]), anchor)
        timed = block
        for pattern in _DATE_TEXT:
            timed = pattern.sub(" | ", timed)
        start_time, end_time = _times(timed)
        label = _LABEL.search(block)
        venue = label or _AT.search(block)
        address = _ADDRESS.search(block)
        url = next(
            (link for match in _URL.finditer(raw)
             if (link := _event_link(match[1].rstrip(".,)")))), "")
        location = venue[1].strip(" .,-") if venue else ""
        if not (day and (start_time or url or location)):
            continue
        cost, cost_value = _cost("", block)
        found.append(({
            "title": title,
            "date": day,
            "startTime": start_time,
            "endTime": end_time,
            "location": location,
            "address": address[0] if address else "",
            "cost": cost,
            "costValue": cost_value,
            "url": url,
            "description": " ".join(block.split())[:500],
        }, warnings))
    return found


def extract_with_model(message: NewsletterMessage, client: MlxClient) -> list:
    anchor = message.date.astimezone(NY).date()
    answer = client.chat(
        f"This newsletter was sent {anchor.isoformat()}. Extract the events.\n"
        f"Subject: {message.subject}\n---\n{message.text[:MAX_MODEL_CHARS]}")
    found = []
    for item in parse_model_events(answer):
        candidate, warnings = model_candidate(item, anchor)
        url = _event_link(candidate.get("url"))
        candidate["url"] = url if url in message.links else ""
        found.append((candidate, warnings))
    return found


# ── Ingest ──────────────────────────────────────────────────────────────────

def message_key(message_id: str) -> str:
    return hashlib.sha256(message_id.encode("utf-8", "replace")).hexdigest()


def processed_keys(state_path) -> set:
    return set((read_json(state_path) or {}).get("processed", []))


def _record_processed(state_path, key: str) -> None:
    """Add one key to the state on disk, keeping what other runs have written.

    Keys are never evicted: forgetting one would let old mail use up a later run.
    """
    state_path = Path(state_path)
    with file_lock(private_dir(state_path.parent) / f"{state_path.name}.lock"):
        keys = (read_json(state_path) or {}).get("processed", [])
        if key not in keys:
            write_private_json(state_path, {"processed": [*keys, key]})


def _stage(queue: InboxQueue, candidate: dict, **source) -> dict:
    """Queue one candidate; data that cannot be stored must not stop the other messages."""
    try:
        return queue.stage(candidate, **source)
    except QueueError:
        raise
    except (ValueError, OverflowError) as exc:
        return {"status": "invalid", "reason": str(exc), "title": candidate.get("title", "")}


def ingest_messages(messages: list, queue: InboxQueue, *, state_path, scene: str = "",
                    client: MlxClient | None = None, dry_run: bool = False) -> list:
    """Stage events from unseen messages; return one report per new message."""
    seen = processed_keys(state_path)
    reports = []
    for message in messages:
        key = message_key(message.message_id)
        if key in seen:
            continue
        found, model_error, source_type, cut = [], "", "newsletter-model", ""
        if client:
            try:
                found = extract_with_model(message, client)
                unread = len(message.text) - MAX_MODEL_CHARS
                if unread > 0:
                    cut = f"{unread} characters were not read by the model"
            except (ModelUnavailable, ExtractionError) as exc:
                model_error = str(exc)
        if not found:
            found, source_type = extract_events(message), "newsletter"
        found, capped = cap_events(found)
        warning = "; ".join(part for part in (cut, capped) if part)
        results = [
            _stage(
                queue, {**candidate, "scene": scene or candidate.get("scene", "")},
                source_type=source_type, source_ref=f"{message.sender}: {message.subject}",
                warnings=warnings, dry_run=dry_run)
            for candidate, warnings in found
        ]
        report = {"subject": message.subject, "results": results, "error": model_error}
        if warning:
            report["warning"] = warning
        reports.append(report)
        if not (dry_run or model_error):
            seen.add(key)
            _record_processed(state_path, key)
    return reports
