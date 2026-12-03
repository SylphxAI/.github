"""HQ #587: literal destinations in apps; hardcoded product policy in engines."""

from pathlib import PurePosixPath
import re

APP_RULE = "product-platform-bypass"
ENGINE_RULE = "engine-product-policy"
ENGINES = frozenset({"sylphxai/sylphx", "sylphxai/anyagents", "sylphxai/keel"})
NON_APPS = ENGINES | {"sylphxai/.github", "sylphxai/infra", "sylphxai/cloud"}
ENGINE_ROOTS = {"crates", "services", "kernel", "packages"}
NON_PRODUCTION = {"migrations", "migration", "drizzle", "generated", "__generated__", "stories", "__stories__"}
OUTPUT_FILENAME = re.compile(r"(?:\.lock\.|\.generated\.|_generated\.|\.pb\.|_pb2\.|^tests?\.|\.stor(?:y|ies)\.)", re.I)

PROVIDER_HOSTS = (
    "fal.run", "queue.fal.run", "api.replicate.com", "api.openai.com", "api.anthropic.com",
    "generativelanguage.googleapis.com", "openrouter.ai", "api.resend.com", "api.postmarkapp.com",
    "api.sendgrid.com", "api.backblazeb2.com",
)
SPLIT_HOSTS = tuple(f"api.{service}.sylphx.com" for service in ("data", "events", "identity", "money", "storage", "auth"))
DESTINATION = re.compile(
    r"(?<![\w.-])(?:https://(?:" + "|".join(map(re.escape, PROVIDER_HOSTS)) + r")"
    r"|(?:" + "|".join(map(re.escape, SPLIT_HOSTS)) + r"))(?![\w-]|\.[\w.-]|(?::[^/\s\"'\x60]*)?@)",
    re.I | re.ASCII,
)
PRIVILEGE = re.compile(r"\b(?:INTERNAL_ORG|APPS_DOGFOOD_NAMESPACE|MONEY_DOGFOOD|EXEMPT_ORG|"
                       r"BYPASS_BILLING|FREE_ORG|FIRST_PARTY_ORG|PRIVILEGED_ORG)\b")
BRANDS = r"(?:epiow|ozyrix|cubeage|hkmt|mahjong|luzzy|viszy|pixzy|tachyn|tryit|karozy|nutri|hypoidea|sunbreak|puzzled)"
BRAND = re.compile(r'''(?P<quote>["'\x60])''' + BRANDS + r"(?P=quote)")
BRAND_MODULE = re.compile(r"\b" + BRANDS + r"(?=::)")
CSP = re.compile(r"(?:content-security-policy(?:-report-only)?\s*:|"
                 r"(?:default|connect|script|style|img|media|font|frame|child|worker|object|manifest|prefetch)-src"
                 r"(?:-(?:attr|elem))?[ \t\r\n]+)", re.I)


CSP_HEADER = re.compile(r"[\"']content-security-policy(?:-report-only)?[\"']\s*(?P<separator>[:,])\s*$", re.I)


def product_repository(repository, catalog):
    if repository in NON_APPS or catalog is None:
        return False
    # The shipped Cubeage game backend is both a product and a shared layer.
    shared = {name.lower() for name in catalog["shared_layers"]} - {"cubeage/cubeage-platform"}
    return repository not in shared and any(row["repository"].lower() == repository for row in catalog["products"])


def source_path(path, architecture):
    return PurePosixPath(path).suffix in architecture.project_portability.SOURCE | {".mts", ".cts"}


def production_path(path, architecture):
    *dirs, name = path.lower().split("/")
    return (NON_PRODUCTION.isdisjoint(dirs) and not OUTPUT_FILENAME.search(name)
            and source_path(path, architecture))


def engine_path(path, architecture):
    return path.partition("/")[0] in ENGINE_ROOTS and production_path(path, architecture)


def source_literals(clean, code, suffix, architecture):
    lexical = architecture.project_portability
    spans = (lexical.rust_tokens(clean) if suffix == ".rs" else
             (("literal", m.start(), m.end()) for m in lexical.LITERAL.finditer(clean)))
    for kind, start, end in spans:
        if kind == "literal" and not code[start:end].strip():
            yield start, end


def literal_start(clean, start, end):
    # Rust raw/byte/C strings may have a prefix before the opening quote.
    return start if clean[start] in "\"'\x60" else clean.find('"', start, end)


def app_matches(clean, code, suffix, architecture):
    literals = iter(source_literals(clean, code, suffix, architecture))
    start, end = next(literals, (-1, -1))
    for match in DESTINATION.finditer(clean):
        while end <= match.start() and end >= 0:
            start, end = next(literals, (-1, -1))
        if start <= match.start() < end:
            if CSP.match(clean, literal_start(clean, start, end) + 1):
                continue
            header = CSP_HEADER.search(clean, max(0, start - 150), start)
            if header and code[header.start("separator")] == header["separator"]:
                continue
        yield match.start()


def engine_matches(clean, code, suffix, architecture):
    yield from (match.start() for match in PRIVILEGE.finditer(code))
    if suffix == ".rs":
        yield from (match.start() for match in BRAND_MODULE.finditer(code))
    for start, end in source_literals(clean, code, suffix, architecture):
        opening = literal_start(clean, start, end)
        if opening < 0:
            continue
        match = BRAND.match(clean, opening, end)
        if match and (match.end() == end or suffix == ".rs" and set(clean[match.end():end]) == {"#"}):
            yield match.start() + 1


def findings(path, text, added, architecture, *, engine=False):
    if engine:
        if not (PRIVILEGE.search(text) or BRAND.search(text) or BRAND_MODULE.search(text)):
            return
        scanner, rule = engine_matches, ENGINE_RULE
        reason = "Keep product identities and first-party privileges in caller-supplied policy; use a generic engine mechanism."
    else:
        if not DESTINATION.search(text):
            return
        scanner, rule = app_matches, APP_RULE
        reason = "Route product AI, media, comms and storage through Sylphx BaaS (api.sylphx.com), not direct providers or retired APIs."
    if architecture.source_scope.compiler_generated(text):
        return
    suffix = PurePosixPath(path).suffix
    try:
        clean, code = architecture.project_portability.views(text, suffix, architecture.source_views)
    except ValueError:
        return  # The architecture source checker owns malformed Python diagnostics.
    lines = {architecture.source_scope.lines_in(added, text, at, at)[0]
             for at in scanner(clean, code, suffix, architecture)}
    for line in sorted(lines & added):
        yield line, rule, reason
