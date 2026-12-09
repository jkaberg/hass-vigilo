"""Generate docs/API.md: the Vigilo parent API spec.

Usage: python3 -I tools/gen_api_spec.py app.json > docs/API.md
  app.json comes from: python3 -I tools/dex_annotations.py app.json Lparent/vigilo/no/ classes*.dex

Routes, parameters and models come from the Android app (Retrofit interfaces AuthApi and
RxRestAPI). What was checked against the live API comes from tools/api_notes.json and
tools/api_spec_intro.md. Re-run after an app update and diff.
"""

import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).parent
PKG = "Lparent/vigilo/no/parentapplication/"
VERBS = {"f": "GET", "o": "POST", "p": "PUT", "b": "DELETE", "n": "PATCH"}
# Renamed Retrofit parameter annotations: s=@Path, t=@Query, i=@Header, c=@Field, a=@Body.
PRIM = {"I": "int", "J": "long", "Z": "bool", "D": "double", "F": "float", "V": "void"}
SIMPLE = {
    "java/lang/String": "str",
    "java/lang/Integer": "int?",
    "java/lang/Long": "long?",
    "java/lang/Boolean": "bool?",
    "java/lang/Double": "double?",
    "java/lang/Object": "any",
    "java/util/List": "list",
    "j$/time/LocalDate": "date",
}


# Display names for app classes whose simple names collide (set in main()).
DISPLAY: dict[str, str] = {}


def display(name: str) -> str:
    """Simple class name, package-qualified when two app classes share it."""
    return DISPLAY.get(name, name.rsplit("/", 1)[-1])


def split_sig(sig: str) -> tuple[list[str], str]:
    """Split a JVM generic method signature into parameter types and return type."""
    assert sig.startswith("(")
    params, i = [], 1
    while sig[i] != ")":
        j = _end_of_type(sig, i)
        params.append(sig[i:j])
        i = j
    return params, sig[i + 1 :]


def _end_of_type(sig: str, i: int) -> int:
    while sig[i] in "[+-*":
        if sig[i] == "*":
            return i + 1
        i += 1
    if sig[i] != "L" and sig[i] != "T":
        return i + 1
    depth = 0
    while True:
        ch = sig[i]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        elif ch == ";" and depth == 0:
            return i + 1
        i += 1


def classes_in(t: str) -> list[str]:
    return [f"L{m};" for m in re.findall(r"L([^;<>]+)[;<]", t)]


def pretty(t: str) -> str:
    """Readable type: list[Foo], str, int ..."""
    if t in PRIM:
        return PRIM[t]
    t = t.lstrip("+-")
    if t.startswith("["):
        return f"array[{pretty(t[1:])}]"
    m = re.match(r"^L([^<;]+)(?:<(.*)>)?;$", t)
    if not m:
        return "untyped" if t == "?" else t
    name, args = m.group(1), m.group(2)
    base = SIMPLE.get(name) or display(name)
    if len(base) <= 2 and not name.startswith(PKG[1:]):
        return "untyped"  # an obfuscated library class (e.g. an OkHttp response body)
    if args:
        inner = []
        i = 0
        while i < len(args):
            j = _end_of_type(args, i)
            inner.append(pretty(args[i:j]))
            i = j
        if base == "list":
            return f"list[{', '.join(inner)}]"
        return f"{base}[{', '.join(inner)}]"
    return base


def unwrap_return(params: list[str], ret: str) -> tuple[list[str], str]:
    """Suspend functions return through Continuation<-T>; Call<T>/Response<T> wrap T."""
    if params and params[-1].startswith("Lkotlin/coroutines/Continuation<"):
        ret = re.match(r"^Lkotlin/coroutines/Continuation<-?(.*)>;$", params[-1]).group(1)
        params = params[:-1]
    for wrapper in ("Lretrofit2/Call<", "Lretrofit2/Response<", "Lio/reactivex/Single<", "Lio/reactivex/Completable"):
        if ret.startswith(wrapper) and ret.endswith(">;"):
            ret = ret[len(wrapper) : -2]
    return params, ret


def routes(classes: dict) -> list[dict]:
    out = []
    for iface in ("AuthApi", "RxRestAPI"):
        cls = next(e for c, e in classes.items() if c.endswith(f"/{iface};"))
        for method, info in cls.get("method_annotations", {}).items():
            verb = path = sig = None
            form = False
            for ann in info.get("ann", []):
                if ann == "e":
                    form = True
                if not isinstance(ann, dict):
                    continue
                for k, v in ann.items():
                    if k in VERBS and isinstance(v, str):
                        verb, path = VERBS[k], v.lstrip("/")
                    elif k == "signature":
                        sig = "".join(v) if isinstance(v, list) else v
            if not verb:
                continue
            ptypes, ret = unwrap_return(*split_sig(sig)) if sig else ([], "?")
            params = []
            for n, anns in enumerate(info.get("params", [])):
                ptype = ptypes[n] if n < len(ptypes) else "?"
                for ann in anns or []:
                    if ann == "a":
                        params.append(("body", None, ptype))
                    elif isinstance(ann, dict):
                        for k, v in ann.items():
                            kind = {"s": "path", "t": "query", "i": "header", "c": "form"}.get(k)
                            if kind:
                                params.append((kind, v, ptype))
            out.append(
                {"iface": iface, "method": method, "verb": verb, "path": path, "params": params, "ret": ret, "form": form}
            )
    return sorted(out, key=lambda r: (r["path"], r["verb"]))


def model_closure(classes: dict, roots: list[str]) -> list[str]:
    seen, todo = [], [c for r in roots for c in classes_in(r)]
    while todo:
        c = todo.pop(0)
        if c in seen or not c.startswith(PKG) or c not in classes:
            continue
        seen.append(c)
        e = classes[c]
        if e.get("super", "").startswith(PKG):
            todo.append(e["super"])
        for t in e.get("fields", {}).values():
            todo.extend(classes_in(t))
    return seen


def render_model(classes: dict, c: str, extra: dict) -> list[str]:
    e = classes[c]
    name = display(c[1:-1])
    names = e.get("json") or {}
    if e.get("enum"):
        values = " | ".join(f"`{names.get(v, v)}`" for v in e["enum"])
        return [f"- **{name}** (enum): {values}"]
    lines = [f"- **{name}**" + (f" (extends {display(e['super'][1:-1])})" if e.get("super", "").startswith(PKG) else "")]
    for field, ftype in e.get("fields", {}).items():
        if field.startswith("$") or field in ("Companion", "INSTANCE") or ftype == c:
            continue
        key = names.get(field, field)
        lines.append(f"  - `{key}`: {pretty(ftype)}")
    for line in extra.get(name, []):
        lines.append(f"  - {line}")
    return lines


def main() -> None:
    classes = json.load(open(sys.argv[1]))
    notes = json.loads((HERE / "api_notes.json").read_text())
    route_notes, model_notes = notes["routes"], notes["models"]
    rs = routes(classes)

    print((HERE / "api_spec_intro.md").read_text().rstrip() + "\n")
    print("## Routes\n")
    print("Status: **live** = called against the production API and the shape matched (or the")
    print("difference is noted); **app** = from the Android app only; **write** = changes data,")
    print("never called. Unless noted, API routes also take `userId` and `appVersion` (added")
    print("by the app's interceptor, see above).\n")
    for iface, title in (("AuthApi", "Auth server (`{AUTH}`)"), ("RxRestAPI", "Parent API (`{API}`)")):
        print(f"### {title}\n")
        print("| Verb | Path | Parameters | Returns | Status |")
        print("|---|---|---|---|---|")
        for r in (r for r in rs if r["iface"] == iface):
            params = []
            for kind, name, ptype in r["params"]:
                if kind == "query" and name == "userId":
                    continue
                if kind == "path":
                    continue
                if kind == "body":
                    params.append(f"body {pretty(ptype)}")
                else:
                    params.append(f"{'?' if kind == 'query' else kind + ' '}{name}" + (f": {pretty(ptype)}" if pretty(ptype) != "str" else ""))
            key = f"{r['verb']} {r['path']}"
            note = route_notes.get(key, {})
            status = note.get("status") or ("write" if r["verb"] != "GET" else "app")
            if note.get("note"):
                status += f": {note['note']}"
            ret = pretty(r["ret"])
            print(f"| {r['verb']} | `{r['path']}` | {', '.join(params)} | {ret} | {status} |")
        print()

    roots = [r["ret"] for r in rs] + [p[2] for r in rs for p in r["params"] if p[0] == "body"]
    models = model_closure(classes, roots)
    by_simple: dict[str, list[str]] = {}
    for c in models:
        by_simple.setdefault(c.rsplit("/", 1)[-1][:-1], []).append(c[1:-1])
    for full in by_simple.values():
        depth = 2
        while len(full) > 1 and len({".".join(f.split("/")[-depth:]) for f in full}) < len(full):
            depth += 1
        if len(full) > 1:
            for f in full:
                DISPLAY[f] = ".".join(f.split("/")[-depth:])
    unknown = set(model_notes) - {display(c[1:-1]) for c in models}
    if unknown:
        sys.exit(f"api_notes.json names unknown models: {sorted(unknown)}")
    print("## Models\n")
    print("JSON keys as sent by the API. Types: `str` dates are ISO-8601 UTC (`...Z`) unless")
    print("noted; `?` marks nullable boxed numbers. Lines in *italics* were seen live but are")
    print("missing from the app's model.\n")
    for c in sorted(models, key=lambda c: display(c[1:-1]).rsplit(".", 1)[-1].lower()):
        print("\n".join(render_model(classes, c, model_notes)))
    print()


if __name__ == "__main__":
    main()
