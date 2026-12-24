"""HQ #587 / #669 / #682 / #713 / Epiow #945 / DM #20 / DM #85 / DM #1127 / DM #10590: platform boundaries, craton purity, contamination, observability SDKs, silent error & SQL conflict swallowing, Schema ⊥ Operational State migrations, zero product workloads in SylphxAI/infra, native browser sandbox/launch flag hygiene, and Hybrid PQC no-new-rsa enforcement."""

import ast
from collections import Counter
import json
from pathlib import PurePosixPath
import re
import tomllib

APP_RULE = "product-platform-bypass"
ENGINE_RULE = "engine-product-policy"
CRATON_RULE = "craton-purity"
CONTAMINATION_RULE = "retired-host-entity-contamination"
OBSERVABILITY_SDK_RULE = "no-bespoke-observability-sdk"
SILENT_SWALLOW_RULE = "no-silent-error-swallow"
CONFLICT_SWALLOW_RULE = "no-silent-conflict-swallow"
MIGRATION_STATE_RULE = "no-operational-state-in-migrations"
INFRA_WORKLOAD_RULE = "no-product-workloads-in-infra"
BROWSER_FLAGS_RULE = "no-unsafe-browser-launch-flags"
NO_NEW_RSA_RULE = "no-new-rsa"
KEEL_PROPRIETARY_RULE = "keel-proprietary-perimeter"
FAL_KEY_RULE = "no-direct-fal-key"
LEGACY_AI_COMPLETIONS_RULE = "no-legacy-ai-completions-endpoint"
CELL_SYMMETRY_RULE = "no-cell-asymmetry-drift"
RETRY_STRING_WHITELIST_RULE = "no-string-matched-retry-whitelist"
PUBLIC_SAAS_PLUMBING_RULE = "no-public-saas-plumbing-leak"
SYLPHX_REPO = "sylphxai/sylphx"
INFRA_REPO = "sylphxai/infra"
CRATON = "sylphxai/craton"
KEEL_REPO = "sylphxai/keel"
GROUP_ORGS = frozenset({"sylphxai", "epiowai", "cubeage", "ozyrixltd"})
MARK_OWNERS = frozenset({"sylphxai/readme-mark", "sylphxai/sylphx"})
CNAME_OWNERS = frozenset({"sylphxai/sylphx", "sylphxai/infra"})
SYLPHX_MONEY_OWNERS = frozenset({"sylphxai/sylphx"})
CONTAMINATION_RETIRED_HOSTS = ("api.data.sylphx.com", "api.events.sylphx.com")
CONTAMINATION_EXEMPT_DIRS = frozenset({
    "test", "tests", "__tests__", "fixtures", "__fixtures__", "testdata",
    "__mocks__", "__snapshots__", "test-support", "test-utils",
    "stories", "__stories__", ".storybook",
    "migrations", "migration", "drizzle",
    "adr", "adrs", "spec", "specs", "runbooks", "internal",
    "audits", "incidents", "postmortems", "changelog", "changelogs",
    "generated", "__generated__",
    "node_modules", "vendor", "vendored", "third_party", "third-party", "thirdparty",
    "dist", "build", "target", ".next", ".output", ".vinxi",
})
CONTAMINATION_LOCKFILES = frozenset({
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock",
    "cargo.lock", "poetry.lock", "uv.lock", "flake.lock", "gemfile.lock", "composer.lock",
})
CONTAMINATION_GUARD_PATH = re.compile(
    r"(?:^|[._-])(?:stack[._-]conformance|deny[._-]?lists?|block[._-]?lists?|"
    r"guards?|baselines?|departures|grandfather|scans?|scanners?|gitleaks|ratchets?|"
    r"(?:audit|check)[._-](?:legacy|leaks?|secrets?))(?=$|[._-])",
    re.I,
)
CONTAMINATION_TEST_OR_HISTORICAL_NAME = re.compile(
    r"(?:^test_|[._-](?:test|spec|story|stories)\."
    r"|\.(?:lock|generated|pb)\.|_generated\.|_pb2\.|\.lock$"
    r"|^(?:changelog|history|releases|incidents)(?:\.[^/]+)?$"
    r"|^adr[-_]\d+)",
    re.I,
)
CONTAMINATION_DOC_SUFFIXES = frozenset({".md", ".mdx", ".txt", ".rst", ".adoc"})
CONTAMINATION_HTML_SUFFIXES = frozenset({".html", ".htm", ".xml", ".svelte", ".vue", ".astro"})
CONTAMINATION_HASH_COMMENT_SUFFIXES = frozenset({
    ".sh", ".bash", ".zsh", ".rb", ".toml", ".yaml", ".yml", ".env",
    ".conf", ".cfg", ".ini", ".properties", ".hcl", ".tf", ".tfvars", ".graphql", ".gql",
})
CONTAMINATION_TEXT_SUFFIXES = (
    CONTAMINATION_DOC_SUFFIXES
    | CONTAMINATION_HTML_SUFFIXES
    | CONTAMINATION_HASH_COMMENT_SUFFIXES
    | frozenset({
        ".rs", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
        ".java", ".kt", ".kts", ".swift", ".dart", ".cs", ".lua", ".php",
        ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".m", ".mm",
        ".css", ".scss", ".less", ".sql", ".proto", ".json", ".jsonc",
    })
)
CONTAMINATION_NAMED_FILES = frozenset({"dockerfile", "makefile", "caddyfile", "justfile", ".env"})
CONTAMINATION_TOKEN = re.compile(
    r"(?<![a-z0-9_.-])(?P<host>api\.data\.sylphx\.com|api\.events\.sylphx\.com"
    r"|mark\.sylphx\.com|cname\.sylphx\.com)(?![a-z0-9_-]|\.[a-z0-9_.-])"
    r"|(?P<phrase>\btrading\s+as\s+sylphx\s+money\b)",
    re.I | re.ASCII,
)
HTML_COMMENT = re.compile(r"<!--[\s\S]*?-->")
SQL_TOKEN = re.compile(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*[\s\S]*?\*/")
_DENYLIST_NAME = (
    r"[A-Za-z0-9_]*(?:deny_?list|block_?list|black_?list|forbidden|banned|"
    r"disallowed|prohibited|rejected|unallowed|"
    r"retired_?(?:hosts?|domains?|urls?|origins?|patterns?|tokens?|strings?|phrases?))"
    r"[A-Za-z0-9_]*"
)
DENYLIST_ASSIGN = re.compile(rf"\b{_DENYLIST_NAME}\b(?:\s*:\s*[^=\n;]+)?\s*:?=\s*", re.I)
DENYLIST_KEY = re.compile(rf"(?:[\"']|\b){_DENYLIST_NAME}[\"']?\s*:\s*(?=[\[\{{\"'\x60])", re.I)
C_STYLE_COMMENT_LINE = re.compile(r"^\s*//(?:\s|$|[!/])")
C_FAMILY_SUFFIXES = frozenset({
    ".rs", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
    ".java", ".kt", ".kts", ".swift", ".dart", ".cs", ".php",
    ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".m", ".mm", ".proto", ".jsonc",
})
NEGATIVE_CODE_LINE = re.compile(
    r"\b(?:debug_)?assert!\s*\(\s*!"
    r"|\bassert_ne!\s*\("
    r"|\bexpect\s*\([^;\n]*\)\s*\.\s*not\s*\."
    r"|\bassert(?:NotIn|NotEqual|NotRegex|False)\s*\("
    r"|\bnot\s+in\b"
    r"|!\s*[\w.)\]]+\s*\.\s*(?:contains|includes|starts_?with|ends_?with|test|match|search)\s*\("
    r"|\b(?:refute|forbid|disallow|reject_?if)\s*\("
    r"|(?:!=|!==)\s*[\"'\x60]"
    r"|[\"'\x60]\s*(?:!=|!==)"
    r"|\bif\b[^\n]*(?:return\s+(?:Err\s*\(|false\b|False\b)|throw\s+new\b|raise\s+\w|bail!\s*\()",
    re.I,
)
DOC_PROHIBITION = re.compile(
    r"\b(?:never|do\s+not|don['’]t|must\s+not|mustn['’]t|shall\s+not|"
    r"cannot|can['’]t|forbid(?:s|den|ding)?|ban(?:s|ned|ning)?|"
    r"prohibit(?:s|ed|ing)?|disallow(?:s|ed|ing)?|denylist|blocklist|"
    r"not\s+allowed|retired\s+(?:split\s+)?(?:api\s+)?host(?:name)?s?|"
    r"cross-entity\s+(?:brand\s+)?contamination)\b",
    re.I,
)
DOC_ACTIVE_DEST = re.compile(
    r"(?:\]\(\s*(?:https?:)?//|(?:src|href)\s*=\s*[\"']?\s*(?:https?:)?//"
    r"|^\s*(?:export\s+)?[A-Z][A-Z0-9_]*\s*=)",
    re.I,
)
ENGINES = frozenset({"sylphxai/sylphx", "sylphxai/anyagents", "sylphxai/keel"})
NON_APPS = ENGINES | {CRATON, "sylphxai/.github", "sylphxai/infra", "sylphxai/cloud"}
ENGINE_ROOTS = {"crates", "services", "kernel", "packages"}
CRATON_CORE = "craton-core"
CRATON_PRIVATE_REGISTRIES = ("sylphx-private",)
CRATON_MEMBERS = frozenset(f"craton-{name}" for name in (
    "core", "code", "index", "flow", "logic", "num", "space", "opt", "prob", "crypto", "verify",
))
CRATON_ROOT_FILES = frozenset({"README.md", "Cargo.toml", "Cargo.lock", "LICENSE"})
CRATON_DIRS = frozenset({"crates", "arena", "benches", "docs", "scripts", ".github"})
CRATON_FORBIDDEN_DEPS = frozenset((
    "tokio", "async-std", "smol", "sqlx", "diesel", "rusqlite", "axum", "actix",
    "warp", "hyper", "reqwest", "ureq", "wgpu", "winit", "egui", "vulkano", "ash",
    "keel", "anyagents", "sylphx",
))
# DM #20: SylphxAI/craton is strictly closed-source proprietary (owned by Sylphx Limited);
# allow Sylphx / Sylphx Limited / SylphxAI/craton ownership text while keeping crates and
# perimeter free of downstream product/JV/founder/engine names and patent numbers.
CRATON_BRANDS = re.compile(
    r"(?:epiow|cubeage|ozyrix|spiron|viszy|luzzy|tachyn|pixzy|anymd|vozzy|"
    r"hypoidea|kyle|shtse8|keel|anyagents|karozy)|(?<![^\W_])(?:nutri|tryit)(?![^\W_])",
    re.I,
)
CRATON_OSS_LICENSE_FILE = re.compile(r"^license[-_.](?:mit|apache)(?:\.[^/]+)?$", re.I)
CRATON_OSS_LICENSE = re.compile(r"\b(?:MIT|Apache[-_ ]?2(?:\.0)?)\b", re.I)
CRATON_PUBLISH_WORKFLOW = re.compile(
    r"\bcargo\s+(?:\+\S+\s+)?publish\b|\bcrates\.io\b|\bcrates-io-auth-action\b|--registry(?:=|\s+)crates-io\b",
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

OBSERVABILITY_MANIFESTS = frozenset({"package.json", "cargo.toml", "pyproject.toml"})
NON_APP_MANIFEST_DIRS = NON_PRODUCTION | frozenset({
    "test", "tests", "__tests__", "fixtures", "__fixtures__", "testdata",
    "__mocks__", "__snapshots__", "test-support", "test-utils", ".storybook",
    "node_modules", "vendor", "vendored", "third_party", "third-party", "thirdparty",
    "dist", "build", "target", ".next", ".output", ".vinxi", "examples",
})
OBSERVABILITY_SDK_PREFIXES = (
    "@sentry/", "@datadog/", "@bugsnag/", "@newrelic/", "@amplitude/", "@posthog/",
)
OBSERVABILITY_SDK_BASES = (
    "sentry", "posthog", "datadog", "dd-trace", "ddtrace",
    "newrelic", "bugsnag", "logrocket", "mixpanel", "amplitude",
)
OBSERVABILITY_SDK_EXACT = frozenset({"@vercel/analytics", "@vercel/speed-insights"})
PEP508_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")

JS_SWALLOW_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
SILENT_SWALLOW_SUFFIXES = JS_SWALLOW_SUFFIXES | frozenset({".py", ".rs"})
SILENT_SWALLOW_EXEMPT_DIRS = NON_APP_MANIFEST_DIRS | frozenset({
    "test_support", "test_utils", "spec", "specs", "bench", "benches", "benchmarks",
})
SILENT_SWALLOW_EXEMPT_NAME = re.compile(
    r"(?:^test_|[._-](?:tests?|spec|story|stories|generated|pb|mock|mocks|fixture|fixtures)\."
    r"|_generated\.|_pb2\.|\.d\.[cm]?ts$)",
    re.I,
)
COMMENT_WORD = re.compile(r"[A-Za-z0-9]")
JS_EMPTY_CATCH = re.compile(r"(?<![.\w$])catch\s*(?:\(\s*[^()\s][^()]*\))?\s*\{(?P<body>\s*)\}")
JS_SILENT_DOT_CATCH = re.compile(
    r"\??\.\s*catch\s*\(\s*(?:"
    r"(?:async\s+)?(?:\([^()]*\)|[A-Za-z_$][\w$]*)\s*=>\s*(?:\{(?P<body1>\s*)\}|(?P<ret>undefined|void\s+0)\b)"
    r"|(?:async\s+)?function\s*(?:[A-Za-z_$][\w$]*)?\s*\([^()]*\)\s*\{(?P<body2>\s*)\}"
    r")\s*\)"
)
RS_JSON_UNWRAP_NULL = re.compile(
    r"\.\s*json\s*(?:::\s*<[^;{}()]*>)?\s*\(\s*\)\s*\.\s*await\s*\.\s*"
    r"(?:unwrap_or\s*\(\s*(?:(?:serde_json\s*::\s*)?Value\s*::\s*Null)\s*\)"
    r"|unwrap_or_else\s*\(\s*\|\s*[^|{}]*\|\s*(?:(?:serde_json\s*::\s*)?Value\s*::\s*Null)\s*\))"
)
RS_RECV_LAGGED_SILENT = re.compile(
    r"\b(?:Try)?RecvError\s*::\s*Lagged\s*\([^()]*\)"
    r"(?:\s*\))*"
    r"(?:\s*\|\s*[^\n=>;{}]+)?"
    r"\s*=>\s*"
    r"(?:\{\s*(?:continue(?:\s+'[A-Za-z_]\w*)?\s*;?\s*)?\}"
    r"|(?:\(\s*\)|continue(?:\s+'[A-Za-z_]\w*)?)(?=\s*(?:,|}|;|$)))"
)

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
    deny_spans = _denylist_spans(clean, code, architecture.source_scope)
    for match in DESTINATION.finditer(clean):
        while end <= match.start() and end >= 0:
            start, end = next(literals, (-1, -1))
        if any(s <= match.start() < e for s, e in deny_spans):
            continue
        line_start = clean.rfind("\n", 0, match.start()) + 1
        line_end = clean.find("\n", match.end())
        line_text = clean[line_start:len(clean) if line_end < 0 else line_end]
        if NEGATIVE_CODE_LINE.search(line_text):
            continue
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
    return bool(parts) and (
        path in CRATON_ROOT_FILES
        or parts[0] in CRATON_DIRS
        or bool(CRATON_OSS_LICENSE_FILE.match(parts[-1]))
    )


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


def _valid_craton_workspace_publish(value):
    return value is False or value == list(CRATON_PRIVATE_REGISTRIES)


def _root_craton_publish_valid(root_toml_text):
    if not isinstance(root_toml_text, str) or not root_toml_text.strip():
        return False
    try:
        root_parsed = tomllib.loads(root_toml_text)
    except tomllib.TOMLDecodeError:
        return False
    wp = root_parsed.get("workspace", {}).get("package")
    return isinstance(wp, dict) and "publish" in wp and _valid_craton_workspace_publish(wp["publish"])


def craton_findings(path, text, _added, architecture, root_toml_text=None):
    parts = PurePosixPath(path).parts
    if not parts:
        return
    if CRATON_OSS_LICENSE_FILE.match(parts[-1]):
        yield 1, CRATON_RULE, "SylphxAI/craton is strictly closed-source proprietary (DM #20); remove MIT/Apache license files and keep only root LICENSE."
    if parts[0] == "crates" and len(parts) >= 2 and parts[1] not in CRATON_MEMBERS:
        yield 1, CRATON_RULE, "SylphxAI/craton is frozen at the 11 canonical 1+9+1 crates; do not add a 12th crate under crates/."
    is_craton_guard = parts[0] == "scripts" and any(
        CONTAMINATION_GUARD_PATH.search(part) or "purity" in part.lower() for part in parts
    )
    if CRATON_BRANDS.search(path):
        yield 1, CRATON_RULE, "Keep SylphxAI/craton paths free of downstream product, JV, founder, or engine identifiers."
    if CRATON_PATENT.search(path):
        yield 1, CRATON_RULE, "Do not embed patent identifiers in SylphxAI/craton paths."
    if not is_craton_guard:
        brand_lines = {text.count("\n", 0, m.start()) + 1 for m in CRATON_BRANDS.finditer(text)}
        for line in sorted(brand_lines):
            yield line, CRATON_RULE, "Keep SylphxAI/craton free of downstream product, JV, founder, or engine identifiers."
        patent_lines = {text.count("\n", 0, m.start()) + 1 for m in CRATON_PATENT.finditer(text)}
        for line in sorted(patent_lines):
            yield line, CRATON_RULE, "Do not cite patent identifiers in SylphxAI/craton sources; keep FTO records in internal ledgers."
    if parts[:2] == (".github", "workflows") and PurePosixPath(path).suffix.lower() in {".yml", ".yaml"}:
        clean_yml, _ = architecture.project_portability.views(text, ".yaml", architecture.source_views)
        pub_lines = {clean_yml.count("\n", 0, m.start()) + 1 for m in CRATON_PUBLISH_WORKFLOW.finditer(clean_yml)}
        for line in sorted(pub_lines):
            yield line, CRATON_RULE, "SylphxAI/craton is strictly closed-source proprietary (DM #20); forbid cargo publish and crates.io workflows."
    if parts[-1] == "Cargo.toml":
        try:
            parsed = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            yield 1, CRATON_RULE, "Malformed Cargo.toml in SylphxAI/craton."
            return
        is_root = path == "Cargo.toml"
        is_member = parts[0] == "crates" and len(parts) == 3
        for section_name, section in (
            ("workspace.package", parsed.get("workspace", {}).get("package")),
            ("package", parsed.get("package")),
        ):
            if not isinstance(section, dict):
                continue
            lic = section.get("license")
            if isinstance(lic, str) and CRATON_OSS_LICENSE.search(lic):
                yield _dep_line(text, "license"), CRATON_RULE, f"SylphxAI/craton is strictly closed-source proprietary (DM #20); forbid OSS license '{lic}' in [{section_name}]."
            lic_file = section.get("license-file")
            if isinstance(lic_file, str) and CRATON_OSS_LICENSE_FILE.match(PurePosixPath(lic_file).name):
                yield _dep_line(text, "license-file"), CRATON_RULE, f"SylphxAI/craton is strictly closed-source proprietary (DM #20); forbid OSS license-file '{lic_file}' in [{section_name}]."
            if section_name == "workspace.package" and "publish" in section and not _valid_craton_workspace_publish(section["publish"]):
                yield _dep_line(text, "publish"), CRATON_RULE, "SylphxAI/craton [workspace.package].publish must be false or [\"sylphx-private\"] (DM #20 closed-source proprietary)."
        if is_root:
            wp = parsed.get("workspace", {}).get("package")
            if isinstance(wp, dict) and "publish" not in wp:
                yield 1, CRATON_RULE, "SylphxAI/craton root [workspace.package] must explicitly set publish = false or [\"sylphx-private\"] (DM #20 closed-source proprietary)."
        pkg_table = parsed.get("package")
        if isinstance(pkg_table, dict) and parts[0] == "arena":
            if pkg_table.get("publish") is not False:
                line = _dep_line(text, "publish") if "publish" in pkg_table else 1
                yield line, CRATON_RULE, "SylphxAI/craton arena crate must explicitly set publish = false under [package] (DM #20 closed-source proprietary)."
        elif isinstance(pkg_table, dict) and is_member:
            pub = pkg_table.get("publish")
            inherited_ok = pub == {"workspace": True} and _root_craton_publish_valid(root_toml_text)
            if pub is not False and not inherited_ok:
                line = _dep_line(text, "publish") if "publish" in pkg_table else 1
                yield line, CRATON_RULE, "Every SylphxAI/craton member crate must set publish = false or publish.workspace = true (with root [workspace.package].publish = false or [\"sylphx-private\"]) under [package] (DM #20 closed-source proprietary)."
        if is_root or is_member:
            if is_root:
                members = parsed.get("workspace", {}).get("members", [])
                if isinstance(members, list):
                    expected = {f"crates/{m}" for m in CRATON_MEMBERS}
                    if set(members) != expected:
                        yield 1, CRATON_RULE, "Root Cargo.toml [workspace].members must stay frozen to the exact 11 canonical 1+9+1 crates."
            crate = parts[1] if is_member else None
            for table in _runtime_dep_tables(parsed, is_root):
                for key, spec in table.items():
                    pkg = spec.get("package", key) if isinstance(spec, dict) else key
                    if not isinstance(pkg, str):
                        continue
                    if _forbidden_dep(pkg):
                        yield _dep_line(text, key), CRATON_RULE, f"Forbidden Layer-0 runtime/I/O/UI/engine dependency '{pkg}' in SylphxAI/craton."
                    elif crate and pkg.startswith("craton-"):
                        owners = architecture.source_scope.load_sibling("craton_dag").OWNERS
                        if crate == CRATON_CORE or (pkg != CRATON_CORE and pkg not in owners.get(crate, ())):
                            yield _dep_line(text, key), CRATON_RULE, f"Strict internal DAG violation: '{crate}' cannot depend on '{pkg}'."
    if parts[0] == "crates" and PurePosixPath(path).suffix == ".rs":
        _, code, _ = architecture.source_views(text, ".rs")
        if parts[2:] == ("src", "lib.rs") and not _has_no_std(code):
            yield 1, CRATON_RULE, "Every SylphxAI/craton library root (crates/*/src/lib.rs) must declare unconditional top-level #![no_std]."
        std_lines = {text.count("\n", 0, m.start()) + 1 for m in CRATON_STD.finditer(code)}
        for line in sorted(std_lines):
            yield line, CRATON_RULE, "Keep crates/**/*.rs 100% no_std with zero std:: or explicit std imports."


def contamination_path(path):
    low = path.lower()
    if (low.startswith((".github/actions/stack-conformance/",
                        ".github/actions/literal-address-guard/",
                        ".github/actions/auth-surface-guard/",
                        ".github/stack-departures.d/"))
            or low == ".github/stack-departures.txt"):
        return False
    parts = low.split("/")
    *dirs, name = parts
    if CONTAMINATION_EXEMPT_DIRS.intersection(dirs) or name in CONTAMINATION_LOCKFILES:
        return False
    p = PurePosixPath(name)
    if p.stem in {"test", "tests"} or CONTAMINATION_TEST_OR_HISTORICAL_NAME.search(name):
        return False
    if any(CONTAMINATION_GUARD_PATH.search(part) for part in parts):
        return False
    return (p.suffix in CONTAMINATION_TEXT_SUFFIXES
            or name in CONTAMINATION_NAMED_FILES
            or name.startswith((".env.", "dockerfile.")))


def _blank_regex(text, pattern, source_scope):
    parts, last = [], 0
    for match in pattern.finditer(text):
        parts.append(text[last:match.start()])
        parts.append(source_scope.blank(match.group()))
        last = match.end()
    return text if not parts else "".join(parts) + text[last:]


def _mask_sql(text, source_scope):
    clean_parts, code_parts = [], []
    last_clean = last_code = 0
    for match in SQL_TOKEN.finditer(text):
        start, end, val = match.start(), match.end(), match.group()
        masked = source_scope.blank(val)
        code_parts.append(text[last_code:start])
        code_parts.append(masked)
        last_code = end
        if val.startswith(("--", "/*")):
            clean_parts.append(text[last_clean:start])
            clean_parts.append(masked)
            last_clean = end
    code = text if not code_parts else "".join(code_parts) + text[last_code:]
    clean = text if not clean_parts else "".join(clean_parts) + text[last_clean:]
    return clean, code


def _contamination_views(path, text, architecture):
    p = PurePosixPath(path.lower())
    suffix, name = p.suffix, p.name
    scope = architecture.source_scope
    if suffix in CONTAMINATION_DOC_SUFFIXES:
        return _blank_regex(text, HTML_COMMENT, scope), "", True
    if suffix in CONTAMINATION_HTML_SUFFIXES:
        clean = _blank_regex(text, HTML_COMMENT, scope)
        code = _blank_regex(clean, architecture.project_portability.LITERAL, scope)
        return clean, code, False
    if suffix == ".sql":
        clean, code = _mask_sql(text, scope)
        return clean, code, False
    if suffix == ".json":
        code = _blank_regex(text, architecture.project_portability.LITERAL, scope)
        return text, code, False
    if suffix in CONTAMINATION_HASH_COMMENT_SUFFIXES or name in CONTAMINATION_NAMED_FILES or name.startswith((".env.", "dockerfile.")):
        clean, code = architecture.project_portability.views(text, ".sh", architecture.source_views)
        return clean, code, False
    view_suffix = ".ts" if suffix in {".jsonc", ".mts", ".cts", ".css", ".scss", ".less", ".proto"} else suffix
    clean, code = architecture.project_portability.views(text, view_suffix, architecture.source_views)
    return clean, code, False


def _denylist_spans(clean, code, source_scope):
    spans = []
    bracket_source = code if code else clean
    pairs = {"(": ")", "[": "]", "{": "}"}
    for pattern in (DENYLIST_ASSIGN, DENYLIST_KEY):
        for match in pattern.finditer(clean):
            line_end = clean.find("\n", match.end())
            if line_end < 0:
                line_end = len(clean)
            end = line_end
            for idx in range(match.end(), line_end):
                ch = bracket_source[idx]
                if ch == ";":
                    end = idx + 1
                    break
                if ch in pairs:
                    closed = source_scope.balanced_end(bracket_source, idx + 1, ch, pairs[ch])
                    end = closed if closed is not None else line_end
                    break
            spans.append((match.start(), end))
    return spans


def _in_csp_literal(clean, code, suffix, pos, architecture):
    for start, end in source_literals(clean, code, suffix, architecture):
        if end <= pos:
            continue
        if start > pos:
            break
        if CSP.match(clean, literal_start(clean, start, end) + 1):
            return True
        header = CSP_HEADER.search(clean, max(0, start - 150), start)
        if header and code[header.start("separator")] == header["separator"]:
            return True
    return False


def _contamination_reason(token, is_phrase):
    if is_phrase:
        return (f"Cross-entity legal/brand contamination '{token}' is banned; "
                "use the customer-facing legal entity's own registered name.")
    if token in CONTAMINATION_RETIRED_HOSTS:
        return f"Retired split API hostname '{token}' is banned; route through unified 'api.sylphx.com' instead."
    if token == "cname.sylphx.com":
        return ("Internal platform CNAME target 'cname.sylphx.com' is banned outside SylphxAI/sylphx and "
                "SylphxAI/infra; never expose Sylphx plumbing across entities or products.")
    return ("Cross-entity brand contamination 'mark.sylphx.com' is banned outside SylphxAI's own Mark/org "
            "surfaces; use this product's own assets.")


def contamination_findings(path, text, added, architecture, *, repository=""):
    repo = repository.lower()
    owner, sep, name = repo.partition("/")
    if not sep or not name or owner not in GROUP_ORGS or not added:
        return
    lower = text.lower()
    if "sylphx.com" not in lower and "sylphx money" not in lower:
        return
    if architecture.source_scope.compiler_generated(text):
        return
    try:
        clean, code, is_doc = _contamination_views(path, text, architecture)
    except ValueError:
        return
    if not CONTAMINATION_TOKEN.search(clean):
        return
    in_dot_github = ".github" in path.lower().split("/")[:-1]
    deny_spans = () if is_doc else _denylist_spans(clean, code, architecture.source_scope)
    suffix = PurePosixPath(path).suffix
    emitted = set()
    for match in CONTAMINATION_TOKEN.finditer(clean):
        is_phrase = match.group("phrase") is not None
        token = "trading as Sylphx Money" if is_phrase else match.group("host").lower()
        if token == "mark.sylphx.com":
            if in_dot_github or repo in MARK_OWNERS or (repo == "sylphxai/.github" and path.lower() == "profile/readme.md"):
                continue
        elif token == "cname.sylphx.com":
            if in_dot_github or repo in CNAME_OWNERS:
                continue
        elif is_phrase:
            if in_dot_github or repo in SYLPHX_MONEY_OWNERS:
                continue
        line = clean.count("\n", 0, match.start()) + 1
        if line not in added:
            continue
        if any(s <= match.start() < e for s, e in deny_spans):
            continue
        line_start = clean.rfind("\n", 0, match.start()) + 1
        line_end = clean.find("\n", match.end())
        line_text = clean[line_start:len(clean) if line_end < 0 else line_end]
        if is_doc:
            active_dest = bool(DOC_ACTIVE_DEST.search(line_text))
            if not active_dest and (DOC_PROHIBITION.search(line_text) or NEGATIVE_CODE_LINE.search(line_text)):
                continue
        else:
            if suffix.lower() in C_FAMILY_SUFFIXES and C_STYLE_COMMENT_LINE.match(line_text):
                continue
            if NEGATIVE_CODE_LINE.search(line_text):
                continue
            if token in CONTAMINATION_RETIRED_HOSTS and code and _in_csp_literal(clean, code, suffix, match.start(), architecture):
                continue
        key = (line, token)
        if key not in emitted:
            emitted.add(key)
            yield line, CONTAMINATION_RULE, _contamination_reason(token, is_phrase)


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


def observability_app_repository(repository):
    repo = repository.lower()
    owner, sep, name = repo.partition("/")
    return bool(sep and name and owner in GROUP_ORGS and repo not in NON_APPS)


def observability_manifest_path(path):
    *dirs, name = path.lower().split("/")
    return name in OBSERVABILITY_MANIFESTS and NON_APP_MANIFEST_DIRS.isdisjoint(dirs)


def _is_forbidden_observability_sdk(pkg):
    if not isinstance(pkg, str):
        return False
    low = pkg.strip().lower().replace("_", "-")
    if not low:
        return False
    if low in OBSERVABILITY_SDK_EXACT:
        return True
    if any(low.startswith(prefix) for prefix in OBSERVABILITY_SDK_PREFIXES):
        return True
    return any(low == base or low.startswith(base + "-") for base in OBSERVABILITY_SDK_BASES)


def _npm_alias_target(spec):
    if not isinstance(spec, str) or not spec.startswith("npm:"):
        return None
    rest = spec[4:].strip()
    if rest.startswith("@"):
        slash = rest.find("/")
        if slash < 0:
            return rest
        at = rest.find("@", slash + 1)
        return rest[:at] if at >= 0 else rest
    return rest.split("@", 1)[0]


def _manifest_observability_sdks(name, text):
    if not text:
        return []
    found = []
    if name == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return []
        if not isinstance(data, dict):
            return []
        for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
            table = data.get(section)
            if not isinstance(table, dict):
                continue
            for key, spec in table.items():
                if _is_forbidden_observability_sdk(key):
                    found.append((key, key.strip().lower()))
                    continue
                target = _npm_alias_target(spec)
                if target and _is_forbidden_observability_sdk(target):
                    found.append((key, target.strip().lower()))
        return found
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    if name == "cargo.toml":
        tables = []
        ws_deps = (data.get("workspace") or {}).get("dependencies") if isinstance(data.get("workspace"), dict) else None
        if isinstance(ws_deps, dict):
            tables.append(ws_deps)
        for section in ("dependencies", "dev-dependencies", "build-dependencies"):
            table = data.get(section)
            if isinstance(table, dict):
                tables.append(table)
        targets = data.get("target")
        if isinstance(targets, dict):
            for cfg in targets.values():
                if isinstance(cfg, dict):
                    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
                        table = cfg.get(section)
                        if isinstance(table, dict):
                            tables.append(table)
        for table in tables:
            for key, spec in table.items():
                pkg = spec.get("package", key) if isinstance(spec, dict) else key
                if isinstance(pkg, str) and _is_forbidden_observability_sdk(pkg):
                    found.append((key, pkg.strip().lower().replace("_", "-")))
                elif _is_forbidden_observability_sdk(key):
                    found.append((key, key.strip().lower().replace("_", "-")))
        return found
    # pyproject.toml
    dep_items = []
    project = data.get("project")
    if isinstance(project, dict):
        deps = project.get("dependencies")
        if isinstance(deps, list):
            dep_items.extend(deps)
        opt = project.get("optional-dependencies")
        if isinstance(opt, dict):
            for group in opt.values():
                if isinstance(group, list):
                    dep_items.extend(group)
    dep_groups = data.get("dependency-groups")
    if isinstance(dep_groups, dict):
        for group in dep_groups.values():
            if isinstance(group, list):
                dep_items.extend(group)
    tool = data.get("tool")
    if isinstance(tool, dict):
        uv = tool.get("uv")
        if isinstance(uv, dict) and isinstance(uv.get("dev-dependencies"), list):
            dep_items.extend(uv["dev-dependencies"])
        poetry = tool.get("poetry")
        if isinstance(poetry, dict):
            for section in ("dependencies", "dev-dependencies"):
                table = poetry.get(section)
                if isinstance(table, dict):
                    dep_items.extend(table.keys())
            groups = poetry.get("group")
            if isinstance(groups, dict):
                for group in groups.values():
                    if isinstance(group, dict) and isinstance(group.get("dependencies"), dict):
                        dep_items.extend(group["dependencies"].keys())
    for item in dep_items:
        if not isinstance(item, str):
            continue
        match = PEP508_NAME.match(item)
        if match and _is_forbidden_observability_sdk(match.group(1)):
            raw = match.group(1)
            found.append((raw, raw.lower().replace("_", "-")))
    return found


def _manifest_dep_line(name, text, token, added):
    if name == "package.json":
        pattern = re.compile(rf'^\s*"{re.escape(token)}"\s*:', re.M)
    elif name == "cargo.toml":
        pattern = re.compile(
            rf'^\s*[\'"]?{re.escape(token)}[\'"]?\s*=|\bpackage\s*=\s*[\'"]{re.escape(token)}[\'"]',
            re.M,
        )
    else:
        pattern = re.compile(
            rf'[\'"]\s*{re.escape(token)}(?=[\s\[=<>!~;,\'"]|$)|^\s*[\'"]?{re.escape(token)}[\'"]?\s*=',
            re.M | re.I,
        )
    matches = [text.count("\n", 0, m.start()) + 1 for m in pattern.finditer(text)]
    for line in matches:
        if line in added:
            return line
    return matches[0] if matches else (min(added) if added else 1)


def observability_sdk_findings(path, text, old, added):
    if not added:
        return
    name = PurePosixPath(path).name.lower()
    if name not in OBSERVABILITY_MANIFESTS:
        return
    head_deps = _manifest_observability_sdks(name, text)
    if not head_deps:
        return
    old_counts = Counter(pkg for _, pkg in _manifest_observability_sdks(name, old)) if old else Counter()
    growth = Counter(pkg for _, pkg in head_deps) - old_counts
    if not growth:
        return
    emitted = set()
    for token, pkg in head_deps:
        if not growth[pkg]:
            continue
        line = _manifest_dep_line(name, text, token, added)
        growth[pkg] -= 1
        key = (line, pkg)
        if key not in emitted:
            emitted.add(key)
            yield line, OBSERVABILITY_SDK_RULE, (
                f"Third-party observability/analytics SDK '{pkg}' is forbidden in product apps (HQ #682); "
                "use upstream Sylphx Observe, Keel, or Sylphx Signal instead."
            )


def silent_swallow_path(path):
    low = path.lower()
    if low.startswith(".github/actions/stack-conformance/"):
        return False
    *dirs, name = low.split("/")
    if SILENT_SWALLOW_EXEMPT_DIRS.intersection(dirs):
        return False
    if any(d.endswith(("_tests", "-tests", "_test", "-test")) for d in dirs):
        return False
    p = PurePosixPath(name)
    if p.suffix not in SILENT_SWALLOW_SUFFIXES:
        return False
    return p.stem not in {"test", "tests"} and not SILENT_SWALLOW_EXEMPT_NAME.search(name)


def _has_explanatory_comment(text, comments, start, end):
    for cs, ce in comments:
        if ce <= start:
            continue
        if cs >= end:
            break
        if cs >= start and ce <= end:
            raw = text[cs:ce]
            if raw.startswith("/*") and raw.endswith("*/"):
                body = raw[2:-2]
            elif raw.startswith("//"):
                body = raw[2:]
            elif raw.startswith("#"):
                body = raw[1:]
            else:
                body = raw
            if COMMENT_WORD.search(body):
                return True
    return False


def _line_end(text, pos):
    end = text.find("\n", pos)
    return len(text) if end < 0 else end


def silent_swallow_findings(path, text, added, architecture):
    if not added or architecture.source_scope.compiler_generated(text):
        return
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in JS_SWALLOW_SUFFIXES:
        if "catch" not in text:
            return
        try:
            _, code, comments = architecture.source_views(text, ".ts")
        except ValueError:
            return
        emitted = set()
        for match in JS_EMPTY_CATCH.finditer(code):
            if not code[:match.start()].rstrip().endswith("}"):
                continue
            line, touched = architecture.source_scope.lines_in(added, text, match.start(), match.end())
            if not touched:
                continue
            if _has_explanatory_comment(text, comments, match.start("body"), _line_end(text, match.end())):
                continue
            reason = ("Empty catch block silently swallows errors (HQ #682); log/rethrow the error or "
                      "document intentional best-effort handling with an inline comment.")
            if (line, reason) not in emitted:
                emitted.add((line, reason))
                yield line, SILENT_SWALLOW_RULE, reason
        for match in JS_SILENT_DOT_CATCH.finditer(code):
            line, touched = architecture.source_scope.lines_in(added, text, match.start(), match.end())
            if not touched:
                continue
            if match.group("body1") is not None:
                comment_start = match.start("body1")
            elif match.group("body2") is not None:
                comment_start = match.start("body2")
            else:
                comment_start = match.end()
            if _has_explanatory_comment(text, comments, comment_start, _line_end(text, match.end())):
                continue
            reason = ("Silent promise .catch() handler swallows rejections (HQ #682); log/handle the "
                      "rejection or document intentional best-effort handling with an inline comment.")
            if (line, reason) not in emitted:
                emitted.add((line, reason))
                yield line, SILENT_SWALLOW_RULE, reason
        return
    if suffix == ".py":
        if "except" not in text or "pass" not in text:
            return
        try:
            tree = ast.parse(text)
            _, _, comments = architecture.source_views(text, ".py")
        except (SyntaxError, ValueError):
            return
        lines_raw = text.splitlines(keepends=True)
        offsets = [0]
        for raw_line in lines_raw:
            offsets.append(offsets[-1] + len(raw_line))
        emitted = set()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.ExceptHandler) and len(node.body) == 1 and isinstance(node.body[0], ast.Pass)):
                continue
            first_line = node.lineno
            last_line = node.body[0].end_lineno or node.body[0].lineno
            if not any(ln in added for ln in range(first_line, last_line + 1)):
                continue
            span_start = offsets[first_line - 1]
            span_end = offsets[last_line]
            if _has_explanatory_comment(text, comments, span_start, span_end):
                continue
            if first_line not in emitted:
                emitted.add(first_line)
                yield first_line, SILENT_SWALLOW_RULE, (
                    "Silent 'except ...: pass' swallows exceptions (HQ #682); log/re-raise the error "
                    "or document intentional best-effort handling with an inline comment."
                )
        return
    if suffix == ".rs":
        if "unwrap_or" not in text and "Lagged" not in text:
            return
        try:
            _, code, _ = architecture.source_views(text, ".rs")
        except ValueError:
            return
        emitted = set()
        for match in RS_JSON_UNWRAP_NULL.finditer(code):
            line, touched = architecture.source_scope.lines_in(added, text, match.start(), match.end())
            if not touched:
                continue
            reason = ("Avoid silently collapsing HTTP .json().await parse errors into Value::Null (HQ #682); "
                      "log or propagate the parse failure explicitly.")
            if (line, reason) not in emitted:
                emitted.add((line, reason))
                yield line, SILENT_SWALLOW_RULE, reason
        for match in RS_RECV_LAGGED_SILENT.finditer(code):
            line, touched = architecture.source_scope.lines_in(added, text, match.start(), match.end())
            if not touched:
                continue
            reason = ("Avoid silently ignoring broadcast RecvError::Lagged(_) without logging, counting, "
                      "or resyncing dropped messages (HQ #682).")
            if (line, reason) not in emitted:
                emitted.add((line, reason))
                yield line, SILENT_SWALLOW_RULE, reason


CONFLICT_SWALLOW_SUFFIXES = frozenset({
    ".sql", ".rs", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
})
SENSITIVE_LEDGER_TABLE = re.compile(
    r"(?:ledger|journal_entr|posting|payment|invoice|billing|charge|refund|payout|settlement|"
    r"entitlement|subscription|credit|wallet|balance|quota|usage_hold|budget_lease|reservation|outbox)",
    re.I | re.ASCII,
)
SQL_ON_CONFLICT_DO_NOTHING = re.compile(
    r"\bINSERT\s+INTO\s+(?:[\"'`]?[A-Za-z_][A-Za-z0-9_]*[\"'`]?\s*\.\s*)?[\"'`]?(?P<table>[A-Za-z_][A-Za-z0-9_]*)[\"'`]?\b"
    r"[^;]{0,1200}?\bON\s+CONFLICT\b[^;]{0,240}?(?P<do_nothing>\bDO\s+NOTHING\b)",
    re.I | re.S,
)
SQL_INSERT_IGNORE = re.compile(
    r"\b(?P<ignore>INSERT\s+(?:OR\s+)?IGNORE)\s+INTO\s+"
    r"(?:[\"'`]?[A-Za-z_][A-Za-z0-9_]*[\"'`]?\s*\.\s*)?[\"'`]?(?P<table>[A-Za-z_][A-Za-z0-9_]*)[\"'`]?\b",
    re.I | re.S,
)
SQL_RETURNING_TAIL = re.compile(r"^\s*(?:RETURNING\b)", re.I)
SQL_COMMENT = re.compile(r"--[^\n]*|/\*[\s\S]*?\*/")
CONFLICT_WAIVER = re.compile(r"(?:--|//|#)\s*conflict-swallow-safe:\s*\S", re.I)


def conflict_swallow_path(path):
    low = path.lower()
    if low.startswith(".github/actions/stack-conformance/"):
        return False
    *dirs, name = low.split("/")
    if SILENT_SWALLOW_EXEMPT_DIRS.intersection(dirs):
        return False
    if any(d.endswith(("_tests", "-tests", "_test", "-test")) for d in dirs):
        return False
    p = PurePosixPath(name)
    if p.suffix not in CONFLICT_SWALLOW_SUFFIXES:
        return False
    return p.stem not in {"test", "tests"} and not SILENT_SWALLOW_EXEMPT_NAME.search(name)


def _mask_sql_comments(text):
    return SQL_COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def _has_conflict_waiver(lines_raw, line):
    for idx in (line - 1, line - 2):
        if 0 <= idx < len(lines_raw) and CONFLICT_WAIVER.search(lines_raw[idx]):
            return True
    return False


def conflict_swallow_findings(path, text, added, architecture):
    """Forbid silent ON CONFLICT DO NOTHING / INSERT IGNORE without RETURNING on ledger/entitlement/outbox tables (HQ #713)."""
    if not added or architecture.source_scope.compiler_generated(text):
        return
    low = text.lower()
    if "conflict" not in low and "ignore" not in low:
        return
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".sql":
        clean = _mask_sql_comments(text)
    else:
        view_suffix = ".ts" if suffix in JS_SWALLOW_SUFFIXES else suffix
        try:
            clean, _, _ = architecture.source_views(text, view_suffix)
        except ValueError:
            return
    lines_raw = text.splitlines()
    emitted = set()
    for match in SQL_ON_CONFLICT_DO_NOTHING.finditer(clean):
        table = match.group("table")
        if not SENSITIVE_LEDGER_TABLE.search(table):
            continue
        # Ensure we didn't bridge across a separate INSERT statement.
        between = clean[match.start() + 6:match.start("do_nothing")]
        if re.search(r"\bINSERT\s+INTO\b", between, re.I):
            continue
        # Allow explicit RETURNING (caller inspects returned row to distinguish replay vs conflict).
        tail = clean[match.end("do_nothing"):match.end("do_nothing") + 160]
        if SQL_RETURNING_TAIL.match(tail):
            continue
        line, touched = architecture.source_scope.lines_in(added, text, match.start("do_nothing"), match.end("do_nothing"))
        if not touched or _has_conflict_waiver(lines_raw, line):
            continue
        key = (line, table.lower())
        if key not in emitted:
            emitted.add(key)
            yield line, CONFLICT_SWALLOW_RULE, (
                f"Silent 'ON CONFLICT DO NOTHING' without RETURNING on '{table}' can mask conflicting ledger/entitlement "
                "mutations (HQ #713, R&D Std 2 A10/A11); inspect RETURNING / conflict payload explicitly or document "
                "content-addressed dedup with 'conflict-swallow-safe: <reason>'."
            )
    for match in SQL_INSERT_IGNORE.finditer(clean):
        table = match.group("table")
        if not SENSITIVE_LEDGER_TABLE.search(table):
            continue
        line, touched = architecture.source_scope.lines_in(added, text, match.start("ignore"), match.end("ignore"))
        if not touched or _has_conflict_waiver(lines_raw, line):
            continue
        key = (line, table.lower())
        if key not in emitted:
            emitted.add(key)
            yield line, CONFLICT_SWALLOW_RULE, (
                f"Silent 'INSERT IGNORE' on '{table}' can hide ledger/entitlement constraint or payload conflicts "
                "(HQ #713, R&D Std 2 A10/A11); fail loudly on conflict or handle explicit conflict detection."
            )


MIGRATION_STATE_DIRS = frozenset({"migrations", "migration", "migrations_pg", "drizzle"})
MIGRATION_STATE_EXEMPT_DIRS = frozenset({
    "test", "tests", "__tests__", "fixtures", "__fixtures__", "testdata",
    "__mocks__", "__snapshots__", "test-support", "test-utils", "test_support", "test_utils",
    "examples", "node_modules", "vendor", "vendored", "third_party", "third-party", "thirdparty",
    "dist", "build", "target", ".next", ".output", ".vinxi",
})
MIGRATION_LEDGER_TABLES = frozenset({
    "schema_migrations", "schema_version", "atlas_schema_revisions",
    "_sqlx_migrations", "__drizzle_migrations", "flyway_schema_history",
    "goose_db_version", "prisma_migrations", "_data_schema_migrations",
})
MIGRATION_DOLLAR_TAG = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")
MIGRATION_CREATE_ROUTINE = re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)\b", re.I)
MIGRATION_DO_BLOCK = re.compile(r"\bDO\b", re.I)
MIGRATION_DDL_BEGIN = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:TEMP(?:ORARY)?|CONSTRAINT)\s+)*"
    r"(?:TRIGGER|FUNCTION|PROCEDURE)\b[^;]*?\bBEGIN\b(?:\s+ATOMIC\b)?",
    re.I,
)
MIGRATION_BLOCK_TOKEN = re.compile(
    r"\b(?:BEGIN|CASE)\b|\bEND\b(?!\s+(?:IF|LOOP|WHILE|REPEAT|FOREACH)\b)",
    re.I,
)
MIGRATION_CREATE_RULE = re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?RULE\b", re.I)
MIGRATION_INSERT = re.compile(
    r"\bINSERT\s+(?:(?:OR\s+(?:ABORT|FAIL|IGNORE|REPLACE|ROLLBACK)|IGNORE)\s+)?INTO\s+"
    r"(?:(?:\"?[A-Za-z_][A-Za-z0-9_]*\"?)\s*\.\s*)?\"?(?P<table>[A-Za-z_][A-Za-z0-9_]*)\"?\b",
    re.I,
)
MIGRATION_MERGE = re.compile(
    r"\bMERGE\s+INTO\s+(?:(?:\"?[A-Za-z_][A-Za-z0-9_]*\"?)\s*\.\s*)?\"?(?P<table>[A-Za-z_][A-Za-z0-9_]*)\"?\b",
    re.I,
)
MIGRATION_UPDATE = re.compile(
    r"\bUPDATE\s+(?:ONLY\s+)?(?:(?:\"?[A-Za-z_][A-Za-z0-9_]*\"?)\s*\.\s*)?\"?(?P<table>[A-Za-z_][A-Za-z0-9_]*)\"?\b",
    re.I,
)
MIGRATION_DELETE = re.compile(
    r"\bDELETE\s+FROM\s+(?:ONLY\s+)?(?:(?:\"?[A-Za-z_][A-Za-z0-9_]*\"?)\s*\.\s*)?\"?(?P<table>[A-Za-z_][A-Za-z0-9_]*)\"?\b",
    re.I,
)
MIGRATION_PRECEDING_WORD = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*$")
MIGRATION_VALUES = re.compile(r"\bVALUES\s*\(", re.I)
MIGRATION_RECORDSET = re.compile(
    r"\b(?:jsonb?_to_recordset|jsonb?_array_elements(?:_text)?|jsonb?_populate_recordset)\s*\("
    r"|\bunnest\s*\(\s*ARRAY\s*\[",
    re.I,
)
MIGRATION_FROM_VALUES = re.compile(r"\bFROM\s*\(\s*VALUES\s*\(", re.I)
MIGRATION_EMAIL_LITERAL = re.compile(
    r"'(?![^']*[\^$\\\[\]])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'",
)
MIGRATION_IDENTITY_PREDICATE = re.compile(
    r"(?:(?:\b[a-z_][a-z0-9_]*\s*\(\s*)*"
    r"(?:\b[a-z_][a-z0-9_]*\s*\.\s*)?"
    r"\"?(?:[a-z_]*_id|id|email|[a-z_]*_email|sku|gtin|ean|upc|slug|handle|username|"
    r"account_key|setting_key|config_key|key|domain|origin|host|hostname)\"?"
    r"(?:\s*,[^()]*)*\s*\)*)\s*"
    r"(?:=\s*(?:'[^']+'|\d+\b)|\bIN\s*\(\s*(?:'[^']+'|\d+\b))",
    re.I,
)
MIGRATION_ANY_STRING_LITERAL = re.compile(r"'(?:''|[^'])*'")
MIGRATION_STATE_WAIVER = re.compile(r"(?:--|/\*)\s*migration-state-safe:\s*\S", re.I)


def migration_state_path(path):
    low = path.lower()
    if low.startswith(".github/actions/stack-conformance/"):
        return False
    *dirs, name = low.split("/")
    if not name.endswith(".sql"):
        return False
    if MIGRATION_STATE_EXEMPT_DIRS.intersection(dirs):
        return False
    if any(d.endswith(("_tests", "-tests", "_test", "-test")) for d in dirs):
        return False
    return bool(MIGRATION_STATE_DIRS.intersection(dirs))


def _blank_preserve_newlines(segment):
    return re.sub(r"[^\n]", " ", segment)


def _lex_migration_sql(text):
    """Single-pass length- and newline-preserving SQL lexer for migrations.

    - Strips -- and /* */ comments into spaces in both clean and code.
    - Preserves single-quoted string literals in clean, blanks them in code.
    - Blanks CREATE FUNCTION / CREATE PROCEDURE dollar-quoted bodies completely.
    - Unwraps DO $tag$ ... $tag$ blocks so operational DML inside DO blocks is inspected.
    """
    n = len(text)
    clean_out = []
    code_out = []
    stmt_buf = []
    i = 0
    while i < n:
        ch = text[i]
        # Line comment: -- ...
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            end = text.find("\n", i + 2)
            if end < 0:
                end = n
            blank = " " * (end - i)
            clean_out.append(blank)
            code_out.append(blank)
            i = end
            continue
        # Block comment: /* ... */ (supports PostgreSQL nesting)
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            depth = 1
            j = i + 2
            while j < n and depth > 0:
                if text[j] == "/" and j + 1 < n and text[j + 1] == "*":
                    depth += 1
                    j += 2
                elif text[j] == "*" and j + 1 < n and text[j + 1] == "/":
                    depth -= 1
                    j += 2
                else:
                    j += 1
            blank = _blank_preserve_newlines(text[i:j])
            clean_out.append(blank)
            code_out.append(blank)
            i = j
            continue
        # Single-quoted string literal (handles '' and Postgres E'\'')
        if ch == "'":
            is_escape = (
                i > 0 and text[i - 1] in "Ee"
                and (i == 1 or not (text[i - 2].isalnum() or text[i - 2] == "_"))
            )
            j = i + 1
            while j < n:
                if is_escape and text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            lit = text[i:j]
            clean_out.append(lit)
            code_out.append(_blank_preserve_newlines(lit))
            i = j
            continue
        # Double-quoted identifier
        if ch == '"':
            j = i + 1
            while j < n:
                if text[j] == '"':
                    if j + 1 < n and text[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            ident = text[i:j]
            clean_out.append(ident)
            code_out.append(ident)
            stmt_buf.append(ident)
            i = j
            continue
        # Dollar-quoted block: $tag$ ... $tag$
        if ch == "$":
            m = MIGRATION_DOLLAR_TAG.match(text, i)
            if m:
                tag = m.group(0)
                close = text.find(tag, m.end())
                if close >= 0:
                    body = text[m.end():close]
                    prefix = "".join(stmt_buf)
                    if MIGRATION_CREATE_ROUTINE.search(prefix):
                        blank = _blank_preserve_newlines(text[i:close + len(tag)])
                        clean_out.append(blank)
                        code_out.append(blank)
                    elif MIGRATION_DO_BLOCK.search(prefix):
                        tag_blank = " " * len(tag)
                        inner_clean, inner_code = _lex_migration_sql(body)
                        clean_out.append(tag_blank + inner_clean + tag_blank)
                        code_out.append(tag_blank + inner_code + tag_blank)
                    else:
                        seg = text[i:close + len(tag)]
                        clean_out.append(seg)
                        code_out.append(_blank_preserve_newlines(seg))
                    i = close + len(tag)
                    continue
        if ch == ";":
            stmt_buf.clear()
        else:
            stmt_buf.append(ch)
        clean_out.append(ch)
        code_out.append(ch)
        i += 1
    return "".join(clean_out), "".join(code_out)


def _strip_migration_ddl_bodies(clean, code):
    """Blank non-dollar-quoted CREATE TRIGGER/FUNCTION/PROCEDURE BEGIN...END and CREATE RULE bodies."""
    spans = []
    pos = 0
    while True:
        m = MIGRATION_DDL_BEGIN.search(code, pos)
        if not m:
            break
        # Ensure we didn't jump across a ';' between CREATE and BEGIN.
        if ";" in code[m.start():m.end()]:
            pos = m.start() + 6
            continue
        depth = 1
        end = len(code)
        for tok in MIGRATION_BLOCK_TOKEN.finditer(code, m.end()):
            word = tok.group(0).upper()
            if word in {"BEGIN", "CASE"}:
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    semi = code.find(";", tok.end())
                    end = semi + 1 if semi >= 0 else tok.end()
                    break
        spans.append((m.start(), end))
        pos = end
    for m in MIGRATION_CREATE_RULE.finditer(code):
        semi = code.find(";", m.end())
        end = semi + 1 if semi >= 0 else len(code)
        spans.append((m.start(), end))
    if not spans:
        return clean, code
    spans.sort()
    merged = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    clean_parts, code_parts = [], []
    last = 0
    for s, e in merged:
        clean_parts.append(clean[last:s])
        code_parts.append(code[last:s])
        blank = _blank_preserve_newlines(clean[s:e])
        clean_parts.append(blank)
        code_parts.append(blank)
        last = e
    clean_parts.append(clean[last:])
    code_parts.append(code[last:])
    return "".join(clean_parts), "".join(code_parts)


def _select_has_top_level_from(select_code):
    """True when SELECT ... has a FROM clause at parenthesis depth 0 before top-level WHERE."""
    depth = 0
    i = 0
    n = len(select_code)
    while i < n:
        ch = select_code[i]
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0 and (ch.isalpha() or ch == "_"):
            j = i + 1
            while j < n and (select_code[j].isalnum() or select_code[j] == "_"):
                j += 1
            word = select_code[i:j].upper()
            if word == "FROM":
                return True
            if word == "WHERE":
                return False
            i = j
            continue
        i += 1
    return False


def _has_migration_state_waiver(lines_raw, line, do_start_line=None):
    candidates = [line - 1, line - 2, line - 3]
    if do_start_line is not None:
        candidates.extend((do_start_line - 1, do_start_line - 2, do_start_line - 3))
    for idx in candidates:
        if 0 <= idx < len(lines_raw) and MIGRATION_STATE_WAIVER.search(lines_raw[idx]):
            return True
    return False


def _find_enclosing_do_line(text, pos):
    """Return 1-based line of enclosing DO $tag$ header if pos is inside one, else None."""
    prefix = text[:pos]
    m = None
    for cand in re.finditer(r"\bDO\b[^\n;]*\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$", prefix, re.I):
        m = cand
    if not m:
        return None
    tag = MIGRATION_DOLLAR_TAG.search(m.group(0)).group(0)
    close = text.find(tag, m.end())
    if close >= 0 and pos < close:
        return text.count("\n", 0, m.start()) + 1
    return None


def migration_state_findings(path, text, added, architecture):
    """Forbid operational records/state DML in SQL migration files across all 4 orgs (Epiow #945, Schema ⊥ State)."""
    if not added or architecture.source_scope.compiler_generated(text):
        return
    upper = text.upper()
    if not any(kw in upper for kw in ("INSERT", "UPDATE", "DELETE", "MERGE")):
        return
    clean, code = _lex_migration_sql(text)
    clean, code = _strip_migration_ddl_bodies(clean, code)
    lines_raw = text.splitlines()
    emitted = set()

    # Split on top-level ';' (all string literals and comments are blanked in code).
    stmt_start = 0
    n = len(code)
    while stmt_start < n:
        semi = code.find(";", stmt_start)
        stmt_end = semi if semi >= 0 else n
        stmt_code = code[stmt_start:stmt_end]
        stmt_clean = clean[stmt_start:stmt_end]
        next_start = stmt_end + 1 if semi >= 0 else n

        stmt_upper = stmt_code.upper()
        if not any(kw in stmt_upper for kw in ("INSERT", "UPDATE", "DELETE", "MERGE")):
            stmt_start = next_start
            continue

        def emit(abs_start, abs_end, table, detail):
            line, touched = architecture.source_scope.lines_in(added, text, abs_start, abs_end)
            if not touched:
                return None
            do_line = _find_enclosing_do_line(text, abs_start)
            if _has_migration_state_waiver(lines_raw, line, do_line):
                return None
            key = (line, table.lower())
            if key in emitted:
                return None
            emitted.add(key)
            return line, MIGRATION_STATE_RULE, (
                f"Operational state {detail} on '{table}' is forbidden in SQL migration files "
                "(Epiow #945, Schema ⊥ State, R&D database-migration-standard v1.2); mutate live state via an "
                "authenticated RFC 8628 Device Flow / Admin API instead, or justify rare immutable lookup "
                "bootstrap seeds with '-- migration-state-safe: <reason>'."
            )

        # 1. INSERT INTO <table_name> ...
        for m in MIGRATION_INSERT.finditer(stmt_code):
            table = m.group("table")
            if table.lower() in MIGRATION_LEDGER_TABLES:
                continue
            tail_code = stmt_code[m.end():]
            tail_clean = stmt_clean[m.end():]
            flagged = False
            if MIGRATION_VALUES.search(tail_code) or MIGRATION_RECORDSET.search(tail_code):
                flagged = True
            elif MIGRATION_EMAIL_LITERAL.search(tail_clean):
                flagged = True
            else:
                sel = re.search(r"\bSELECT\b", tail_code, re.I)
                if sel and not _select_has_top_level_from(tail_code[sel.end():]):
                    flagged = True
            if flagged:
                finding = emit(stmt_start + m.start(), stmt_end, table, "INSERT")
                if finding:
                    yield finding

        # 2. MERGE INTO <table_name> USING (VALUES ... | recordset ...)
        for m in MIGRATION_MERGE.finditer(stmt_code):
            table = m.group("table")
            if table.lower() in MIGRATION_LEDGER_TABLES:
                continue
            tail_code = stmt_code[m.end():]
            tail_clean = stmt_clean[m.end():]
            if (MIGRATION_VALUES.search(tail_code) or MIGRATION_RECORDSET.search(tail_code)
                    or MIGRATION_EMAIL_LITERAL.search(tail_clean)):
                finding = emit(stmt_start + m.start(), stmt_end, table, "MERGE")
                if finding:
                    yield finding

        # 3. UPDATE <table_name> SET ... (recordset / hardcoded identity / email mutations)
        for m in MIGRATION_UPDATE.finditer(stmt_code):
            table = m.group("table")
            if table.lower() in MIGRATION_LEDGER_TABLES:
                continue
            prev = MIGRATION_PRECEDING_WORD.search(stmt_code[:m.start()])
            if prev and prev.group(1).upper() in {"FOR", "KEY", "ON", "OR", "OF", "BEFORE", "AFTER", "INSTEAD", "GRANT", "REVOKE"}:
                continue
            tail_code = stmt_code[m.end():]
            if not re.search(r"\bSET\b", tail_code, re.I):
                continue
            tail_clean = stmt_clean[m.end():]
            flagged = False
            if (MIGRATION_RECORDSET.search(tail_code) or MIGRATION_FROM_VALUES.search(tail_code)
                    or MIGRATION_EMAIL_LITERAL.search(tail_clean)):
                flagged = True
            else:
                where_m = re.search(r"\bWHERE\b", tail_code, re.I)
                if where_m and MIGRATION_IDENTITY_PREDICATE.search(tail_clean[where_m.end():]):
                    flagged = True
            if flagged:
                finding = emit(stmt_start + m.start(), stmt_end, table, "UPDATE")
                if finding:
                    yield finding

        # 4. DELETE FROM <table_name> (unscoped or literal-filtered operational row deletion)
        for m in MIGRATION_DELETE.finditer(stmt_code):
            table = m.group("table")
            if table.lower() in MIGRATION_LEDGER_TABLES:
                continue
            tail_code = stmt_code[m.end():]
            tail_clean = stmt_clean[m.end():]
            where_m = re.search(r"\bWHERE\b", tail_code, re.I)
            flagged = False
            if not where_m:
                flagged = True
            elif (MIGRATION_RECORDSET.search(tail_code)
                  or MIGRATION_ANY_STRING_LITERAL.search(tail_clean[where_m.end():])
                  or MIGRATION_IDENTITY_PREDICATE.search(tail_clean[where_m.end():])):
                flagged = True
            if flagged:
                finding = emit(stmt_start + m.start(), stmt_end, table, "DELETE")
                if finding:
                    yield finding

        stmt_start = next_start


INFRA_WORKLOAD_ROOTS = (
    "infra/addons/",
    "infra/always-on/",
    "infra/cells/",
    "infra/clusters/",
    "infra/databases/",
    "apps/",
)
INFRA_WORKLOAD_EXEMPT_DIRS = frozenset({
    "docs", "doc", "test", "tests", "__tests__", "fixtures", "__fixtures__",
    "testdata", "receipts", "retirement-evidence", "runbooks", "evidence",
})
INFRA_WORKLOAD_DOC_SUFFIXES = frozenset({".md", ".mdx", ".txt", ".rst", ".adoc"})
INFRA_PRODUCT_TOKEN = re.compile(
    r"(?<![a-z0-9])(?:hkmt|mahjong|big2|b2hk|tycoon|cubeage|"
    r"epiow|epiow[-_]desk|epiow[-_]minutes|epiow[-_]os|ozyrix|"
    r"luzzy|viszy|pixzy|tachyn|nutri|tryit|karozy|vozzy|"
    r"spiron|anyagents|hypoidea|sunbreak|puzzled|partners|sylphx[-_]growth)(?![a-z0-9])",
    re.I | re.ASCII,
)
INFRA_YAML_WORKLOAD_KIND = re.compile(
    r"^\s*kind\s*:\s*['\"]?(?:Application|ApplicationSet|Deployment|StatefulSet|"
    r"DaemonSet|CronJob|Job|Service|HTTPRoute|VirtualService|ScaledObject|Cluster)['\"]?\s*(?:#.*)?$",
    re.M,
)
INFRA_YAML_IDENTITY_LINE = re.compile(
    r"^\s*(?:-\s*)?(?:name|namespace|path|image|repoURL|app|app\.kubernetes\.io/[a-z0-9_.-]+)\s*:",
    re.I,
)


def infra_workload_path(path):
    low = path.lower()
    if not low.startswith(INFRA_WORKLOAD_ROOTS):
        return False
    *dirs, name = low.split("/")
    if INFRA_WORKLOAD_EXEMPT_DIRS.intersection(dirs):
        return False
    if PurePosixPath(name).suffix in INFRA_WORKLOAD_DOC_SUFFIXES:
        return False
    return True


def _strip_yaml_comment(line):
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:idx]
    return line


def infra_workload_findings(path, text, old, added, architecture):
    """Forbid adding product/vertical business workloads into SylphxAI/infra (DM #1127)."""
    if not added or architecture.source_scope.compiler_generated(text):
        return
    reason = (
        "Product business workloads, CronJobs, and release manifests are forbidden in SylphxAI/infra "
        "(DM #1127); deploy products 100% Serverless on Sylphx Platform via sylphx.toml instead."
    )
    # 1. Any brand-new file under a product-branded infra deployment path.
    if not old:
        m = INFRA_PRODUCT_TOKEN.search(path)
        if m:
            yield min(added), INFRA_WORKLOAD_RULE, (
                f"New product-branded infra file '{path}' ('{m.group(0)}') violates DM #1127; "
                "deploy product workloads 100% Serverless on Sylphx Platform via sylphx.toml."
            )
            return

    low = path.lower()
    if not low.endswith((".yaml", ".yml")):
        return
    name = PurePosixPath(low).name
    lines = text.splitlines()

    # 2. Newly added product-branded entries in kustomization.yaml/yml.
    if name in {"kustomization.yaml", "kustomization.yml"}:
        for line_no in sorted(added):
            if 1 <= line_no <= len(lines):
                stripped = _strip_yaml_comment(lines[line_no - 1])
                m = INFRA_PRODUCT_TOKEN.search(stripped)
                if m:
                    yield line_no, INFRA_WORKLOAD_RULE, (
                        f"Adding product workload reference '{m.group(0)}' to {path} is forbidden "
                        "(DM #1127); products must run 100% Serverless on Sylphx Platform."
                    )
        return

    # 3. Newly added K8s/Argo workload identity lines referencing a product brand.
    if not INFRA_YAML_WORKLOAD_KIND.search(text):
        return
    emitted = set()
    for line_no in sorted(added):
        if not (1 <= line_no <= len(lines)):
            continue
        stripped = _strip_yaml_comment(lines[line_no - 1])
        if not INFRA_YAML_IDENTITY_LINE.match(stripped):
            continue
        m = INFRA_PRODUCT_TOKEN.search(stripped)
        if m and line_no not in emitted:
            emitted.add(line_no)
            yield line_no, INFRA_WORKLOAD_RULE, f"{reason} (matched '{m.group(0)}')"


BROWSER_FLAG_SOURCE_SUFFIXES = frozenset({
    ".rs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
    ".py", ".go", ".sh", ".bash", ".zsh", ".swift", ".kt", ".java",
})
BROWSER_FLAG_EXCLUDED_DIRS = frozenset({
    "test", "tests", "__tests__", "e2e", "fixtures", "__fixtures__", "testdata",
    "__mocks__", "__snapshots__", "test-support", "test-utils", "stories", "__stories__",
    "docs", "doc", "bench", "benches", "examples", "scripts", ".github",
    "node_modules", "vendor", "vendored", "third_party", "third-party", "thirdparty",
    "dist", "build", "target", ".next", ".output",
})
BROWSER_NO_SANDBOX_RE = re.compile(r"""(?:["'`]\s*--no-sandbox\s*["'`]|(?<!\S)--no-sandbox(?!\S))""")
BROWSER_ALWAYS_UNSAFE_FLAG_RE = re.compile(
    r"""(?:["'`]\s*(--(?:no-zygote|disable-gpu-sandbox|disable-web-security|ignore-certificate-errors))\s*["'`]|(?<!\S)(--(?:no-zygote|disable-gpu-sandbox|disable-web-security|ignore-certificate-errors))(?!\S))"""
)
BROWSER_INTERACTIVE_INFOBAR_GPU_FLAG_RE = re.compile(
    r"""(?:["'`]\s*(--enable-unsafe-(?:webgpu|swiftshader))\s*["'`]|(?<!\S)(--enable-unsafe-(?:webgpu|swiftshader))(?!\S))"""
)
BROWSER_HEADLESS_HINT_RE = re.compile(r"""--headless(?:=\w+)?""", re.I)
BROWSER_EXT_DEBUG_LITERAL_RE = re.compile(r"""["'`]\s*--enable-unsafe-extension-debugging\s*["'`]""")
BROWSER_EXT_DEBUG_CONST_RE = re.compile(r"\b(?:pub(?:\([^)]*\))?\s+)?(?:const|static|let)\s+[A-Z0-9_]*EXTENSION_(?:DEBUGGING|FLAG)[A-Z0-9_]*\b")
BROWSER_EXT_DEBUG_CALL_RE = re.compile(r"\.\s*enable_extension_debugging\s*\(")
BROWSER_LC_ALL_C_RE = re.compile(
    r"""(?:["'`]LC_ALL["'`]\s*(?:\.into\(\))?\s*[,:=]\s*(?:[^;\n)]*(?:FILENAME_LOCALE|["'`](?:C\.UTF-8|C|POSIX)["'`]))|LC_ALL\s*=\s*(?:["']?)(?:C\.UTF-8|C|POSIX)\b)"""
)
BROWSER_CONTEXT_HINT_RE = re.compile(r"\b(?:chromium|chrome|browser|workstation|FILENAME_LOCALE|sway|wayland)\b", re.I)
BROWSER_IF_GUARD_RE = re.compile(r"\b(?:if|match|when)\b|\bfn\s+enable_[a-z0-9_]*\s*\(")
BROWSER_EXT_OPTIN_HINT_RE = re.compile(r"\b(?:ext\w*|passkey\w*|webauthn\w*|debug\w*)\b", re.I)
RUST_CFG_TEST_RE = re.compile(r"^\s*#\s*\[\s*cfg\s*\(\s*test\s*\)\s*\]")


def unsafe_browser_flags_path(path):
    low = path.lower()
    p = PurePosixPath(low)
    if p.suffix not in BROWSER_FLAG_SOURCE_SUFFIXES:
        return False
    parts = p.parts
    if not parts or any(seg in BROWSER_FLAG_EXCLUDED_DIRS for seg in parts[:-1]):
        return False
    name = parts[-1]
    if CONTAMINATION_TEST_OR_HISTORICAL_NAME.search(name) or CONTAMINATION_GUARD_PATH.search(name):
        return False
    return True


def _strip_inline_comment(line, suffix):
    if suffix in {".py", ".sh", ".bash", ".zsh", ".yml", ".yaml"}:
        in_sq = in_dq = False
        for idx, ch in enumerate(line):
            if ch == "'" and not in_dq:
                in_sq = not in_sq
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif ch == "#" and not in_sq and not in_dq:
                return line[:idx]
        return line
    in_sq = in_dq = in_bt = False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and (in_sq or in_dq or in_bt):
            i += 2
            continue
        if ch == "'" and not in_dq and not in_bt:
            in_sq = not in_sq
        elif ch == '"' and not in_sq and not in_bt:
            in_dq = not in_dq
        elif ch == "`" and not in_sq and not in_dq:
            in_bt = not in_bt
        elif not in_sq and not in_dq and not in_bt and line[i:i + 2] == "//":
            return line[:i]
        i += 1
    return line


def _rust_cfg_test_start(lines):
    for idx, line in enumerate(lines, 1):
        if RUST_CFG_TEST_RE.match(line):
            return idx
    return None


def unsafe_browser_flags_findings(path, text, added, architecture):
    """DM #10590/#10592 & DM #10996/#10997 (G15): forbid new --no-sandbox, sandbox/TLS-weakening flags,
    non-headless --enable-unsafe-webgpu/--enable-unsafe-swiftshader yellow-infobar flags, unconditional
    --enable-unsafe-extension-debugging, and LC_ALL=C.UTF-8 clobbering LANG in production browser launch code."""
    if not added:
        return
    suffix = PurePosixPath(path.lower()).suffix
    lines = text.splitlines()
    cfg_test_line = _rust_cfg_test_start(lines) if suffix == ".rs" else None
    is_browser_file = bool(BROWSER_CONTEXT_HINT_RE.search(path) or BROWSER_CONTEXT_HINT_RE.search(text))
    prod_code = "\n".join(
        _strip_inline_comment(l, suffix)
        for idx, l in enumerate(lines, 1)
        if cfg_test_line is None or idx < cfg_test_line
    )
    is_headless_harness = bool(BROWSER_HEADLESS_HINT_RE.search(prod_code))

    for line_no in sorted(added):
        if not (1 <= line_no <= len(lines)):
            continue
        if cfg_test_line is not None and line_no >= cfg_test_line:
            continue
        raw = lines[line_no - 1]
        code = _strip_inline_comment(raw, suffix)
        if not code.strip() or NEGATIVE_CODE_LINE.search(code):
            continue

        if BROWSER_NO_SANDBOX_RE.search(code):
            yield line_no, BROWSER_FLAGS_RULE, (
                "Passing --no-sandbox disables Chromium renderer isolation and triggers warning infobars "
                "(DM #10590); run Chromium with native Linux userns + seccomp-BPF instead."
            )
            continue

        always_bad = BROWSER_ALWAYS_UNSAFE_FLAG_RE.search(code)
        if always_bad:
            flag = always_bad.group(1) or always_bad.group(2)
            yield line_no, BROWSER_FLAGS_RULE, (
                f"Passing {flag} weakens Chromium isolation/security and triggers unsupported-flag warning "
                f"infobars (DM #10996/#10997 G15); remove it from production browser launch args."
            )
            continue

        gpu_infobar = BROWSER_INTERACTIVE_INFOBAR_GPU_FLAG_RE.search(code)
        if gpu_infobar and not is_headless_harness:
            flag = gpu_infobar.group(1) or gpu_infobar.group(2)
            yield line_no, BROWSER_FLAGS_RULE, (
                f"Passing {flag} on non-headless Chromium triggers a visible yellow warning infobar on user "
                f"takeover (DM #10989/#10996 G15); omit it from interactive browser launches and verify "
                f"0-infobar takeover + warm-lease config-hash recycling."
            )
            continue

        if BROWSER_EXT_DEBUG_LITERAL_RE.search(code) and not BROWSER_EXT_DEBUG_CONST_RE.search(code):
            window = "\n".join(
                _strip_inline_comment(lines[i - 1], suffix)
                for i in range(max(1, line_no - 3), line_no + 1)
            )
            if not (BROWSER_IF_GUARD_RE.search(window) and BROWSER_EXT_OPTIN_HINT_RE.search(window)):
                yield line_no, BROWSER_FLAGS_RULE, (
                    "Avoid raw --enable-unsafe-extension-debugging in production launch code (DM #10590); "
                    "gate extension debugging strictly behind an explicit opt-in capability."
                )
                continue

        if BROWSER_EXT_DEBUG_CALL_RE.search(code):
            window = "\n".join(
                _strip_inline_comment(lines[i - 1], suffix)
                for i in range(max(1, line_no - 3), line_no + 1)
            )
            if not BROWSER_IF_GUARD_RE.search(window):
                yield line_no, BROWSER_FLAGS_RULE, (
                    "Unconditional enable_extension_debugging() exposes --enable-unsafe-extension-debugging "
                    "on every browser session (DM #10590); gate behind an explicit extension/passkey opt-in condition."
                )
                continue

        if is_browser_file and BROWSER_LC_ALL_C_RE.search(code):
            yield line_no, BROWSER_FLAGS_RULE, (
                "Setting LC_ALL=C.UTF-8 clobbers LANG/LANGUAGE for Chromium locale formatting (DM #10590); "
                "use LC_CTYPE=C.UTF-8 instead so exit-node LANG/Accept-Language remain intact."
            )


RSA_SOURCE_SUFFIXES = BROWSER_FLAG_SOURCE_SUFFIXES | {
    ".go", ".swift", ".kt", ".java", ".gradle", ".kts", ".yml", ".yaml",
}
RSA_EXCLUDED_DIRS = BROWSER_FLAG_EXCLUDED_DIRS - {"scripts", ".github"}
RSA_MANIFEST_NAMES = frozenset({"cargo.toml", "package.json"})
RSA_FORBIDDEN_NPM_PKGS = frozenset({"node-rsa", "jsencrypt", "rsa-pem-from-mod-exp"})
RSA_EXTERNAL_INTEROP_PATH_RE = re.compile(
    r"(?:^|[/_.-])(?:dkim|webauthn|passkey|apple[_-]?oauth|google[_-]?oauth|"
    r"google[_-]?play|play[_-]?store|app[_-]?store|jwks)(?:$|[/_.-])",
    re.I,
)
RSA_MANIFEST_EXTERNAL_EXEMPT_RE = re.compile(
    r"(?:^|[/_.-])(?:dkim|google[_-]?play|play[_-]?store|app[_-]?store)(?:$|[/_.-])",
    re.I,
)
RSA_RUST_PRIVATE_RE = re.compile(
    r"\brsa::(?:RsaPrivateKey|pkcs1v15::SigningKey|pss::SigningKey|Pkcs1v15Sign|Pkcs1v15Encrypt|Oaep)\b"
    r"|\bRsaPrivateKey\s*::\s*new\b"
)
RSA_JWT_SIGN_RE = re.compile(
    r"""\bEncodingKey\s*::\s*from_rsa_(?:pem|der)\b"""
    r"""|\bjwt\.sign\s*\([^;\n]*["'`]RS(?:256|384|512)["'`]"""
    r"""|\bAlgorithm\s*::\s*RS(?:256|384|512)\b[^\n]*\b(?:Header|encode|sign)\b"""
    r"""|\b(?:Header\s*::\s*new|encode|sign)\b[^\n]*\bAlgorithm\s*::\s*RS(?:256|384|512)\b"""
)
RSA_JS_KEYGEN_RE = re.compile(
    r"""\bgenerateKeyPair(?:Sync)?\s*\(\s*["'`]rsa(?:-pss)?["'`]"""
    r"""|\bgenerateKey\s*\(\s*\{[^}\n]*\bname\s*:\s*["'`]RSA(?:SSA-PKCS1-v1_5|-OAEP|-PSS)["'`]""",
    re.I,
)
RSA_PY_GO_KEYGEN_RE = re.compile(
    r"\brsa\.(?:generate_private_key|GenerateKey)\s*\("
    r"""|\bKeyPairGenerator\.getInstance\s*\(\s*["']RSA["']"""
)
RSA_CLI_KEYGEN_RE = re.compile(
    r"\bopenssl\s+genrsa\b"
    r"|\bopenssl\s+genpkey\b[^\n]*-algorithm\s+RSA\b"
    r"""|\bopenssl\s+req\b[^\n]*-newkey\s+["']?rsa(?::\d+)?\b"""
    r"|\bssh-keygen\b[^\n]*-t\s+rsa\b"
    r"""|\bkeytool\b[^\n]*-keyalg(?:=|\s+)["']?RSA\b""",
    re.I,
)
RSA_CLI_CONTINUATION_FLAG_RE = re.compile(
    r"""(?:-keyalg(?:=|\s+)["']?RSA|-algorithm\s+RSA|-newkey\s+["']?rsa(?::\d+)?|-t\s+rsa)\b""",
    re.I,
)
RSA_REASON = (
    "New RSA usage is forbidden under DM #85 (org:standards/cryptography-and-pqc-standard). "
    "Use X-Wing (X25519+ML-KEM-768) / composite Ed25519+ML-DSA-65 for self-controlled endpoints "
    "or 256-bit ChaCha20-Poly1305 / BLAKE3 for short tokens; quarantine third-party protocol "
    "interop strictly inside dedicated external adapter modules."
)


def _cli_continuation_command(lines, line_no, suffix):
    """Join preceding backslash-continued shell lines up to line_no (bounded to 12 lines)."""
    parts = [_strip_inline_comment(lines[line_no - 1], suffix).rstrip()]
    idx = line_no - 2
    steps = 0
    while idx >= 0 and steps < 12:
        prev = _strip_inline_comment(lines[idx], suffix).rstrip()
        if not prev.endswith("\\"):
            break
        parts.append(prev[:-1].rstrip())
        idx -= 1
        steps += 1
    parts.reverse()
    return " ".join(parts)


def no_new_rsa_path(path):
    low = path.lower()
    p = PurePosixPath(low)
    parts = p.parts
    if not parts or any(seg in RSA_EXCLUDED_DIRS for seg in parts[:-1]):
        return False
    name = parts[-1]
    if CONTAMINATION_TEST_OR_HISTORICAL_NAME.search(name) or any(
        CONTAMINATION_GUARD_PATH.search(part) for part in parts
    ):
        return False
    return name in RSA_MANIFEST_NAMES or p.suffix in RSA_SOURCE_SUFFIXES


def _manifest_rsa_deps(path, text):
    if not text:
        return set()
    name = PurePosixPath(path.lower()).name
    found = set()
    if name == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return set()
        if not isinstance(data, dict):
            return set()
        for section in ("dependencies", "optionalDependencies"):
            table = data.get(section)
            if not isinstance(table, dict):
                continue
            for key, spec in table.items():
                low = key.strip().lower()
                if low in RSA_FORBIDDEN_NPM_PKGS:
                    found.add((key, low))
                    continue
                target = _npm_alias_target(spec)
                if target and target.strip().lower() in RSA_FORBIDDEN_NPM_PKGS:
                    found.add((key, target.strip().lower()))
        return found
    if name == "cargo.toml":
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return set()
        if not isinstance(data, dict):
            return set()
        tables = []
        ws_deps = (data.get("workspace") or {}).get("dependencies") if isinstance(data.get("workspace"), dict) else None
        if isinstance(ws_deps, dict):
            tables.append(ws_deps)
        for section in ("dependencies", "build-dependencies"):
            table = data.get(section)
            if isinstance(table, dict):
                tables.append(table)
        targets = data.get("target")
        if isinstance(targets, dict):
            for cfg in targets.values():
                if isinstance(cfg, dict):
                    for section in ("dependencies", "build-dependencies"):
                        table = cfg.get(section)
                        if isinstance(table, dict):
                            tables.append(table)
        for table in tables:
            for key, spec in table.items():
                pkg = spec.get("package", key) if isinstance(spec, dict) else key
                if isinstance(pkg, str) and pkg.strip().lower() == "rsa":
                    found.add((key, "rsa"))
                elif key.strip().lower() == "rsa":
                    found.add((key, "rsa"))
        return found
    return set()


def _find_manifest_key_line(text, key):
    pat = re.compile(rf"""^\s*["']?{re.escape(key)}["']?\s*[:=]""")
    for idx, line in enumerate(text.splitlines(), 1):
        if pat.search(line):
            return idx
    return 1


def no_new_rsa_findings(path, text, old, added, architecture):
    """DM #85: forward-only ratchet forbidding new RSA dependencies, key generation, and signing."""
    name = PurePosixPath(path.lower()).name
    if name in RSA_MANIFEST_NAMES:
        if RSA_MANIFEST_EXTERNAL_EXEMPT_RE.search(path):
            return
        head_deps = _manifest_rsa_deps(path, text)
        if not head_deps:
            return
        base_deps = _manifest_rsa_deps(path, old) if old else set()
        for key, pkg in sorted(head_deps - base_deps):
            line_no = _find_manifest_key_line(text, key)
            yield line_no, NO_NEW_RSA_RULE, (
                f"Manifest adds RSA dependency {pkg!r} ({key!r}). {RSA_REASON}"
            )
        return

    if not added or RSA_EXTERNAL_INTEROP_PATH_RE.search(path):
        return
    suffix = PurePosixPath(path.lower()).suffix
    lines = text.splitlines()
    cfg_test_line = _rust_cfg_test_start(lines) if suffix == ".rs" else None

    for line_no in sorted(added):
        if not (1 <= line_no <= len(lines)):
            continue
        if cfg_test_line is not None and line_no >= cfg_test_line:
            continue
        code = _strip_inline_comment(lines[line_no - 1], suffix)
        if not code.strip() or NEGATIVE_CODE_LINE.search(code):
            continue
        if (
            RSA_RUST_PRIVATE_RE.search(code)
            or RSA_JWT_SIGN_RE.search(code)
            or RSA_JS_KEYGEN_RE.search(code)
            or RSA_PY_GO_KEYGEN_RE.search(code)
            or RSA_CLI_KEYGEN_RE.search(code)
            or (
                RSA_CLI_CONTINUATION_FLAG_RE.search(code)
                and RSA_CLI_KEYGEN_RE.search(_cli_continuation_command(lines, line_no, suffix))
            )
        ):
            yield line_no, NO_NEW_RSA_RULE, RSA_REASON


KEEL_PROPRIETARY_REASON = (
    "SylphxAI/keel is closed-source commercial engine IP (DM #380); core crates must publish "
    "exclusively to private SylphxAI/cargo-index (publish = false or [\"sylphx-private\"]), "
    "never public crates.io or OSS MIT/Apache licenses."
)


def keel_proprietary_path(path):
    parts = PurePosixPath(path).parts
    if not parts:
        return False
    low_parts = tuple(seg.lower() for seg in parts)
    if CRATON_OSS_LICENSE_FILE.match(parts[-1]):
        return True
    if low_parts[:2] == (".github", "workflows") and PurePosixPath(path).suffix.lower() in {".yml", ".yaml"}:
        return True
    if parts[-1] == "Cargo.toml":
        if any(seg in {"tests", "test", "fixtures", "benches", "examples"} for seg in low_parts[:-1]):
            return False
        return path == "Cargo.toml" or (low_parts[0] == "crates" and len(parts) == 3)
    return False


def _keel_manifest_violations(path, text, root_toml_text):
    if not text:
        return []
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return [(1, "malformed-toml", "Malformed Cargo.toml in SylphxAI/keel.")]
    out = []
    is_root = path == "Cargo.toml"
    is_member = PurePosixPath(path).parts[0] == "crates" and len(PurePosixPath(path).parts) == 3
    for section_name, section in (
        ("workspace.package", parsed.get("workspace", {}).get("package")),
        ("package", parsed.get("package")),
    ):
        if not isinstance(section, dict):
            continue
        lic = section.get("license")
        if isinstance(lic, str) and CRATON_OSS_LICENSE.search(lic):
            out.append((_dep_line(text, "license"), f"oss-license:{section_name}",
                        f"Forbid OSS license '{lic}' in [{section_name}]. {KEEL_PROPRIETARY_REASON}"))
        lic_file = section.get("license-file")
        if isinstance(lic_file, str) and CRATON_OSS_LICENSE_FILE.match(PurePosixPath(lic_file).name):
            out.append((_dep_line(text, "license-file"), f"oss-license-file:{section_name}",
                        f"Forbid OSS license-file '{lic_file}' in [{section_name}]. {KEEL_PROPRIETARY_REASON}"))
        if section_name == "workspace.package" and "publish" in section and not _valid_craton_workspace_publish(section["publish"]):
            out.append((_dep_line(text, "publish"), "workspace-publish",
                        f"[workspace.package].publish must be false or [\"sylphx-private\"]. {KEEL_PROPRIETARY_REASON}"))
    if is_root:
        wp = parsed.get("workspace", {}).get("package")
        if isinstance(wp, dict) and "publish" not in wp:
            out.append((1, "workspace-publish-missing",
                        f"Root [workspace.package] must explicitly set publish = false or [\"sylphx-private\"]. {KEEL_PROPRIETARY_REASON}"))
    pkg_table = parsed.get("package")
    if isinstance(pkg_table, dict) and is_member:
        pub = pkg_table.get("publish")
        inherited_ok = pub == {"workspace": True} and _root_craton_publish_valid(root_toml_text)
        explicit_ok = _valid_craton_workspace_publish(pub)
        if not explicit_ok and not inherited_ok:
            line = _dep_line(text, "publish") if "publish" in pkg_table else 1
            out.append((line, "member-publish",
                        f"Every SylphxAI/keel crate must set publish = false, publish = [\"sylphx-private\"], or publish.workspace = true (with valid root workspace publish). {KEEL_PROPRIETARY_REASON}"))
    return out


def keel_proprietary_findings(path, text, old, added, architecture, root_toml_text=None, old_root_toml_text=None):
    """DM #380: lock SylphxAI/keel closed-source perimeter (shrink-only during #7592 transition, fail-closed after)."""
    parts = PurePosixPath(path).parts
    if not parts:
        return
    if CRATON_OSS_LICENSE_FILE.match(parts[-1]):
        if not old:
            yield 1, KEEL_PROPRIETARY_RULE, f"Remove MIT/Apache license file '{parts[-1]}'. {KEEL_PROPRIETARY_REASON}"
        return
    if parts[:2] == (".github", "workflows") and PurePosixPath(path).suffix.lower() in {".yml", ".yaml"}:
        clean_head, _ = architecture.project_portability.views(text, ".yaml", architecture.source_views)
        head_lines = {clean_head.count("\n", 0, m.start()) + 1 for m in CRATON_PUBLISH_WORKFLOW.finditer(clean_head)}
        if not head_lines:
            return
        if old:
            clean_old, _ = architecture.project_portability.views(old, ".yaml", architecture.source_views)
            old_has_match = bool(CRATON_PUBLISH_WORKFLOW.search(clean_old))
            report_lines = sorted(head_lines & added) if (old_has_match and added is not None) else sorted(head_lines)
            if old_has_match and not added:
                return
        else:
            report_lines = sorted(head_lines)
        for line in report_lines:
            yield line, KEEL_PROPRIETARY_RULE, f"Forbid public cargo publish / crates.io workflows in SylphxAI/keel. {KEEL_PROPRIETARY_REASON}"
        return
    if parts[-1] == "Cargo.toml":
        head_viols = _keel_manifest_violations(path, text, root_toml_text)
        if not head_viols:
            return
        base_keys = {k for _, k, _ in _keel_manifest_violations(path, old, old_root_toml_text)} if old else set()
        for line, key, reason in head_viols:
            if key not in base_keys:
                yield line, KEEL_PROPRIETARY_RULE, reason


# DEC-0220: include deployment bindings and utility scripts, not just HTTP clients.
FAL_KEY_RE = re.compile(r"\bFAL_(?:API_)?KEY\b")


def fal_key_path(path, architecture):
    p = PurePosixPath(path.lower())
    return (source_path(str(p), architecture) or p.suffix in architecture.project_portability.CONFIG
            or p.suffix in {".env", ".tf", ".jsonc", ".vue", ".svelte", ".ps1", ".zsh"}
            or p.name.startswith((".env", "dockerfile", "makefile", "containerfile")))


def fal_key_findings(text, added):
    if "FAL_" not in text:
        return
    for number, line in enumerate(text.split("\n"), 1):
        if number in added and FAL_KEY_RE.search(line):
            yield number, FAL_KEY_RULE, "DEC-0220: use Sylphx AI Gateway, not a direct FAL credential."


LEGACY_AI_COMPLETIONS_SUFFIXES = frozenset({
    ".rs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
    ".py", ".go", ".swift", ".kt", ".kts", ".java",
})
LEGACY_AI_COMPLETIONS_RE = re.compile(
    r"(?:['\"`][^'\"`\n]*/(?:chat/completions|v1/completions)\b|\.\s*chat\s*\.\s*completions\s*\.\s*create\s*\()",
    re.I,
)
LEGACY_AI_COMPLETIONS_GATEWAY_EXEMPT = (
    ("sylphxai/sylphx", "services/ai/"),
    ("sylphxai/anyagents", "crates/anyagents-gateway/"),
    ("sylphxai/anyagents", "crates/anyagents/src/gateway.rs"),
)
LEGACY_AI_COMPLETIONS_REASON = (
    "Chairman HQ #893: internal first-party callers must use the canonical POST /v1/responses "
    "endpoint on our AI infrastructure; legacy /v1/chat/completions and /v1/completions callers are forbidden."
)


def legacy_ai_completions_path(path, repository=""):
    repo = repository.strip().lower()
    if repo == "sylphxai/.github":
        return False
    low = path.lower()
    p = PurePosixPath(low)
    if p.suffix not in LEGACY_AI_COMPLETIONS_SUFFIXES:
        return False
    for ex_repo, ex_prefix in LEGACY_AI_COMPLETIONS_GATEWAY_EXEMPT:
        if repo == ex_repo and (low == ex_prefix or low.startswith(ex_prefix)):
            return False
    parts = p.parts
    if not parts or any(seg in CONTAMINATION_EXEMPT_DIRS for seg in parts[:-1]):
        return False
    name = parts[-1]
    if CONTAMINATION_TEST_OR_HISTORICAL_NAME.search(name) or CONTAMINATION_GUARD_PATH.search(name):
        return False
    return True


def legacy_ai_completions_findings(path, text, added, architecture, *, repository=""):
    """HQ #893: forbid new legacy /chat/completions and /v1/completions callers across internal projects."""
    if not added or not legacy_ai_completions_path(path, repository=repository):
        return
    suffix = PurePosixPath(path.lower()).suffix
    lines = text.splitlines()
    cfg_test_line = _rust_cfg_test_start(lines) if suffix == ".rs" else None
    for line_no in sorted(added):
        if not (1 <= line_no <= len(lines)):
            continue
        if cfg_test_line is not None and line_no >= cfg_test_line:
            continue
        code = _strip_inline_comment(lines[line_no - 1], suffix)
        if not code.strip() or NEGATIVE_CODE_LINE.search(code):
            continue
        if LEGACY_AI_COMPLETIONS_RE.search(code):
            yield line_no, LEGACY_AI_COMPLETIONS_RULE, LEGACY_AI_COMPLETIONS_REASON


CELL_DEFERRED_PATH_RE = re.compile(r"^infra/cells/[^/]+/deferred/deferred\.ya?ml$", re.I)
CELL_KUSTOMIZATION_PATH_RE = re.compile(r"^infra/cells/[^/]+/addons/kustomization\.ya?ml$", re.I)
CELL_HANDS_SPILL_PATH_RE = re.compile(r"^infra/cells/[^/]+/(?:addons/)?hands-spill(?:/|\.ya?ml$)", re.I)
CELL_DEFERRED_APP_KEY_RE = re.compile(r"^[ \t]{2}([A-Za-z0-9_.-]+\.ya?ml)\s*:")
CELL_HANDS_SPILL_LINE_RE = re.compile(r"\bhands-spill(?:\.ya?ml)?\b", re.I)
CELL_SYMMETRY_REASON = (
    "DM #10831 / #10834 (tsk_01m9437rtveadbvc76hgnqadvn): every production cell must remain an equal, "
    "symmetric, shared-nothing customer deployment cell; cell deferral lists are strictly shrink-only "
    "and cross-cell hands-spill push workarounds or region/cell status downgrades are forbidden."
)


def cell_symmetry_path(path, repository=""):
    repo = repository.strip().lower()
    if repo == INFRA_REPO:
        return bool(
            CELL_DEFERRED_PATH_RE.match(path)
            or CELL_KUSTOMIZATION_PATH_RE.match(path)
            or CELL_HANDS_SPILL_PATH_RE.match(path)
        )
    if repo == SYLPHX_REPO:
        return path == "contracts/cells.toml"
    return False


def _deferred_app_keys(text):
    if not text:
        return {}
    keys = {}
    in_apps = False
    for idx, raw in enumerate(text.splitlines(), 1):
        code = _strip_inline_comment(raw, ".yaml")
        stripped = code.strip()
        if not stripped:
            continue
        if not raw.startswith((" ", "\t")):
            in_apps = stripped == "apps:"
            continue
        if in_apps:
            m = CELL_DEFERRED_APP_KEY_RE.match(code)
            if m:
                keys[m.group(1)] = idx
    return keys


def _cells_toml_statuses(text):
    if not text:
        return {}, {}
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}, {}
    regions = {}
    for reg in parsed.get("region") or []:
        if isinstance(reg, dict) and isinstance(reg.get("slug"), str):
            st = reg.get("initial_status")
            if isinstance(st, str):
                regions[reg["slug"]] = st.strip().lower()
    cells = {}
    for cell in parsed.get("cell") or []:
        if isinstance(cell, dict) and isinstance(cell.get("id"), str):
            init = cell.get("initial")
            st = init.get("status") if isinstance(init, dict) else None
            if isinstance(st, str):
                cells[cell["id"]] = st.strip().lower()
    return regions, cells


def cell_symmetry_findings(path, text, old, added, architecture, *, repository=""):
    """DM #10831/#10834: lock FR-1/multi-cell deferred.yaml shrink-only, forbid new hands-spill workarounds, and block active->coming-soon or ready->reserved downgrades."""
    repo = repository.strip().lower()
    if repo == INFRA_REPO:
        if CELL_DEFERRED_PATH_RE.match(path):
            before = _deferred_app_keys(old)
            after = _deferred_app_keys(text)
            for app, line_no in sorted(after.items(), key=lambda item: (item[1], item[0])):
                if app not in before:
                    yield line_no, CELL_SYMMETRY_RULE, (
                        f"Cannot add new deferred cell app '{app}' to {path} (strictly shrink-only). {CELL_SYMMETRY_REASON}"
                    )
            return
        if CELL_HANDS_SPILL_PATH_RE.match(path):
            if not old:
                yield 1, CELL_SYMMETRY_RULE, (
                    f"Cannot add cross-cell spillover manifest '{path}'. {CELL_SYMMETRY_REASON}"
                )
            return
        if CELL_KUSTOMIZATION_PATH_RE.match(path) and added:
            lines = text.splitlines()
            for line_no in sorted(added):
                if 1 <= line_no <= len(lines):
                    code = _strip_inline_comment(lines[line_no - 1], ".yaml")
                    if CELL_HANDS_SPILL_LINE_RE.search(code):
                        yield line_no, CELL_SYMMETRY_RULE, (
                            f"Cannot register cross-cell 'hands-spill' workaround in {path}. {CELL_SYMMETRY_REASON}"
                        )
            return
    if repo == SYLPHX_REPO and path == "contracts/cells.toml":
        old_regions, old_cells = _cells_toml_statuses(old)
        new_regions, new_cells = _cells_toml_statuses(text)
        lines = text.splitlines()
        for slug, prev in sorted(old_regions.items()):
            curr = new_regions.get(slug)
            if prev == "active" and curr in {"coming-soon", "reserved"}:
                line_no = next((i for i, l in enumerate(lines, 1) if f'"{slug}"' in l), 1)
                yield line_no, CELL_SYMMETRY_RULE, (
                    f"Cannot downgrade active region '{slug}' back to '{curr}' in contracts/cells.toml. {CELL_SYMMETRY_REASON}"
                )
        for cid, prev in sorted(old_cells.items()):
            curr = new_cells.get(cid)
            if prev == "ready" and curr in {"reserved", "coming-soon"}:
                line_no = next((i for i, l in enumerate(lines, 1) if f'"{cid}"' in l), 1)
                yield line_no, CELL_SYMMETRY_RULE, (
                    f"Cannot downgrade ready cell '{cid}' back to '{curr}' in contracts/cells.toml. {CELL_SYMMETRY_REASON}"
                )


# HQ #934 / #939 (R&D Std 2 A12, A14, G14): 0s ratchets enforcing Default Auto-Resume
# (ban raw-error-string retry/recovery whitelisting) and Public SaaS API Surface Purity
# (ban exposing internal infra/recovery plumbing on customer-facing /v1/* routes or schemas).
RETRY_STRING_SUFFIXES = frozenset({".rs", ".ts", ".tsx", ".js", ".jsx", ".py", ".go"})
RETRY_STRING_WAIVER_RE = re.compile(r"retry-string-waiver\s*:\s*\S+", re.I)
RETRY_STRING_DIAGNOSTIC_RE = re.compile(
    r'["\'](?:'
    r'[^"\']*\bos error 17\b[^"\']*'
    r'|[^"\']*\bFile exists \(os error[^"\']*'
    r'|[^"\']*\bEXEC_OUTCOME_UNKNOWN\b[^"\']*'
    r'|[^"\']*\bsandbox turn lease ended\b[^"\']*'
    r'|[^"\']*\bheartbeat timed out\b[^"\']*'
    r'|[^"\']*\bconnection reset\b[^"\']*'
    r'|[^"\']*\bbroken pipe\b[^"\']*'
    r')["\']',
    re.I,
)
RETRY_STRING_MATCH_OP_RE = re.compile(
    r"(?:\.(?:contains|starts_with|strip_prefix|ends_with|includes|match)\s*\(|==|=>|\bin\s+)",
    re.I,
)
RETRY_STRING_WHITELIST_REASON = (
    "HQ #934 (R&D Std 2 A12 & G14): invert recovery polarity to closed typed FaultClass::{Transient, Terminal(TerminalRefusal)} "
    "(Default = Auto-Resume, e.g. craton-flow::durable); never whitelist infra recovery by matching raw English OS/HTTP error strings."
)

PUBLIC_PLUMBING_SUFFIXES = frozenset({".rs", ".ts", ".tsx", ".proto", ".json", ".yaml", ".yml"})
PUBLIC_PLUMBING_WAIVER_RE = re.compile(r"public-plumbing-waiver\s*:\s*\S+", re.I)
PUBLIC_PLUMBING_INTERNAL_DIRS = frozenset({"internal", "admin", "sre", "operator", "ops", "debug"})
PUBLIC_PLUMBING_ROUTE_RE = re.compile(
    r'["\']/v1/(?!internal/|admin/|operator/|sre/)[^"\']*(?:'
    r'/wake(?:[/?\"\']|$)'
    r'|/unstick(?:[/?\"\']|$)'
    r'|/repair(?:[/?\"\']|$)'
    r'|/reconcile(?:[/?\"\']|$)'
    r'|/reset[-_]session(?:[/?\"\']|$)'
    r'|:placeCellWake(?:[/?\"\']|$)'
    r'|/resume[_-]pending(?:[/?\"\']|$)'
    r')',
    re.I,
)
PUBLIC_PLUMBING_PROTO_RPC_RE = re.compile(
    r"^\s*rpc\s+(?:Wake\w*|\w*CellWake|Unstick\w*|ResetSession|ResumePending)\s*\(",
)
PUBLIC_PLUMBING_FIELD_RE = re.compile(
    r'(?:^\s*pub\s+(?:needs_resume|sandbox_binding|sandbox_recycle|unsettled_outbound|last_failed_turn)\s*:'
    r'|["\'](?:needs_resume|sandbox_binding|sandbox_recycle|unsettled_outbound|last_failed_turn)["\']\s*:)',
)
PUBLIC_SAAS_PLUMBING_REASON = (
    "HQ #939 (R&D Std 2 A14 & G14): customer-facing SaaS APIs, MCP tools, SDKs, and schemas must expose strictly "
    "business intent (status: active|paused|action_required|completed|cancelled|archived; actions: pause|resume|cancel) "
    "and never leak internal recovery/sandbox/process plumbing (/wake, reset_session, needs_resume, sandbox_binding, etc.)."
)


def retry_string_whitelist_path(path, repository=""):
    repo = repository.strip().lower()
    if repo == "sylphxai/.github":
        return False
    low = path.lower()
    p = PurePosixPath(low)
    if p.suffix not in RETRY_STRING_SUFFIXES:
        return False
    parts = p.parts
    if not parts or any(seg in CONTAMINATION_EXEMPT_DIRS for seg in parts[:-1]):
        return False
    name = parts[-1]
    if CONTAMINATION_TEST_OR_HISTORICAL_NAME.search(name) or CONTAMINATION_GUARD_PATH.search(name):
        return False
    return True


def retry_string_whitelist_findings(path, text, added, architecture, *, repository=""):
    """HQ #934: forbid new raw-error-string retry/recovery whitelists in production source."""
    if not added or not retry_string_whitelist_path(path, repository=repository):
        return
    suffix = PurePosixPath(path.lower()).suffix
    lines = text.splitlines()
    cfg_test_line = _rust_cfg_test_start(lines) if suffix == ".rs" else None
    for line_no in sorted(added):
        if not (1 <= line_no <= len(lines)):
            continue
        if cfg_test_line is not None and line_no >= cfg_test_line:
            continue
        raw = lines[line_no - 1]
        if RETRY_STRING_WAIVER_RE.search(raw):
            continue
        code = _strip_inline_comment(raw, suffix)
        if not code.strip() or NEGATIVE_CODE_LINE.search(code):
            continue
        if RETRY_STRING_DIAGNOSTIC_RE.search(code) and RETRY_STRING_MATCH_OP_RE.search(code):
            yield line_no, RETRY_STRING_WHITELIST_RULE, RETRY_STRING_WHITELIST_REASON


def public_saas_plumbing_path(path, repository=""):
    repo = repository.strip().lower()
    if repo == "sylphxai/.github":
        return False
    low = path.lower()
    p = PurePosixPath(low)
    if p.suffix not in PUBLIC_PLUMBING_SUFFIXES:
        return False
    parts = p.parts
    if not parts:
        return False
    if any(seg in CONTAMINATION_EXEMPT_DIRS or seg in PUBLIC_PLUMBING_INTERNAL_DIRS for seg in parts[:-1]):
        return False
    name = parts[-1]
    if CONTAMINATION_TEST_OR_HISTORICAL_NAME.search(name) or CONTAMINATION_GUARD_PATH.search(name):
        return False
    if p.suffix in {".json", ".yaml", ".yml"} and "openapi" not in low and "contract" not in low:
        return False
    return True


def public_saas_plumbing_findings(path, text, added, architecture, *, repository=""):
    """HQ #939: forbid new customer-facing /v1/* recovery/sandbox plumbing routes, RPCs, or public response fields."""
    if not added or not public_saas_plumbing_path(path, repository=repository):
        return
    suffix = PurePosixPath(path.lower()).suffix
    lines = text.splitlines()
    cfg_test_line = _rust_cfg_test_start(lines) if suffix == ".rs" else None
    for line_no in sorted(added):
        if not (1 <= line_no <= len(lines)):
            continue
        if cfg_test_line is not None and line_no >= cfg_test_line:
            continue
        raw = lines[line_no - 1]
        if PUBLIC_PLUMBING_WAIVER_RE.search(raw):
            continue
        code = _strip_inline_comment(raw, suffix)
        if not code.strip() or NEGATIVE_CODE_LINE.search(code):
            continue
        if (
            PUBLIC_PLUMBING_ROUTE_RE.search(code)
            or (suffix == ".proto" and PUBLIC_PLUMBING_PROTO_RPC_RE.search(code))
            or PUBLIC_PLUMBING_FIELD_RE.search(code)
        ):
            yield line_no, PUBLIC_SAAS_PLUMBING_RULE, PUBLIC_SAAS_PLUMBING_REASON


LEGACY_MIGRATION_RUNNER_RULE = "legacy-migration-runner"
LEGACY_SQLX_MIGRATE_RE = re.compile(r"\bsqlx::migrate!\s*\(")
LEGACY_ATLAS_DOCKER_RE = re.compile(
    r"(?:arigaio/atlas|release\.ariga\.io/atlas|\batlas\s+migrate\b)",
    re.I,
)
LEGACY_TOML_ENGINE_RE = re.compile(
    r"""^\s*engine\s*=\s*["'](atlas|drizzle|sqlx)["']""",
    re.I,
)


def legacy_migration_runner_path(path, repository=""):
    repo = repository.strip().lower()
    if repo == "sylphxai/.github":
        return False
    low = path.lower()
    p = PurePosixPath(low)
    parts = p.parts
    if not parts:
        return False
    if any(seg in CONTAMINATION_EXEMPT_DIRS for seg in parts[:-1]):
        return False
    if repo == "sylphxai/sylphx-data" and low.startswith("crates/data-migrate/"):
        return False
    name = parts[-1]
    if name == "sylphx.toml":
        return True
    if name == "dockerfile" or name.startswith("dockerfile.") or name.endswith(".dockerfile"):
        return True
    if p.suffix == ".rs" and not CONTAMINATION_TEST_OR_HISTORICAL_NAME.search(name):
        return True
    return False


def legacy_migration_runner_findings(path, text, added, architecture, *, repository=""):
    """Forbid new Atlas or sqlx::migrate! creep; unify org-wide migrations on Sylphx data-migrate."""
    if not added or not legacy_migration_runner_path(path, repository=repository):
        return
    low = path.lower()
    p = PurePosixPath(low)
    name = p.name
    suffix = p.suffix
    lines = text.splitlines()
    cfg_test_line = _rust_cfg_test_start(lines) if suffix == ".rs" else None
    is_dockerfile = name == "dockerfile" or name.startswith("dockerfile.") or name.endswith(".dockerfile")
    is_sylphx_toml = name == "sylphx.toml"
    for line_no in sorted(added):
        if not (1 <= line_no <= len(lines)):
            continue
        if cfg_test_line is not None and line_no >= cfg_test_line:
            continue
        raw = lines[line_no - 1]
        if is_dockerfile:
            stripped = raw.lstrip()
            if stripped.startswith("#"):
                continue
            if LEGACY_ATLAS_DOCKER_RE.search(stripped):
                yield (
                    line_no,
                    LEGACY_MIGRATION_RUNNER_RULE,
                    "New Atlas CLI/image reference in Dockerfile; use Sylphx data-migrate (/usr/local/bin/data-migrate) instead.",
                )
        elif is_sylphx_toml:
            stripped = raw.split("#", 1)[0]
            m = LEGACY_TOML_ENGINE_RE.search(stripped)
            if m:
                yield (
                    line_no,
                    LEGACY_MIGRATION_RUNNER_RULE,
                    f"New legacy migration engine {m.group(1)!r} in sylphx.toml; use engine = \"sylphx\" (data-migrate) instead.",
                )
        elif suffix == ".rs":
            code = _strip_inline_comment(raw, suffix)
            if not code.strip() or NEGATIVE_CODE_LINE.search(code):
                continue
            if LEGACY_SQLX_MIGRATE_RE.search(code):
                yield (
                    line_no,
                    LEGACY_MIGRATION_RUNNER_RULE,
                    "New sqlx::migrate! macro detected; use Sylphx data-migrate (import-sqlx -> apply) instead.",
                )
