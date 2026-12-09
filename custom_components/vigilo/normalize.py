"""Turn Vigilo API objects into the plain shapes the actions and events hand out.

Field names follow Home Assistant style (snake_case). Attachment links are the live, signed
download URLs from the API answer just fetched; `url_expires` says when they stop working.
Parse defensively: every field may be missing or null.
"""

from __future__ import annotations

from datetime import datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlsplit

from homeassistant.util import dt as dt_util


def parse_time(value: Any) -> datetime | None:
    """An ISO-8601 string as an aware datetime (UTC when no offset is given)."""
    if not isinstance(value, str) or not value:
        return None
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt_util.UTC)


def _iso(value: Any) -> str | None:
    parsed = parse_time(value)
    return parsed.isoformat() if parsed else None


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(value: Any) -> str | None:
    """Plain text from the HTML Vigilo uses in posts and plans."""
    if not isinstance(value, str) or not value:
        return None
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    text = "\n".join(lines)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip() or None


def person_name(person: Any) -> str | None:
    """'First Last' of a sender, author or employee object."""
    if not isinstance(person, dict):
        return None
    name = " ".join(p for p in (person.get("firstName"), person.get("lastName")) if isinstance(p, str) and p)
    return name or None


def attachment(item: Any) -> dict[str, Any] | None:
    """One attachment with its live download link."""
    if not isinstance(item, dict) or not isinstance(item.get("url"), str):
        return None
    expires = None
    query = parse_qs(urlsplit(item["url"]).query)
    if query.get("se"):
        expires = _iso(query["se"][0])
    return {
        "id": item.get("id") or item.get("attachmentId"),
        "name": item.get("name"),
        "mime_type": item.get("mimeType"),
        "description": item.get("description"),
        "url": item["url"],
        "url_expires": expires,
    }


def attachments(items: Any) -> list[dict[str, Any]]:
    """All attachments in a list, in the API's order (or by `sequence` when given)."""
    if not isinstance(items, list):
        return []
    ordered = sorted(
        (i for i in items if isinstance(i, dict)),
        key=lambda i: i.get("sequence") if isinstance(i.get("sequence"), int) else 0,
    )
    return [a for a in (attachment(i) for i in ordered) if a]


def message(item: dict[str, Any]) -> dict[str, Any]:
    """One message in a thread."""
    sender = item.get("sender")
    return {
        "id": item.get("id"),
        "time": _iso(item.get("timeCreated")),
        "sender": person_name(sender),
        "sender_type": sender.get("communicatorType") if isinstance(sender, dict) else None,
        "is_seen": item.get("isSeen"),
        "is_deleted": bool(item.get("isDeleted")),
        "body": item.get("body"),
        "attachments": attachments(item.get("attachments")),
    }


def thread_summary(item: dict[str, Any]) -> dict[str, Any]:
    """A thread from the thread list: title, last message, no attachment links."""
    last = item.get("lastMessage") if isinstance(item.get("lastMessage"), dict) else {}
    unit = item.get("organizationalUnit") if isinstance(item.get("organizationalUnit"), dict) else {}
    return {
        "thread_uid": item.get("threadUid"),
        "title": item.get("title"),
        "is_seen": item.get("isSeen"),
        "has_attachment": bool(item.get("hasAttachment")),
        "organizational_unit": unit.get("name"),
        "last_message_id": last.get("id"),
        "last_message_time": _iso(last.get("timeCreated")),
        "last_message_sender": person_name(last.get("sender")),
        "last_message_sender_type": (last.get("sender") or {}).get("communicatorType")
        if isinstance(last.get("sender"), dict)
        else None,
    }


def thread(summary: dict[str, Any], detail: dict[str, Any] | None) -> dict[str, Any]:
    """A thread with all fetched messages (oldest first) and their attachment links."""
    out = thread_summary(summary)
    if detail is None:
        out["messages"] = None
        return out
    out["is_group_thread"] = detail.get("isGroupMessageThread")
    out["is_reply_disabled"] = detail.get("isReplyDisabled")
    out["created_at"] = _iso(detail.get("createdAt"))
    out["started_by"] = person_name(detail.get("messageThreadStarter"))
    messages = [message(m) for m in detail.get("messages") or [] if isinstance(m, dict)]
    out["messages"] = sorted(messages, key=lambda m: m["time"] or "")
    return out


def _plan_part(kind: str, item: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": kind,
        "number": item.get("number"),
        "title": item.get("title"),
        "short_text": item.get("shortText"),
        "description": item.get("description"),
        "description_text": html_to_text(item.get("description")),
        "attachments": attachments(item.get("attachments")),
    }


NEWS_TYPES = {
    "post": "post",
    "pedagogicalPlan": "pedagogical_plan",
    "routine": "routine",
    "checkIn": "check_in",
    "checkOut": "check_out",
}


def news_type(item: dict[str, Any]) -> str:
    """The news item type in snake_case; unknown types pass through as `other`."""
    return NEWS_TYPES.get(item.get("type") or "", "other")


def news_item(item: dict[str, Any]) -> dict[str, Any]:
    """One news feed item. Posts and plans carry their full text and attachments."""
    kind = news_type(item)
    out: dict[str, Any] = {
        "id": item.get("id"),
        "type": kind,
        "api_type": item.get("type"),
        "title": item.get("title"),
        "posted": _iso(item.get("postedTime")),
        "posted_by": person_name(item.get("postedBy")),
        "is_seen": item.get("isSeen"),
        "text": item.get("text"),
        "text_plain": html_to_text(item.get("text")),
        "attachments": attachments(item.get("attachments")),
    }
    if kind == "pedagogical_plan" or any(item.get(k) for k in ("activityCards", "frameworkPlans", "yearPlans")):
        out["start_date"] = item.get("startDate")
        out["end_date"] = item.get("endDate")
        parts = []
        for key, part_kind in (("activityCards", "activity"), ("frameworkPlans", "framework"), ("yearPlans", "year")):
            parts += [_plan_part(part_kind, p) for p in item.get(key) or [] if isinstance(p, dict)]
        out["plan_parts"] = parts
        out["custom_fields"] = [
            {"title": f.get("title"), "text": f.get("text"), "text_plain": html_to_text(f.get("text"))}
            for f in item.get("customFields") or []
            if isinstance(f, dict)
        ]
    if kind == "routine":
        routine_type = item.get("routineType") if isinstance(item.get("routineType"), dict) else {}
        out["routine_type"] = routine_type.get("routineTypeKey")
        out["routine_title"] = routine_type.get("title")
        out["start_time"] = _iso(item.get("startTime"))
        out["end_time"] = _iso(item.get("endTime"))
    return out
