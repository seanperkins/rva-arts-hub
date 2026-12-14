"""Deterministic, injection-safe RSS 2.0 generation."""

from __future__ import annotations

import html
import re
from email.utils import format_datetime
from xml.sax.saxutils import escape as xml_escape, quoteattr

from .ics import required_timestamp
from .schema import is_safe_http_url, resolve_effective_window

_XML_ILLEGAL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


def _clean(value) -> str:
    return _XML_ILLEGAL_RE.sub("", str(value))


def _xml(value) -> str:
    return xml_escape(_clean(value))


def _clock(value: str) -> str:
    hour, minute = (int(part) for part in value.split(":"))
    suffix = "pm" if hour >= 12 else "am"
    return f"{hour % 12 or 12}{f':{minute:02d}' if minute else ''}{suffix}"


def _description(event: dict) -> str:
    def paragraph(label, value):
        text = html.escape(_clean(value), quote=True)
        return f"<p><strong>{label}:</strong> {text}</p>" if label else f"<p>{text}</p>"

    day = resolve_effective_window(event)[0]
    when = f"{day:%A, %B} {day.day}, {day.year}"
    if event.get("startTime"):
        when += f" · {_clock(event['startTime'])}"
        if event.get("endTime"):
            when += f" – {_clock(event['endTime'])}"

    parts = []
    if event.get("status") == "projected":
        parts.append("<p><em>[Projected from recurring schedule — confirm with venue.]</em></p>")
    parts.append(paragraph("When", when))
    where = ", ".join(str(p) for p in (event.get("location"), event.get("address")) if p)
    if where:
        parts.append(paragraph("Where", where))
    what = [str(event["eventType"]).title()] if event.get("eventType") else []
    styles = event.get("danceStyles")
    if isinstance(styles, list) and styles:
        what.append(", ".join(str(s).replace("-", " ").title() for s in styles))
    if event.get("level") and event["level"] != "all-levels":
        what.append(str(event["level"]).title())
    if what:
        parts.append(paragraph("What", " • ".join(what)))
    if event.get("cost"):
        parts.append(paragraph("Cost", event["cost"]))
    if event.get("description"):
        parts.append(paragraph(None, event["description"]))
    return "".join(parts).replace("]]>", "]]]]><![CDATA[>")


def _item(event: dict, uid: str, site_url: str) -> str:
    title = event.get("title") or "Untitled event"
    if event.get("status") == "cancelled":
        title = f"[CANCELLED] {title}"
    link = event["url"] if is_safe_http_url(event.get("url")) else site_url
    published = resolve_effective_window(event)[2]
    styles = event.get("danceStyles") if isinstance(event.get("danceStyles"), list) else []
    tags = event.get("tags") if isinstance(event.get("tags"), list) else []
    categories = [*styles, *tags]
    if event.get("eventType"):
        categories.append(event["eventType"])
    return (
        "  <item>\n"
        f"    <title>{_xml(title)}</title>\n"
        f"    <link>{_xml(link)}</link>\n"
        f'    <guid isPermaLink="false">{_xml(uid)}</guid>\n'
        f"    <pubDate>{format_datetime(published)}</pubDate>\n"
        f"    <description><![CDATA[{_description(event)}]]></description>\n"
        + "".join(f"    <category>{_xml(c)}</category>\n" for c in categories)
        + "  </item>\n"
    )


def render_rss(items: list, *, title: str, site_url: str, feed_url: str, description: str,
               last_updated: str) -> str:
    """Render ``(event, uid)`` pairs from ``assign_canonical_uids``."""
    built = format_datetime(required_timestamp(last_updated))
    body = "".join(
        _item(event, uid, site_url)
        for event, uid in sorted(
            items, key=lambda i: (i[0]["date"], i[0].get("startTime") or "", i[1])))
    return (
        '<?xml version="1.0" encoding="UTF-8" ?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
        "<channel>\n"
        f"  <title>{_xml(title)}</title>\n"
        f"  <link>{_xml(site_url)}</link>\n"
        f"  <description>{_xml(description)}</description>\n"
        f'  <atom:link href={quoteattr(_clean(feed_url))} rel="self" type="application/rss+xml" />\n'
        "  <language>en-us</language>\n"
        f"  <lastBuildDate>{built}</lastBuildDate>\n"
        f"{body}"
        "</channel>\n"
        "</rss>\n"
    )
