"""Mechanical web regressions over changed, regular source blobs."""
from collections import Counter
import re

CACHE_RULE = "next-force-static-cache-bound"
CONVERSION_RULE = "client-ad-conversion-postback"
ROUTE_FILES = {"route.ts", "route.tsx"}
WEB_SUFFIXES = {"ts", "tsx", "js", "jsx", "mjs", "cjs", "mts", "cts"}
YEAR_SECONDS = 31_536_000
EXPORT_VALUE = re.compile(r"\bexport\s+const\s+(?P<name>dynamic|revalidate)\s*=\s*(?P<value>[^;\r\n]+)")
STATIC_VALUE = re.compile(r"(['\"])force-static\1(?:\s+as\s+const)?")
HEADER = r"['\"]cache-control['\"]\s*"
HEADER_SETTER = re.compile(rf"\.headers\s*\.\s*(?:set|append)\s*\(\s*{HEADER},", re.I)
HEADER_OBJECT = re.compile(r"(?:\bheaders\s*:|\bnew\s+Headers\s*\()\s*\{", re.I)
HEADER_KEY = re.compile(rf"{HEADER}(?P<colon>:)", re.I)
HEADER_TUPLES = re.compile(r"\bnew\s+Headers\s*\(\s*\[", re.I)
HEADER_TUPLE_ENTRY = re.compile(rf"\[\s*{HEADER}(?P<comma>,)", re.I)
CALL = re.compile(r"(?<![\w$.])(?P<transport>(?:(?:window|globalThis)\s*\.\s*)?fetch"
                  r"|(?:window\s*\.\s*)?navigator\s*\.\s*sendBeacon|axios\s*\.\s*post)\s*\(\s*")
ENDPOINT = re.compile(
    r"(?P<quote>['\"\x60])(?:https:)?//(?P<destination>(?:graph\.facebook\.com)/(?:v\d+(?:\.\d+)?/)?"
    r"(?:\d+|\$\{[^{}\r\n]+\})/events|business-api\.tiktok\.com/open_api/v\d+(?:\.\d+)?/"
    r"(?:event|pixel)/track)/?(?:[?#][^'\"\x60\r\n]*)?(?P=quote)", re.I,
)
POST = re.compile(r"(?<![\w$])(?:method|(['\"])method\1)\s*(?P<colon>:)\s*(['\"])POST\3(?=\s*[,}])", re.I)
DIRECTIVE = re.compile(r"^\s*(['\"])use (server|client)\1\s*(?:;|$|\n)")
SERVER_IMPORT = re.compile(r"\bimport\s*(?:[^;\n]*?\s+from\s*)?['\"]server-only['\"]")
SERVER_FILE = re.compile(r"(?:^|[._-])server(?:[._-]|$)", re.I)
SERVER_DIRS = {"server", "backend", "__server__"}
NON_WEB_APPS = SERVER_DIRS | {"api", "services", "worker", "workers"}


def route_scope(path):
    *dirs, name = path.split("/")
    return name in ROUTE_FILES and "app" in dirs


def browser_scope(path):
    *dirs, name = path.split("/")
    if name.rpartition(".")[2] not in WEB_SUFFIXES or SERVER_FILE.search(name):
        return False
    if dirs[:2] == ["web", "src"]:
        dirs = dirs[2:]
    elif len(dirs) >= 3 and dirs[0] == "apps" and dirs[2] == "src" and dirs[1] not in NON_WEB_APPS:
        dirs = dirs[3:]
    else:
        return False
    return (SERVER_DIRS.isdisjoint(dirs)
            and not (dirs[:1] == ["app"] and name.rpartition(".")[0] == "route")
            and dirs[:2] != ["pages", "api"])


def has_cache_control_header(clean, code, lexical):
    if any(code[m.start()] == "." for m in HEADER_SETTER.finditer(clean)):
        return True
    for m in HEADER_OBJECT.finditer(clean):
        opening = m.end() - 1
        if not code[m.start():m.start() + 1].strip() or code[opening] != "{":
            continue
        closing = lexical.balanced_end(code, opening + 1, "{", "}")
        if closing is None:
            continue
        keys = [
            k.start("colon") - opening
            for k in HEADER_KEY.finditer(clean, opening + 1, closing - 1)
            if code[k.start("colon")] == ":" and clean[opening:k.start()].rstrip()[-1:] in ("{", ",")
        ]
        if any(parent == 0 for _, parent in lexical.depths(code[opening:closing], keys)):
            return True
    for m in HEADER_TUPLES.finditer(clean):
        opening = m.end() - 1
        if not code[m.start():m.start() + 1].strip() or code[opening] != "[":
            continue
        closing = lexical.balanced_end(code, opening + 1, "[", "]")
        if closing is None:
            continue
        entries = [
            e.start() - opening
            for e in HEADER_TUPLE_ENTRY.finditer(clean, opening + 1, closing - 1)
            if code[e.start()] == "[" and code[e.start("comma")] == ","
        ]
        if any(parent == 0 for _, parent in lexical.depths(code[opening:closing], entries)):
            return True
    return False


def static_cache(_path, text, previous, _added, architecture):
    if "force-static" not in text or text == previous:
        return
    clean, code, _ = architecture.source_views(text, ".ts")
    exports = {m.start(): m for m in EXPORT_VALUE.finditer(clean) if code[m.start():m.start() + 6] == "export"}
    exports = [exports[pos] for pos, parent in architecture.source_scope.depths(code, exports) if parent == -1]
    static = next((m for m in exports if m["name"] == "dynamic" and STATIC_VALUE.fullmatch(m["value"].strip())), None)
    if static is None:
        return
    for m in exports:
        value = m["value"].strip()
        if m["name"] == "revalidate" and re.fullmatch(r"(?:0|[1-9](?:_?[0-9]){0,7})", value) and int(value.replace("_", "")) < YEAR_SECONDS:
            return
    if has_cache_control_header(clean, code, architecture.source_scope):
        return
    yield text.count("\n", 0, static.start()) + 1, CACHE_RULE, (
        "Set an explicit response Cache-Control header or a finite revalidate below one year on this force-static route."
    )


def endpoints(path, text, architecture):
    lexical = architecture.source_scope
    if "graph.facebook.com" not in text.lower() and "business-api.tiktok.com" not in text.lower():
        return
    clean, code, _ = architecture.source_views(text, ".ts")
    directive = DIRECTIVE.match(clean)
    if (directive and directive[2] == "server") or any(
            code[m.start():m.start() + 6] == "import" for m in SERVER_IMPORT.finditer(clean)):
        return
    # Unmarked App Router modules default to the server. An explicit browser
    # global is evidence of client code even outside a client entrypoint.
    app_router = "/src/app/" in path
    client_entry = directive is not None or ".client." in path
    for m in CALL.finditer(clean):
        start = m.start()
        if not code[start:start + 1].strip():
            continue
        transport = re.sub(r"\s+", "", m["transport"])
        if app_router and not client_entry and not transport.startswith(("window.", "navigator.")):
            continue
        url = ENDPOINT.match(clean, m.end())
        if url is None:
            continue
        end = url.end()
        if not re.match(r"\s*[,)]", clean[end:]):
            continue
        if transport.endswith("fetch"):
            options = re.match(r"\s*,\s*\{", clean[end:])
            if not options:
                continue  # GET /{id}/events in the Graph API is not CAPI.
            opening = end + options.end() - 1
            closing = lexical.balanced_end(code, opening + 1, "{", "}")
            if closing is None:
                continue
            methods = [p for p in POST.finditer(clean, opening + 1, closing)
                       if code[p.start("colon")] == ":"]
            if not any(depth == 0 for _, depth in lexical.depths(code[opening:closing],
                           [p.start() - opening for p in methods])):
                continue
            end = closing
        yield url["destination"].lower(), start, end


def client_postbacks(path, text, previous, added, architecture):
    lexical = architecture.source_scope
    old = Counter(key for key, _, _ in endpoints(path, previous, architecture))
    current = list(endpoints(path, text, architecture))
    growth = Counter(key for key, _, _ in current) - old
    # Attribute growth to the changed call first. A deletion can remove a
    # server-only directive without adding a single line to the destination.
    locations = [(lexical.lines_in(added, text, start, end), key) for key, start, end in current]
    for (line, changed), key in sorted(locations, key=lambda pair: not pair[0][1]):
        if growth[key]:
            growth[key] -= 1
            yield line, CONVERSION_RULE, "Send ad conversion events from the authoritative backend, not browser code."
