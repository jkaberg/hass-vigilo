#!/usr/bin/env python3
"""Parse weekly school "Ukeplan" PDFs (Vigilo attachments) into structured data.

Approach: pdfminer.six text extraction WITH positions (the PDFs have a real text
layer). Sections are found by anchor regexes (goals / homework / notes), the
homework table by label column vs text column x position, and the timetable by
day-header x positions. Anything that is not consumed ends up in "warnings".

    parse(pdf_bytes, title_hint=None) -> dict
    python ukeplan.py file.pdf [--title "Ukeplan 50, 3. trinn 2026-2027"]

Only dependency: pdfminer.six (pure Python).

Part of the Home Assistant pyscript example in this folder; see README.md.
"""
from __future__ import annotations

import io
import re
import sys
import json
from collections import Counter

DAYS = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag"]
DAY_RE = r"(mandag|tirsdag|onsdag|torsdag|fredag)"
MAX_PAGES = 4  # plans are 1-2 pages; caps pdfminer time on odd files
MAX_WARNINGS = 20  # keeps the sensor attributes small
GENERAL = "generelt"  # key for goals or homework with no subject label
TIME_RE = re.compile(r"\b(\d{1,2})[.:](\d{2})\b")

# ---------------------------------------------------------------------------
# Per-template configuration. Add a block for a new class/teacher template.
# detect: regex that must match somewhere in the page-1 text (first hit wins).
# Everything else has working defaults (see DEFAULT_CFG).
# ---------------------------------------------------------------------------
DEFAULT_CFG = {
    "week_re": r"\buke\s*(\d{1,2})\b",
    "grade_re": r"(\d{1,2})\s*\.\s*trinn",
    "goals_re": r"^m[åa]l(?:\s+for\s+(?:perioden|uken|uka))?\s*:?\s*$",
    "homework_re": r"^(?:lekser?|hjemmearbeid)(?:\s+til\s+" + DAY_RE + r")?[\s:.\d]*$",
    "notes_re": r"^beskjeder",
    "text_x": None,  # x where homework text starts; None = auto-detect
    "label_align": "top",  # homework subject label at top of its block, or "middle"
    "subgroups": False,  # timetable split in A/B group sub-columns
    "row_break_re": None,  # lines that separate timetable rows (e.g. break lines)
    "ignore_re": r"^(frukt|mat)\s*/\s*friminutt$|^skoleslutt\b",
    "subject_alias": {"matematikk": "matte"},
    "max_chars": 1500,  # cap per subject/note string (HA attribute size)
}

TEMPLATES = {
    "6trinn": {
        "detect": r"Ukeplan\s+uke\s+\d+\s*-\s*\d+\.\s*trinn",
        "row_break_re": r"^(frukt|mat)\s*/\s*friminutt$",
    },
    "3trinn": {
        "detect": r"UKEPLAN\s+\d\s*\.\s*TRINN",
        "subgroups": True,
        "label_align": "middle",
    },
}


def _cfg(name):
    c = dict(DEFAULT_CFG)
    c.update(TEMPLATES[name])
    return c


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------
def _extract(pdf_bytes):
    """Return (lines, images). y is global (page*10000 + top offset)."""
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LAParams, LTTextLine, LTImage, LTFigure, LTContainer

    lines, images = [], []

    def walk(obj, pn, h):
        if isinstance(obj, LTTextLine):
            t = obj.get_text().replace("\xa0", " ").strip()
            if t:
                lines.append({"p": pn, "y": pn * 10000 + (h - obj.y1), "x0": obj.x0,
                              "x1": obj.x1, "t": re.sub(r"\s+", " ", t), "used": False})
        elif isinstance(obj, LTImage) or (isinstance(obj, LTFigure) and not list(obj)):
            images.append({"p": pn, "y0": pn * 10000 + (h - obj.y1),
                           "y1": pn * 10000 + (h - obj.y0), "w": obj.width, "h": obj.height})
        elif isinstance(obj, LTContainer):
            for o in obj:
                walk(o, pn, h)

    for pn, page in enumerate(extract_pages(io.BytesIO(pdf_bytes), maxpages=MAX_PAGES,
                                            laparams=LAParams(line_margin=0.3, boxes_flow=None))):
        for o in page:
            walk(o, pn, page.height)
    lines.sort(key=lambda l: (l["y"], l["x0"]))
    return lines, images


def _first(lines, rx, flags=re.I):
    r = re.compile(rx, flags)
    for l in lines:
        if r.search(l["t"]):
            return l
    return None


def _norm_time(s):
    m = TIME_RE.search(s)
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def _trunc(s, n):
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _days_in(text):
    """Weekdays mentioned in text; understands lists and 'onsdag-fredag' ranges."""
    found = [(m.start(), m.end(), m.group(1)) for m in re.finditer(r"\b" + DAY_RE + r"\b", text, re.I)]
    out = []
    for i, (s, e, d) in enumerate(found):
        d = d.lower()
        if i and re.fullmatch(r"\s*(-|–|til|t\.o\.m\.?)\s*", text[found[i - 1][1]:s], re.I):
            a, b = DAYS.index(found[i - 1][2].lower()), DAYS.index(d)
            for k in range(a, b + 1):
                if DAYS[k] not in out:
                    out.append(DAYS[k])
        elif d not in out:
            out.append(d)
    return out


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def parse(pdf_bytes: bytes, title_hint: str | None = None, template: str | None = None) -> dict:
    lines, images = _extract(pdf_bytes)
    warnings = []
    res = {"week": None, "grade": None, "template": None,
           "days": {d: {"lekser": [], "notes": [], "timeplan": {}} for d in DAYS},
           "goals": {}, "subjects": {}, "lekser_due": None, "info": [], "warnings": warnings}
    if not lines:
        warnings.append("no text layer found (scanned PDF?); OCR fallback needed")
        res["week"] = _title_week(title_hint)
        return res

    # --- template ----------------------------------------------------------
    first_page = "\n".join(l["t"] for l in lines if l["p"] == 0)
    name = template
    if not name:
        for n, c in TEMPLATES.items():
            if re.search(c["detect"], first_page):
                name = n
                break
    if not name:
        name = "6trinn"
        warnings.append("unknown template, fell back to 6trinn")
    cfg = _cfg(name)
    res["template"] = name

    # --- week / grade ------------------------------------------------------
    for l in lines[:12]:
        m = re.search(cfg["week_re"], l["t"], re.I)
        if m and res["week"] is None:
            res["week"] = int(m.group(1))
            l["used"] = True
        m = re.search(cfg["grade_re"], l["t"], re.I)
        if m and res["grade"] is None:
            res["grade"] = f"{m.group(1)}. trinn"
            l["used"] = True
        if re.match(r"^(ukeplan\b.*|uke\s*\d+)$", l["t"], re.I):
            l["used"] = True
    if title_hint:
        mg = re.search(r"(\d{1,2})\s*\.\s*trinn", title_hint, re.I)
        hw = _title_week(title_hint)
        if res["week"] is None and hw:
            res["week"] = hw
        elif hw and hw != res["week"]:
            warnings.append(f"week mismatch: pdf says {res['week']}, title says {hw}")
        if res["grade"] is None and mg:
            res["grade"] = f"{mg.group(1)}. trinn"
        elif mg and f"{mg.group(1)}. trinn" != res["grade"]:
            warnings.append(f"grade mismatch: pdf says {res['grade']}, title says {mg.group(1)}. trinn")
    if res["week"] is None:
        warnings.append("week number not found")

    # --- anchors -----------------------------------------------------------
    hw_l = _first(lines, cfg["homework_re"])
    goals_l = _first(lines, cfg["goals_re"])
    notes_l = _first(lines, cfg["notes_re"])
    day_hdr = {}
    for l in lines:
        m = re.match(r"^" + DAY_RE + r"\b", l["t"], re.I)
        if m and m.group(1).lower() not in day_hdr and len(l["t"]) < 20:
            day_hdr[m.group(1).lower()] = l
    anchors = sorted(a["y"] for a in (hw_l, goals_l, notes_l) if a)

    def next_anchor(y, extra=()):
        c = [a for a in list(anchors) + list(extra) if a > y]
        return min(c) if c else float("inf")

    # --- timetable -----------------------------------------------------------
    if len(day_hdr) >= 3:
        _timetable(lines, day_hdr, cfg, res, next_anchor, warnings)
    else:
        warnings.append("day header row not found; timetable skipped")

    # --- goals ---------------------------------------------------------------
    if goals_l:
        goals_l["used"] = True
        end = next_anchor(goals_l["y"], [min(h["y"] for h in day_hdr.values())] if day_hdr else [])
        cur = None
        for l in lines:
            if goals_l["y"] < l["y"] < end:
                l["used"] = True
                m = re.match(r"^([A-ZÆØÅ][\wæøåÆØÅ ]{1,20}?):\s*(.*)$", l["t"])
                if m:
                    cur = _alias(m.group(1), cfg)
                    res["goals"][cur] = m.group(2)
                elif cur:
                    res["goals"][cur] += " " + l["t"]
                else:  # a plain list of goals for the week, no subjects
                    _add_loose(res["goals"], l["t"])
        res["goals"] = {k: _trunc(v.strip(), cfg["max_chars"]) for k, v in res["goals"].items()}
    else:
        warnings.append("goals section not found")

    # --- homework ------------------------------------------------------------
    hw_range = None
    if hw_l:
        hw_l["used"] = True
        m = re.match(cfg["homework_re"], hw_l["t"], re.I)
        res["lekser_due"] = m.group(1).lower() if m and m.group(1) else None
        end = notes_l["y"] if notes_l and notes_l["y"] > hw_l["y"] else float("inf")
        hw_range = (hw_l["y"], end)
        _homework(lines, hw_l["y"], end, cfg, res, warnings)
    else:
        warnings.append("homework section not found")

    # --- notes ---------------------------------------------------------------
    notes_range = None
    if notes_l:
        notes_l["used"] = True
        notes_range = (notes_l["y"], float("inf"))
        _notes(lines, notes_l["y"], cfg, res)
    else:
        warnings.append("notes section (Beskjeder) not found")

    # --- images inside text sections (content we cannot read) ------------------
    for im in images:
        if im["w"] < 60 or im["h"] < 30:
            continue
        for nm, rg in (("lekser", hw_range), ("beskjeder", notes_range)):
            if rg and rg[0] <= im["y0"] and im["y1"] <= rg[1] + 1:
                warnings.append(f"image ({im['w']:.0f}x{im['h']:.0f}) inside {nm} not read")

    # --- truncated homework (content probably lives in an image) --------------
    for k, v in res["subjects"].items():
        if re.search(r"(,|\bs\.?|\bside|\boppgave)\s*$", v):
            warnings.append(f"{k}: text ends abruptly ('{v[-25:]}'), may be incomplete in the PDF")

    # --- leftovers: never drop silently ----------------------------------------
    for l in lines:
        if not l["used"]:
            warnings.append(f"unparsed p{l['p'] + 1}: {_trunc(l['t'], 80)}")
    if len(warnings) > MAX_WARNINGS:
        more = len(warnings) - MAX_WARNINGS
        del warnings[MAX_WARNINGS:]
        warnings.append(f"... and {more} more")
    return res


def _title_week(title):
    """Week from a thread title. "uke 50" first, so "Ukeplan 3. trinn uke 50" gives 50;
    a bare "Ukeplan 50" only when the number isn't a grade ("3.")."""
    if not title:
        return None
    m = re.search(r"\buke\s*(\d{1,2})\b", title, re.I) or re.search(r"\bukeplan\s+(\d{1,2})\b(?!\s*\.)", title, re.I)
    return int(m.group(1)) if m else None


def _add_loose(target, text):
    """Text without a subject goes under GENERAL. A bullet starts a new line, other
    lines continue the previous one."""
    bullet = re.match(r"^[●•⭐★▪◦*\-–]\s*", text)
    text = text[bullet.end():] if bullet else text
    if not text.strip():
        return
    if GENERAL not in target:
        target[GENERAL] = text
    elif bullet:
        target[GENERAL] += "\n" + text
    else:
        target[GENERAL] += " " + text


def _alias(s, cfg):
    s = s.strip().rstrip(":").strip().lower()
    return cfg["subject_alias"].get(s, s)


# ---------------------------------------------------------------------------
def _timetable(lines, day_hdr, cfg, res, next_anchor, warnings):
    order = [d for d in DAYS if d in day_hdr]
    cx = {d: (day_hdr[d]["x0"] + day_hdr[d]["x1"]) / 2 for d in order}
    # day columns: boundaries halfway between header centres
    bounds = [(cx[order[i]] + cx[order[i + 1]]) / 2 for i in range(len(order) - 1)]

    def col(x):
        return order[sum(1 for b in bounds if x > b)]

    top = max(day_hdr[d]["y"] for d in order)
    bottom = next_anchor(top)
    for d in order:
        day_hdr[d]["used"] = True
    region = [l for l in lines if top < l["y"] < bottom]
    # header line may carry the start time: "Mandag 08:15"
    times = {d: [] for d in order}
    for d in order:
        t = _norm_time(day_hdr[d]["t"])
        if t:
            times[d].append(t)
    # A/B group sub-column centres
    ab = {}
    if cfg["subgroups"]:
        for l in region:
            if l["t"] in ("A", "B"):
                ab.setdefault(col((l["x0"] + l["x1"]) / 2), {}).setdefault(l["t"], (l["x0"] + l["x1"]) / 2)
                l["used"] = True
    ignore = re.compile(cfg["ignore_re"], re.I)
    brk = re.compile(cfg["row_break_re"], re.I) if cfg["row_break_re"] else None
    cells = {d: {} for d in order}  # day -> group -> [(y, text, row)]
    break_ys = sorted(l["y"] for l in region if brk and brk.match(l["t"]))
    for l in region:
        d = col((l["x0"] + l["x1"]) / 2)
        if TIME_RE.search(l["t"]):
            t = _norm_time(l["t"])
            if re.fullmatch(r"\d{1,2}[.:]\d{2}", l["t"]) or re.match(r"^skoleslutt", l["t"], re.I):
                times[d].append(t)
                l["used"] = True
                continue
        if l["used"] or ignore.match(l["t"]):
            l["used"] = True
            continue
        grp = "alle"
        if ab.get(d):
            c = (l["x0"] + l["x1"]) / 2
            a, b = ab[d].get("A"), ab[d].get("B")
            if a and b:
                if abs(c - (a + b) / 2) < 8:
                    grp = "AB"
                else:
                    grp = "A" if abs(c - a) < abs(c - b) else "B"
        row = sum(1 for y in break_ys if y < l["y"])
        cells[d].setdefault(grp, []).append((l["y"], l["t"], row))
        l["used"] = True

    for d in order:
        tp = {}
        ts = times[d]
        if ts:
            tp["start"] = ts[0]
        if len(ts) > 1:
            tp["end"] = ts[-1]
        for grp, items in cells[d].items():
            items.sort()
            blocks, prev = [], None
            for y, t, row in items:
                if prev and row == prev[2] and y - prev[0] <= 16:
                    blocks[-1] += (" " if t[:1].islower() else " / ") + t
                else:
                    blocks.append(t)
                prev = (y, t, row)
            tp[grp] = blocks
        res["days"][d]["timeplan"] = tp


# ---------------------------------------------------------------------------
def _collapse_tables(rows, margin):
    """Replace runs of side-by-side cells (a table inside a homework cell) by one row.

    A run starts at a row with two or more cells and goes on while rows have several
    cells, or a single cell indented from the text margin close below (a column that is
    longer than the others). Columns come from the first row's x positions; each column
    becomes "Header: item, item" (numbered items) or "Header: rest of the cell".
    """
    out, i = [], 0
    while i < len(rows):
        if len(rows[i]) < 2:
            out.append(rows[i])
            i += 1
            continue
        block = [rows[i]]
        i += 1
        while i < len(rows):
            r, last_y = rows[i], block[-1][0]["y"]
            if len(r) > 1 or (r[0]["y"] - last_y <= 18 and r[0]["x0"] > margin + 3):
                block.append(r)
                i += 1
            else:
                break
        starts = [c["x0"] for c in block[0]]
        cols = [[] for _ in starts]
        for r in block:
            for c in r:
                k = max([j for j, x in enumerate(starts) if x <= c["x0"] + 8] or [0])
                cols[k].append(c["t"])
        texts = []
        for col in cols:
            head, rest = col[0], col[1:]
            if not rest:
                texts.append(head)
            elif all(re.match(r"^\d+\.\s", t) for t in rest):
                texts.append(f"{head}: " + ", ".join(rest))
            else:
                texts.append(f"{head}: " + " ".join(rest))
        out.append([{**block[0][0], "y": block[-1][0]["y"], "table": texts}])
    return out


def _homework(lines, y0, y1, cfg, res, warnings):
    sec = [l for l in lines if y0 < l["y"] < y1]
    if not sec:
        warnings.append("homework section empty")
        return
    tx = cfg["text_x"]
    if tx is None:  # most common left edge of wide text = text column
        c = Counter(round(l["x0"] / 3) * 3 for l in sec if l["x0"] > 100 and len(l["t"]) > 25)
        tx = c.most_common(1)[0][0] - 3 if c else 150
    labels = [l for l in sec if l["x1"] < tx - 2 and len(l["t"]) < 25]
    if not labels:
        warnings.append("no subject labels found in homework section")
    for l in labels:
        l["used"] = True
    labels.sort(key=lambda l: l["y"])
    # a label whose y is very close to the previous one is a wrapped label
    merged = []
    for l in labels:
        if merged and l["y"] - merged[-1]["y"] < 14 and l["p"] == merged[-1]["p"]:
            merged[-1]["t"] += " " + l["t"]
        else:
            merged.append(dict(l))
    # assign body lines to labels
    rest = sorted((l for l in sec if l not in labels), key=lambda l: (l["y"], l["x0"]))
    owned = [[] for _ in merged]
    if cfg["label_align"] == "middle" and merged:
        # cluster by vertical gaps, give each cluster to the label nearest its centre
        clusters = []
        for l in rest:
            if clusters and l["y"] - clusters[-1][-1]["y"] <= 20:
                clusters[-1].append(l)
            else:
                clusters.append([l])
        for cl in clusters:
            mid = (cl[0]["y"] + cl[-1]["y"]) / 2
            i = min(range(len(merged)), key=lambda k: abs(merged[k]["y"] - mid))
            owned[i].extend(cl)
    else:
        for l in rest:
            idx = [k for k, m in enumerate(merged) if m["y"] - 6 <= l["y"]]
            if idx:
                owned[idx[-1]].append(l)
    for i, lab in enumerate(merged):
        body = owned[i]
        paras, prev_y, prev_txt = [], None, ""
        rows = []  # group by y
        for l in body:
            l["used"] = True
            if rows and abs(l["y"] - rows[-1][0]["y"]) <= 3:
                rows[-1].append(l)
            else:
                rows.append([l])
        for r in rows:
            r.sort(key=lambda l: l["x0"])
        margin = min((l["x0"] for l in body), default=0)
        for r in _collapse_tables(rows, margin):
            if r[0].get("table"):
                paras.extend(r[0]["table"])
                prev_y, prev_txt = r[-1]["y"], "|"
                continue
            txt = " | ".join(l["t"] for l in r) if len(r) > 1 else r[0]["t"]
            y = r[0]["y"]
            # A wrapped line continues the paragraph: close below, and the previous line
            # does not end a sentence. Symbols such as an arrow make a line taller, so a
            # line starting in lowercase (mid-sentence) may sit a little further down.
            gap = y - prev_y if prev_y is not None else None
            close = gap is not None and (gap <= 17 or (gap <= 22 and txt[:1].islower()))
            if (len(r) == 1 and paras and close
                    and not re.search(r"[.!?|]$", prev_txt) and " | " not in paras[-1]):
                paras[-1] += " " + txt
            else:
                paras.append(txt)
            prev_y, prev_txt = y, txt if len(r) == 1 else "|"
        subj = _alias(lab["t"], cfg)
        text = "\n".join(paras)
        # Some teachers repeat the subject inside the cell ("Engelsk: Skriv ...").
        text = re.sub(r"^" + re.escape(lab["t"].strip()) + r"\s*:\s*", "", text, flags=re.I)
        text = _trunc(text, cfg["max_chars"])
        if subj in res["subjects"]:
            res["subjects"][subj] = _trunc(res["subjects"][subj] + "\n" + text, cfg["max_chars"])
        else:
            res["subjects"][subj] = text
        if not text:
            warnings.append(f"{subj}: empty homework text")
    # lines before first label / unattached
    for l in sec:
        if not l["used"]:  # eg "Leksefri denne uka", with no subject label
            _add_loose(res["subjects"], l["t"])
            l["used"] = True
    if GENERAL in res["subjects"]:
        res["subjects"][GENERAL] = _trunc(res["subjects"][GENERAL], cfg["max_chars"])
    due = res["lekser_due"]
    if due in DAYS:
        for k, v in res["subjects"].items():
            res["days"][due]["lekser"].append(f"{k}: {v}".replace("\n", " "))


def _notes(lines, y0, cfg, res):
    sec = [l for l in lines if l["y"] > y0]
    rows = []
    for l in sorted(sec, key=lambda l: (l["y"], l["x0"])):
        l["used"] = True
        if rows and abs(l["y"] - rows[-1][0]["y"]) <= 3:
            rows[-1].append(l)
        else:
            rows.append([l])
    bullets = []
    for r in rows:
        txt = " ".join(l["t"] for l in sorted(r, key=lambda l: l["x0"])).strip()
        if re.match(r"^[●•▪\-–*]\s*", txt):
            txt = re.sub(r"^[●•▪\-–*]\s*", "", txt)
            bullets.append(txt)
        elif bullets:
            bullets[-1] += " " + txt
        else:
            bullets.append(txt)
    for b in bullets:
        b = _trunc(b.strip(), cfg["max_chars"])
        if not b:
            continue
        days = _days_in(b)
        if days:
            for d in days:
                res["days"][d]["notes"].append(b)
        else:
            res["info"].append(b)


MAX_PDF_BYTES = 30 * 1024 * 1024


def fetch_and_parse(url: str, title_hint: str | None = None) -> dict:
    """Download a Vigilo attachment link and parse it. Blocking: run it in an executor.

    The link is a pre-signed download URL that needs no login and expires after a few
    hours, so fetch it right after asking Vigilo for the thread.
    """
    from urllib.request import Request, urlopen

    with urlopen(Request(url), timeout=60) as resp:  # noqa: S310 (https link from Vigilo)
        data = resp.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise ValueError("PDF larger than %d bytes" % MAX_PDF_BYTES)
    return parse(data, title_hint)


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--title")
    ap.add_argument("--template", choices=list(TEMPLATES))
    a = ap.parse_args()
    with open(a.pdf, "rb") as f:
        out = parse(f.read(), a.title, a.template)
    print(json.dumps(out, ensure_ascii=False, indent=2))
