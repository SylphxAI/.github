"""HQ #587: literal destinations in apps; hardcoded product policy in engines."""

from pathlib import PurePosixPath
import re
import tomllib

APP_RULE = "product-platform-bypass"
ENGINE_RULE = "engine-product-policy"
CRATON_RULE = "craton-purity"
CRATON = "sylphxai/craton"
ENGINES = frozenset({"sylphxai/sylphx", "sylphxai/anyagents", "sylphxai/keel"})
NON_APPS = ENGINES | {CRATON, "sylphxai/.github", "sylphxai/infra", "sylphxai/cloud"}
ENGINE_ROOTS = {"crates", "services", "kernel", "packages"}
CRATON_CORE = "craton-core"
CRATON_MEMBERS = frozenset(f"craton-{name}" for name in (
    "core", "code", "index", "flow", "logic", "num", "space", "opt", "prob", "crypto", "verify",
))
CRATON_ROOT_FILES = frozenset({"README.md", "Cargo.toml", "Cargo.lock", "LICENSE-MIT", "LICENSE-APACHE"})
CRATON_DIRS = frozenset({"crates", "arena", "benches", "docs", "scripts"})
CRATON_FORBIDDEN_DEPS = frozenset((
    "tokio", "async-std", "smol", "sqlx", "diesel", "rusqlite", "axum", "actix",
    "warp", "hyper", "reqwest", "ureq", "wgpu", "winit", "egui", "vulkano", "ash",
    "keel", "anyagents", "sylphx",
))
CRATON_BRANDS = re.compile(
    r"(?:sylphx|epiow|cubeage|ozyrix|spiron|viszy|luzzy|tachyn|pixzy|anymd|vozzy|"
    r"hypoidea|kyle|shtse8|keel|anyagents|karozy)|(?<![^\W_])(?:nutri|tryit)(?![^\W_])",
    re.I,
)
CRATON_PATENT = re.compile(
    r"(?<![^\W_])(?:US|U\.S\.|EP|WO|CN|GB|JP|KR|DE|FR|CA|AU)[ ._/-]*"
    r"(?:patent(?:\s+(?:no\.?|number))?\s*)?"
    r"[DR]?\d(?:[ ,./_-]?\d){5,12}(?:[ ._-]*[A-Z]\d?)?(?![^\W_])"
    r"|(?<![^\W_])PCT[/ _-][A-Z]{2}\d{4}[/ _-]\d{6}(?![^\W_])",
    re.I,
)
CRATON_STD = re.compile(r"\bstd\s*::|\bextern\s+crate\s+(?:r#)?std\b|\buse\b[^;]*\bstd\s*(?=as\b|[,};])")
INNER_ATTRIBUTE = re.compile(r"\s*#!\s*\[")
BRACKET = re.compile(r"[\[\]]")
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


def craton_path(path):
    parts = PurePosixPath(path).parts
    return bool(parts) and (path in CRATON_ROOT_FILES or parts[0] in CRATON_DIRS)


def _has_no_std(code):
    cursor = 0
    while attr := INNER_ATTRIBUTE.match(code, cursor):
        depth = 1
        for bracket in BRACKET.finditer(code, attr.end()):
            depth += 1 if bracket[0] == "[" else -1
            if not depth:
                if code[attr.end():bracket.start()].strip() == "no_std":
                    return True
                cursor = bracket.end()
                break
        else:
            return False
    return False


def _runtime_dep_tables(parsed, is_root):
    tables = []
    if is_root:
        ws_deps = parsed.get("workspace", {}).get("dependencies")
        if isinstance(ws_deps, dict):
            tables.append(ws_deps)
    for key in ("dependencies", "build-dependencies"):
        table = parsed.get(key)
        if isinstance(table, dict):
            tables.append(table)
    targets = parsed.get("target")
    if isinstance(targets, dict):
        for cfg in targets.values():
            if isinstance(cfg, dict):
                for key in ("dependencies", "build-dependencies"):
                    table = cfg.get(key)
                    if isinstance(table, dict):
                        tables.append(table)
    return tables


def _dep_line(text, key):
    pattern = re.compile(rf"^\s*(?:['\"]?{re.escape(key)}['\"]?)\s*=", re.M)
    match = pattern.search(text)
    return text.count("\n", 0, match.start()) + 1 if match else 1


def _forbidden_dep(name):
    low = name.lower()
    return any(low == denied or low.startswith(denied + "-") for denied in CRATON_FORBIDDEN_DEPS)


def craton_findings(path, text, _added, architecture):
    parts = PurePosixPath(path).parts
    if not parts:
        return
    if parts[0] == "crates" and len(parts) >= 2 and parts[1] not in CRATON_MEMBERS:
        yield 1, CRATON_RULE, "SylphxAI/craton is frozen at the 11 canonical 1+9+1 crates; do not add a 12th crate under crates/."
    if CRATON_BRANDS.search(path):
        yield 1, CRATON_RULE, "Keep SylphxAI/craton paths 100% brand-neutral (no group entity, product, engine, or founder identifiers)."
    if CRATON_PATENT.search(path):
        yield 1, CRATON_RULE, "Do not embed patent identifiers in SylphxAI/craton paths."
    brand_lines = {text.count("\n", 0, m.start()) + 1 for m in CRATON_BRANDS.finditer(text)}
    for line in sorted(brand_lines):
        yield line, CRATON_RULE, "Keep SylphxAI/craton 100% brand-neutral (no group entity, product, engine, or founder identifiers)."
    patent_lines = {text.count("\n", 0, m.start()) + 1 for m in CRATON_PATENT.finditer(text)}
    for line in sorted(patent_lines):
        yield line, CRATON_RULE, "Do not cite patent identifiers in SylphxAI/craton public sources; keep FTO records in internal ledgers."
    if path == "Cargo.toml" or (parts[0] == "crates" and len(parts) == 3 and parts[2] == "Cargo.toml"):
        try:
            parsed = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            yield 1, CRATON_RULE, "Malformed Cargo.toml in SylphxAI/craton."
            return
        is_root = path == "Cargo.toml"
        if is_root:
            members = parsed.get("workspace", {}).get("members", [])
            if isinstance(members, list):
                expected = {f"crates/{m}" for m in CRATON_MEMBERS}
                if set(members) != expected:
                    yield 1, CRATON_RULE, "Root Cargo.toml [workspace].members must stay frozen to the exact 11 canonical 1+9+1 crates."
        crate = parts[1] if not is_root else None
        for table in _runtime_dep_tables(parsed, is_root):
            for key, spec in table.items():
                pkg = spec.get("package", key) if isinstance(spec, dict) else key
                if not isinstance(pkg, str):
                    continue
                if _forbidden_dep(pkg):
                    yield _dep_line(text, key), CRATON_RULE, f"Forbidden Layer-0 runtime/I/O/UI/engine dependency '{pkg}' in SylphxAI/craton."
                elif crate == CRATON_CORE and pkg.startswith("craton-"):
                    yield _dep_line(text, key), CRATON_RULE, f"craton-core must have zero internal craton-* dependencies (found '{pkg}')."
                elif crate and crate != CRATON_CORE and pkg.startswith("craton-") and pkg != CRATON_CORE:
                    yield _dep_line(text, key), CRATON_RULE, f"Strict internal DAG violation: '{crate}' may only depend on 'craton-core' (found '{pkg}')."
    if parts[0] == "crates" and PurePosixPath(path).suffix == ".rs":
        _, code, _ = architecture.source_views(text, ".rs")
        if parts[2:] == ("src", "lib.rs") and not _has_no_std(code):
            yield 1, CRATON_RULE, "Every SylphxAI/craton library root (crates/*/src/lib.rs) must declare unconditional top-level #![no_std]."
        std_lines = {text.count("\n", 0, m.start()) + 1 for m in CRATON_STD.finditer(code)}
        for line in sorted(std_lines):
            yield line, CRATON_RULE, "Keep crates/**/*.rs 100% no_std with zero std:: or explicit std imports."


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
