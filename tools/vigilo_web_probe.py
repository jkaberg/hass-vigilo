"""Probe the web parent portal API with the app's token. Run it yourself.

The web portal (web-parent.prod.vigilo-oas.no) has routes the app gateway lacks:
timetable, scheduling events (tests, trips) and school years. fredrsat/vigilo-connector
calls them with the app's access token. This checks that, and records the shapes.

Needs dumps/vigilo_client.env and dumps/vigilo_tokens.json from tools/vigilo_probe.py.
Refreshes once (the refresh token rotates, the new one is written back), then makes
read-only GETs. Prints structure only; raw JSON goes to dumps/vigilo_web_*.json.

    uv run python tools/vigilo_web_probe.py [--week 2026-50]
"""
import base64, datetime, json, pathlib, re, sys, urllib.error, urllib.parse, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
DUMPS = ROOT / "dumps"
WEB = "https://web-parent.prod.vigilo-oas.no/"
cfg = dict(l.split("=", 1) for l in (DUMPS / "vigilo_client.env").read_text().split("\n") if "=" in l)
TOKENS = DUMPS / "vigilo_tokens.json"


def refresh():
    if not TOKENS.exists():
        sys.exit("no dumps/vigilo_tokens.json: run tools/vigilo_probe.py first")
    rt = json.loads(TOKENS.read_text())["refresh_token"]
    basic = base64.b64encode(f"{cfg['CLIENT_ID']}:{cfg['CLIENT_SECRET']}".encode()).decode()
    req = urllib.request.Request(
        cfg["AUTH"].rstrip("/") + "/connect/token",
        data=urllib.parse.urlencode({"refresh_token": rt, "grant_type": "refresh_token"}).encode(),
        headers={"Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            tok = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"refresh HTTP {e.code}: {e.read()[:300]!r} (log in again with vigilo_probe.py)")
    TOKENS.write_text(json.dumps(tok))
    return tok["access_token"]


def get(path, token, **q):
    url = WEB + path + ("?" + urllib.parse.urlencode(q) if q else "")
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            return r.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200].decode("utf-8", "replace")


def desc(k, x):
    if isinstance(x, str) and re.search(r"time|date|deadline|at$|week|start|end", k, re.I):
        return "str shape " + re.sub(r"\d", "9", x)
    return type(x).__name__ if x is not None else "null"


def shape(v, depth=0, out=None):
    out = [] if out is None else out
    pad = "  " * depth
    if isinstance(v, dict):
        for k, x in v.items():
            if isinstance(x, (dict, list)):
                out.append(f"{pad}{k}: {type(x).__name__}" + (f"[{len(x)}]" if isinstance(x, list) else ""))
                shape(x, depth + 1, out)
            else:
                out.append(f"{pad}{k}: {desc(k, x)}")
    elif isinstance(v, list) and v:
        out.append(f"{pad}[0] of {len(v)}:")
        shape(v[0], depth + 1, out)
    return out


def probe(name, path, token, **q):
    st, data = get(path, token, **q)
    print(f"\n{path} -> HTTP {st}")
    if isinstance(data, (dict, list)):
        (DUMPS / f"vigilo_web_{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
        print("\n".join(shape(data)[:80]))
    elif data:
        print("  body:", data)
    return data


week = sys.argv[sys.argv.index("--week") + 1] if "--week" in sys.argv else None
if not week:
    y, w, _ = datetime.date.today().isocalendar()
    week = f"{y}-{w:02d}"
today = datetime.date.today()

at = refresh()
probe("current_user", "api/current-user", at)
kids = probe("children", "api/children/my", at)
kids = kids if isinstance(kids, list) else (kids or {}).get("items", []) if isinstance(kids, dict) else []
for i, c in enumerate(kids):
    cid = c.get("id") or c.get("childId")
    for unit in c.get("organizationalUnits") or [{}]:
        ou = unit.get("id")
        print(f"\n=== child#{i} unit {unit.get('name')!r} week {week}")
        probe(f"lessons_{i}", f"api/students/{cid}/lessons", at, organizationalUnitId=ou, week=week)
        probe(f"events_{i}", f"api/scheduling-events/{cid}/student", at, organizationalUnitId=ou, week=week)
        probe(f"school_years_{i}", "api/school-years", at, organizationalUnitId=ou)
        probe(f"consent_forms_{i}", "api/consent-forms", at, childId=cid, organizationalUnitId=ou)
    probe(f"absences_{i}", "api/absences", at, childIds=cid, includeAfterSchoolAbsences="false")
    probe(f"news_{i}", "api/news-feed", at, childIds=cid,
          fromDate=(today - datetime.timedelta(days=30)).isoformat(), toDate=today.isoformat())
