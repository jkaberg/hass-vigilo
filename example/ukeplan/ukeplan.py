"""Weekly homework from Vigilo's "Ukeplan" PDF, one sensor per child (pyscript).

Every Monday at 12:00 this asks the Vigilo integration for each child's newest message threads, picks the newest
thread whose title starts with "Ukeplan", downloads its PDF and parses it with
ukeplan_parser.py. The result goes to sensor.ukeplan_<name>: the state is the week
number, the attributes hold the week's goals and homework (the parser also reads the
timetable and day notes; they are left out on purpose). Also callable as the action
pyscript.ukeplan_refresh. At startup the sensors come back from the last saved result,
without contacting Vigilo.

Setup: see README.md in this folder.
"""

import importlib
import os
import sys
from datetime import datetime

from homeassistant.helpers import entity_registry as er

LIB = "/config/pyscript/ukeplan_lib"
if LIB not in sys.path:
    sys.path.insert(0, LIB)
import ukeplan_parser  # noqa: E402  plain Python, run in an executor below

PARSER_FILE = os.path.join(LIB, "ukeplan_parser.py")
CACHE_FILE = os.path.join(LIB, "ukeplan_cache.json")  # last result, for restarts
_parser_mtime = None

# name -> any entity of the child's Vigilo device (the calendar is simplest).
# The name becomes sensor.ukeplan_<name>. Add a line per child.
CHILDREN = {
    "testbarn": "calendar.vigilo_testbarn",
    "provebarn": "calendar.vigilo_provebarn",
}

TITLE_PREFIX = "ukeplan"  # only threads whose title starts with this
THREADS = 10  # newest threads to look through per child
CANDIDATES = 2  # newest Ukeplan threads to try (prefers the one for this week)


@time_trigger("cron(0 12 * * 1)")
@service
def ukeplan_refresh():
    """Fetch and parse this week's Ukeplan for every configured child."""
    _reload_parser_if_changed()
    for name, entity_id in CHILDREN.items():
        try:
            _refresh(name, entity_id)
        except Exception as err:  # one child failing must not stop the others
            log.error(f"ukeplan {name}: {type(err).__name__}: {err}")


@time_trigger("startup")
def ukeplan_restore():
    """pyscript's states don't survive a restart: put the sensors back from the last
    saved result. Reads a local file only, never Vigilo."""
    cache = _read_cache(CACHE_FILE)
    seeded = False
    for name in CHILDREN:
        entity_id = f"sensor.ukeplan_{name}"
        if name in cache:
            entry = cache[name]
            state.set(entity_id, value=entry["state"], new_attributes=entry["attributes"])
        elif state.exist(entity_id):
            # A pyscript reload, or an upgrade from a version without the cache:
            # keep what's there for the next restart.
            cache[name] = {"state": state.get(entity_id), "attributes": state.getattr(entity_id)}
            seeded = True
    if seeded:
        _write_cache(CACHE_FILE, cache)


@pyscript_executor
def _read_cache(path):
    import json

    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


@pyscript_executor
def _write_cache(path, data):
    import json
    import os

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _reload_parser_if_changed():
    """Python caches the import, and pyscript only reloads changed scripts: reload the
    parser here when its file changed, so an updated parser takes effect on the next run."""
    global _parser_mtime, ukeplan_parser
    mtime = task.executor(os.path.getmtime, PARSER_FILE)
    if mtime != _parser_mtime:  # also on the first run: the cached copy may be old
        ukeplan_parser = task.executor(importlib.reload, ukeplan_parser)
        log.info("ukeplan: parser reloaded")
    _parser_mtime = mtime


def _refresh(name, entity_id):
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or entry.device_id is None:
        log.error(f"ukeplan {name}: {entity_id} has no device; check CHILDREN")
        return

    response = service.call(
        "vigilo",
        "get_messages",
        blocking=True,
        return_response=True,
        device_id=[entry.device_id],
        page_size=THREADS,
        messages_page_size=20,  # the plan is usually in the first message
    )
    threads = []
    for child in response.get("children", []):
        threads.extend(child.get("threads", []))
    plans = [t for t in threads if (t.get("title") or "").strip().lower().startswith(TITLE_PREFIX)]
    if not plans:
        log.warning(f"ukeplan {name}: no '{TITLE_PREFIX}' thread among the newest {THREADS}")
        return

    this_week = datetime.now().isocalendar()[1]
    chosen = None
    for thread in plans[:CANDIDATES]:
        url = _pdf_url(thread)
        if url is None:
            continue
        try:
            parsed = task.executor(ukeplan_parser.fetch_and_parse, url, thread.get("title"))
        except Exception as err:  # an expired link or broken PDF: try the next thread
            log.warning(f"ukeplan {name}: {thread.get('title')!r}: {type(err).__name__}: {err}")
            continue
        if chosen is None or parsed.get("week") == this_week:
            chosen = (thread, parsed)
        if parsed.get("week") == this_week:
            break
    if chosen is None:
        log.warning(f"ukeplan {name}: no readable PDF in the newest Ukeplan threads")
        return

    thread, parsed = chosen
    attributes = {
        "friendly_name": f"Ukeplan {name.capitalize()}",
        "icon": "mdi:book-open-variant",
        "title": thread.get("title"),
        "posted": thread.get("last_message_time"),
        "grade": parsed.get("grade"),
        "lekser_due": parsed.get("lekser_due"),
        "goals": parsed.get("goals"),
        "homework": parsed.get("subjects"),
        "warnings": parsed.get("warnings"),
        "updated": datetime.now().isoformat(timespec="seconds"),
    }
    week = parsed.get("week")
    value = week if week is not None else "unknown"  # None would keep the old week
    state.set(f"sensor.ukeplan_{name}", value=value, new_attributes=attributes)
    cache = _read_cache(CACHE_FILE)
    cache[name] = {"state": value, "attributes": attributes}
    _write_cache(CACHE_FILE, cache)


def _pdf_url(thread):
    """The plan's PDF: one named like "ukeplan" if there is one, else the newest PDF."""
    pdfs = []
    for message in reversed(thread.get("messages") or []):
        for attachment in message.get("attachments") or []:
            name = (attachment.get("name") or "").lower()
            if attachment.get("mime_type") == "application/pdf" or name.endswith(".pdf"):
                pdfs.append((name, attachment.get("url")))
    for name, url in pdfs:
        if "ukeplan" in name:
            return url
    return pdfs[0][1] if pdfs else None
