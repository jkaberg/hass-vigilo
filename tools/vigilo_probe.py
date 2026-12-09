"""One-off Vigilo API feasibility probe. Run it yourself; it prints structure only.

Reads client config from dumps/vigilo_client.env, asks for an authorization code,
exchanges it, tests one refresh, then calls a few read-only endpoints and prints
keys, counts and the *shape* of date/time fields (digits replaced by 9). Tokens
are saved to dumps/vigilo_tokens.json and never printed. Raw JSON responses go to
dumps/vigilo_api_*.json for later fixture work.
"""
import base64, json, pathlib, re, sys, urllib.parse, urllib.request, urllib.error

ROOT = pathlib.Path(__file__).resolve().parent.parent
DUMPS = ROOT / "dumps"
cfg = dict(l.split("=", 1) for l in (DUMPS / "vigilo_client.env").read_text().split("\n") if "=" in l)


def post_token(form):
    basic = base64.b64encode(f"{cfg['CLIENT_ID']}:{cfg['CLIENT_SECRET']}".encode()).decode()
    req = urllib.request.Request(cfg["AUTH"].rstrip("/") + "/connect/token",
                                 data=urllib.parse.urlencode(form).encode(),
                                 headers={"Authorization": "Basic " + basic,
                                          "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"token endpoint HTTP {e.code}: {e.read()[:300]!r}")


def get(path, token, **q):
    url = cfg["API"] + path + ("?" + urllib.parse.urlencode(q) if q else "")
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None


def shape(v, key="", depth=0, out=None):
    out = [] if out is None else out
    pad = "  " * depth
    if isinstance(v, dict):
        for k, x in v.items():
            if isinstance(x, (dict, list)):
                out.append(f"{pad}{k}: {type(x).__name__}" + (f"[{len(x)}]" if isinstance(x, list) else ""))
                shape(x, k, depth + 1, out)
            else:
                out.append(f"{pad}{k}: {desc(k, x)}")
    elif isinstance(v, list) and v:
        shape(v[0], key, depth, out)
    return out


def desc(k, x):
    if isinstance(x, str) and re.search(r"time|date|deadline|at$", k, re.I):
        return "str shape " + re.sub(r"\d", "9", x)
    return type(x).__name__ if x is not None else "null"


def jwt_claims(t):
    p = t.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))


def receive_code_on_loopback(port=8765):
    """Wait for one POST of the code from the browser tab (CORS + private-network allowed)."""
    import http.server
    box = {}

    class H(http.server.BaseHTTPRequestHandler):
        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "https://auth.prod.vigilo-oas.no")
            self.send_header("Access-Control-Allow-Methods", "POST")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def do_OPTIONS(self):
            self.send_response(204); self._cors(); self.end_headers()

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode().strip()
            form = urllib.parse.parse_qs(body)
            box["code"] = form["code"][0] if "code" in form else body
            self.send_response(200); self._cors(); self.send_header("Content-Type", "text/plain"); self.end_headers()
            self.wfile.write(b"MeetingCatcher probe received the code. You can close this tab.")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port), H)
    print(f"listening on 127.0.0.1:{port}", flush=True)
    while "code" not in box:
        srv.handle_request()
    return box["code"]


code = receive_code_on_loopback() if "--listen" in sys.argv else input("Paste the authorization code: ").strip()
tok = post_token({"grant_type": "authorization_code", "code": code, "redirect_uri": cfg["REDIRECT"]})
print("token response keys:", sorted(tok), "| expires_in:", tok.get("expires_in"), "| scope:", tok.get("scope"))
if "refresh_token" not in tok:
    sys.exit("no refresh_token returned")
ref = post_token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
print("refresh ok | refresh token rotated:", ref.get("refresh_token") != tok["refresh_token"])
(DUMPS / "vigilo_tokens.json").write_text(json.dumps(ref))
at = ref["access_token"]
claims = jwt_claims(at)
print("access token claims (names only):", sorted(claims))
print("access token lifetime s:", claims.get("exp", 0) - claims.get("nbf", claims.get("iat", 0)))

st, me = get("api/current-user", at)
print("\napi/current-user ->", st); print("\n".join(shape(me or {})))
user_id = (me or {}).get("id") or (me or {}).get("personId") or claims.get("sub")

st, kids = get("api/children", at, userId=user_id)
print("\napi/children ->", st); print("\n".join(shape(kids or {})))
(DUMPS / "vigilo_api_children.json").write_text(json.dumps(kids, ensure_ascii=False, indent=1))
items = kids if isinstance(kids, list) else (kids or {}).get("items") or (kids or {}).get("children") or []
for i, child in enumerate(items):
    cid = child.get("id") or child.get("personId") or child.get("childId")
    for kind in ("meetings", "registrations"):
        st, data = get(f"api/forms/{kind}/invitations/{cid}", at, userId=user_id)
        (DUMPS / f"vigilo_api_{kind}_{i}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
        n = len(data.get("items", [])) if isinstance(data, dict) else (len(data) if isinstance(data, list) else 0)
        print(f"\nchild#{i} {kind} -> HTTP {st}, {n} items")
        print("\n".join(shape(data or {})[:60]))
