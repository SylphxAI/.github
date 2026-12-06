#!/usr/bin/env python3
"""Post-deploy live surface and sitemap architecture oracle.

Stdlib-only concurrent verifier for public web and API endpoints:
- HTTP status, HSTS, bounded Cache-Control, Set-Cookie safety, and auth-negative cache bypass
- Sitemap (urlset and sitemapindex) deterministic spread crawl and optional llms.txt check
- Zero-knowledge header, body, and JSON checks (with opt-in strict Envoy header enforcement)
- Cross-entity isolation, placeholder copy checks, and HTML SSR sanity
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import gzip
from html.parser import HTMLParser
import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib

DEFAULT_USER_AGENT = "LiveSurfaceOracle/1.0"
DEFAULT_SITEMAP_MAX = 12
DEFAULT_SITEMAP_PATH = "/sitemap.xml"
DEFAULT_MAX_S_MAXAGE = 86400
DEFAULT_AUTH_COOKIE = "session=oracle_probe"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_CONCURRENCY = 8
MAX_REDIRECTS = 5
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_SITEMAP_DEPTH = 2
MAX_JSON_DEPTH = 32
MAX_JSON_NODES = 10_000
MAX_SOURCEMAP_PROBES = 4

WIDE_EVENT_SCHEMA = "sylphx.wide_event.v1"
METRICS_PATH = "/metrics"
METRICS_ALLOWED_REFUSAL_STATUSES = (401, 403, 404, 405, 410)
FALLBACK_SOURCEMAP_PATHS = ("/assets/app.js.map", "/main.js.map")

PROMETHEUS_EXPOSITION_RE = re.compile(
    r"(?:^|\r?\n)#\s*(?:HELP|TYPE)\b|\b(?:go_goroutines|process_cpu_seconds_total)\b"
)
INTERNAL_ID_RE = re.compile(
    r"\b(?:agt_01|vlt_01|vit_01|org_fs01|prj_fs01)[0-9a-zA-Z_-]*\b"
)
RETIRED_SUPPORT_EMAIL_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("retired-support-email", re.compile(r"\bsupport@(?:sylphx\.com|spiron\.ai)\b", re.IGNORECASE)),
)

SENSITIVE_QUERY_KEYS = frozenset({
    "token",
    "key",
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "auth",
    "session",
    "sid",
    "cookie",
    "jwt",
    "signature",
    "sig",
    "access_token",
    "refresh_token",
    "client_secret",
    "code",
})

SECRET_SCRUB_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b((?:set-)?cookie\s*:\s*)[^\r\n]+"), r"\1[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:sk_live|sk_test|rk_live|rk_test|whsec|ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|session|sid)"
            r"(\s*[:=]\s*)([^\s,;\"'&<>]+)"
        ),
        r"\1\2[REDACTED]",
    ),
)

AUTO_ROLLBACK_ERROR_CODES = frozenset({
    "transport_error",
    "unexpected_status",
    "ssr_empty_html",
    "ssr_missing_title",
    "llms_txt_empty",
    "invalid_json",
    "metrics_exposed",
    "metrics_prometheus_leak",
    "sourcemap_exposed",
    "zk_header",
    "zk_envoy_header",
    "zk_body",
    "zk_json_key",
    "cross_entity_header",
    "cross_entity_body",
    "set_cookie_on_public_cache",
    "auth_negative_public_cache_leak",
    "auth_negative_cache_control_missing",
    "auth_negative_not_private",
    "cache_control_s_maxage_excessive",
})

VALID_ENTITY_KINDS = ("sylphx", "independent", "white-label", "non-sylphx", "external")
INDEPENDENT_ENTITY_KINDS = frozenset({"independent", "white-label", "non-sylphx", "external"})

CACHE_CONTROL_HEADERS = (
    "cache-control",
    "cdn-cache-control",
    "cloudflare-cdn-cache-control",
)

ZK_FORBIDDEN_HEADERS = frozenset({
    "sylphx-upstream-provider",
    "x-upstream-provider",
})

ZK_FORBIDDEN_HEADER_PREFIXES = (
    "x-openrouter-",
    "x-knative-",
    "x-cilium-",
    "x-k8s-",
    "x-kubernetes-",
    "x-pod-",
    "x-cell-",
    "x-spiron-internal-",
    "x-sylphx-internal-",
)

ZK_FORBIDDEN_SERVER_RE = re.compile(r"\b(?:knative|cilium|openbao|cnpg)\b", re.IGNORECASE)
ENVOY_SERVER_RE = re.compile(r"\benvoy\b", re.IGNORECASE)

ZK_FORBIDDEN_JSON_KEYS = frozenset({
    "imageDigest",
    "image_digest",
    "podName",
    "pod_name",
    "podIp",
    "pod_ip",
    "nodeName",
    "node_name",
    "k8sNamespace",
    "k8s_namespace",
    "cellId",
    "cell_id",
    "upstreamProvider",
    "upstream_provider",
    "observed_generation",
    "observedGeneration",
    "mgmt_surface",
    "pureStatusSelfTransition",
    "pure_crate",
    "native_postgres",
    "fenced_holder",
    "fencedHolder",
})

ZK_BODY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("envoy-timing-leak", re.compile(r"\bx-envoy-upstream-service-time\b", re.IGNORECASE)),
    ("upstream-provider-header-leak", re.compile(r"\bSylphx-Upstream-Provider\b", re.IGNORECASE)),
    ("control-plane-symbol", re.compile(
        r"\b(?:pureStatusSelfTransition|mgmt_surface|AwaitingAdmission|observed_generation"
        r"|pure_crate|native_postgres|ScaleSet)\b"
    )),
    ("fenced-holder-leak", re.compile(r"\bfenced holder\b", re.IGNORECASE)),
    ("cluster-stack-leak", re.compile(
        r"\b(?:cloudnative-pg|cnpg-[a-z0-9-]+|openbao|ceph-rgw|talos-linux)\b"
        r"|(?:serving\.)?knative\.dev/|cilium\.io/",
        re.IGNORECASE,
    )),
    ("cluster-dns-leak", re.compile(r"\.[a-z0-9-]+\.svc\.cluster\.local\b", re.IGNORECASE)),
    ("sandbox-id-leak", re.compile(r"\bsbx-[a-z0-9]{6,}\b")),
    ("internal-id-leak", INTERNAL_ID_RE),
    ("upstream-ai-router-url", re.compile(r"https?://[^\"'\s<>]*(?:openrouter\.ai|fal\.media)", re.IGNORECASE)),
    ("internal-reply-token", re.compile(r"anyagents:reply:", re.IGNORECASE)),
    ("engine-identity-leak", re.compile(
        r"\bkeel:\s*(?:present\s+health|healthz?|readyz?|internal|runtime|server\s+error)\b",
        re.IGNORECASE,
    )),
    ("rust-panic-trace", re.compile(r"thread '[^'\n]*' panicked(?:\s+at\b)?|\bpanicked at\b")),
    ("python-traceback", re.compile(r"Traceback \(most recent call last\):")),
    ("raw-sql-error", re.compile(
        r"SQLSTATE\[[0-9A-Z]{5}\]|ERROR:\s+relation \"[^\"]+\" does not exist"
        r"|pq:\s+(?:syntax error|relation \"[^\"]+\" does not exist)"
    )),
)

GLOBAL_CROSS_ENTITY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("retired-mark-host", re.compile(r"\bmark\.sylphx\.com\b", re.IGNORECASE)),
    ("retired-trading-name", re.compile(r"\btrading\s+as\s+Sylphx\s+Money\b", re.IGNORECASE)),
    ("internal-cname-host", re.compile(r"\bcname\.sylphx\.com\b", re.IGNORECASE)),
    ("internal-urn-leak", re.compile(r"\burn:sylphx:", re.IGNORECASE)),
    ("retired-api-host", re.compile(
        r"\bapi\.(?:(?:identity|data|compute|models)\.sylphx\.(?:com|ai)|sylphx\.ai)\b",
        re.IGNORECASE,
    )),
)

INDEPENDENT_CROSS_ENTITY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("parent-brand-leak", re.compile(r"\bsylphx\b", re.IGNORECASE)),
    ("parent-vat-leak", re.compile(r"\bGB502786295\b", re.IGNORECASE)),
    ("internal-runtime-name", re.compile(r"\banyagents\b", re.IGNORECASE)),
)

AI_SLOP_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("placeholder-person-sarah-chen", re.compile(r"\bSarah\s+Chen\b", re.IGNORECASE)),
    ("placeholder-company-acme-corp", re.compile(r"\bAcme\s+Corp(?:oration)?\b", re.IGNORECASE)),
    ("placeholder-lorem-ipsum", re.compile(r"\bLorem\s+ipsum\b", re.IGNORECASE)),
    ("placeholder-person-marcus-vance", re.compile(r"\bMarcus\s+Vance\b", re.IGNORECASE)),
    ("placeholder-person-elena-rostova", re.compile(r"\bElena\s+Rostova\b", re.IGNORECASE)),
)

PROBE_KIND_ORDER = {
    "base": 0,
    "auth-negative": 1,
    "extra": 2,
    "llms-txt": 3,
    "metrics": 4,
    "sourcemap": 5,
    "sitemap-index": 6,
    "sitemap": 7,
    "sitemap-url": 8,
}


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # "error" or "warning"
    url: str
    probe_kind: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "url": self.url,
            "probe_kind": self.probe_kind,
            "message": self.message,
        }


@dataclass
class HttpResponse:
    url: str
    final_url: str
    status: int | None
    headers: list[tuple[str, str]]
    body: str
    elapsed_ms: int
    error: str | None = None
    redirect_chain: list[str] = field(default_factory=list)


@dataclass
class ProbeResult:
    url: str
    final_url: str
    probe_kind: str
    status: int | None
    elapsed_ms: int
    content_type: str
    cache_control: str
    hsts: str
    ts_utc: str = ""
    request_id: str | None = None
    revision_sha: str | None = None
    findings: list[Finding] = field(default_factory=list)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    def to_dict(self) -> dict[str, object]:
        return {
            "url": self.url,
            "final_url": self.final_url,
            "probe_kind": self.probe_kind,
            "status": self.status,
            "elapsed_ms": self.elapsed_ms,
            "ts_utc": self.ts_utc,
            "request_id": self.request_id,
            "revision_sha": self.revision_sha,
            "content_type": self.content_type,
            "cache_control": self.cache_control,
            "hsts": self.hsts,
            "ok": not self.errors,
            "actuator_hint": actuator_hint_for_findings(self.findings),
            "errors": [f.to_dict() for f in self.errors],
            "warnings": [f.to_dict() for f in self.warnings],
        }


@dataclass(frozen=True)
class OracleConfig:
    url: str
    extra_paths: tuple[str, ...] = ()
    entity_kind: str = "sylphx"
    sitemap_max: int = DEFAULT_SITEMAP_MAX
    sitemap_path: str = DEFAULT_SITEMAP_PATH
    sitemap_optional: bool = False
    check_llms_txt: bool = False
    check_metrics: bool = False
    check_sourcemap: bool = False
    require_request_id: bool = False
    forbid_retired_support_emails: bool = True
    expected_statuses: tuple[int, ...] = (200,)
    max_s_maxage: int = DEFAULT_MAX_S_MAXAGE
    require_hsts: bool = True
    require_public_cache: bool = False
    auth_negative: bool = False
    auth_cookie: str = DEFAULT_AUTH_COOKIE
    strict_envoy_headers: bool = False
    forbid_patterns: tuple[str, ...] = ()
    service: str = ""
    release_sha: str = ""
    expected_revision_sha: str = ""
    trace_id: str = ""
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    concurrency: int = DEFAULT_CONCURRENCY
    max_redirects: int = MAX_REDIRECTS
    max_body_bytes: int = MAX_BODY_BYTES
    user_agent: str = DEFAULT_USER_AGENT


class _TitleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_title = False
        self._skip_depth = 0
        self._chunks: list[str] = []
        self.title: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in ("script", "style", "template", "noscript"):
            self._skip_depth += 1
            return
        if lower == "title" and self._skip_depth == 0 and self.title is None:
            self._in_title = True
            self._chunks = []

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in ("script", "style", "template", "noscript"):
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if lower == "title" and self._in_title:
            self._in_title = False
            self.title = "".join(self._chunks).strip()

    def handle_data(self, data: str) -> None:
        if self._in_title and self._skip_depth == 0:
            self._chunks.append(data)


def extract_html_title(body: str) -> str | None:
    """Return the stripped text of the first HTML <title> outside script/style tags."""
    parser = _TitleParser()
    try:
        parser.feed(body)
        parser.close()
    except Exception:
        return None
    if parser.title is not None:
        return parser.title
    if parser._in_title:
        return "".join(parser._chunks).strip()
    return None


class _ScriptSrcParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.srcs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "script":
            return
        for key, val in attrs:
            if key.lower() == "src" and val:
                cleaned = val.strip()
                if cleaned:
                    self.srcs.append(cleaned)


def extract_script_sourcemap_urls(
    body: str,
    base_url: str,
    *,
    max_urls: int = MAX_SOURCEMAP_PROBES,
) -> list[str]:
    """Extract bounded same-origin `.js`/`.mjs` `.map` candidate URLs from HTML."""
    parser = _ScriptSrcParser()
    try:
        parser.feed(body)
        parser.close()
    except Exception:
        pass

    expected_origin = canonical_origin(base_url)
    candidates: list[str] = []
    seen: set[str] = set()

    for src in parser.srcs:
        resolved = urllib.parse.urljoin(base_url, src)
        parsed = urllib.parse.urlparse(resolved)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            continue
        if canonical_origin(resolved) != expected_origin:
            continue
        lower_path = parsed.path.lower()
        if not (lower_path.endswith(".js") or lower_path.endswith(".mjs")):
            continue
        map_url = urllib.parse.urlunparse((
            parsed.scheme.lower(),
            parsed.netloc,
            parsed.path + ".map",
            "",
            "",
            "",
        ))
        key = canonical_url_key(map_url)
        if key not in seen:
            seen.add(key)
            candidates.append(map_url)

    sampled = deterministic_sample(candidates, max_urls)
    if not sampled:
        for fallback_path in FALLBACK_SOURCEMAP_PATHS:
            fallback_url = resolve_target_url(base_url, fallback_path)
            key = canonical_url_key(fallback_url)
            if key not in seen:
                seen.add(key)
                sampled.append(fallback_url)
    return sampled


def is_sourcemap_json(body: str) -> bool:
    """Return True only when body is valid Source Map JSON (avoiding HTML SPA fallbacks)."""
    stripped = body.lstrip()
    if not stripped.startswith("{"):
        return False
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return False
    if not isinstance(data, dict):
        return False
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
        return False
    return any(key in data for key in ("mappings", "sources", "sections"))


def utc_now_rfc3339() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def scrub_text(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub secrets, bearer/API tokens, JWTs, and cookies before telemetry emission."""
    scrubbed = text
    for literal in extra_secrets:
        if literal and len(literal) >= 4:
            scrubbed = scrubbed.replace(literal, "[REDACTED]")
    for pattern, replacement in SECRET_SCRUB_PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)
    return scrubbed


def scrub_url(url: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Strip userinfo and redact sensitive query parameter values in URLs."""
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    query = parsed.query
    if query:
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
        redacted_pairs: list[tuple[str, str]] = []
        for k, v in pairs:
            lk = k.lower()
            if lk in SENSITIVE_QUERY_KEYS or any(
                marker in lk for marker in ("token", "secret", "password", "passwd", "cookie", "auth", "apikey", "api_key")
            ):
                redacted_pairs.append((k, "[REDACTED]"))
            else:
                redacted_pairs.append((k, scrub_text(v, extra_secrets)))
        query = urllib.parse.urlencode(redacted_pairs, safe="[]")
    rebuilt = urllib.parse.urlunparse((
        parsed.scheme,
        netloc or parsed.netloc,
        parsed.path,
        parsed.params,
        query,
        "",
    ))
    return scrub_text(rebuilt, extra_secrets)


def actuator_hint_for_findings(findings: list[Finding]) -> str:
    """Map probe findings to closed-loop actuator action (`none` | `auto_rollback` | `incident_packet`)."""
    error_codes_seen = [f.code for f in findings if f.severity == "error"]
    if not error_codes_seen:
        return "none"
    if any(code in AUTO_ROLLBACK_ERROR_CODES for code in error_codes_seen):
        return "auto_rollback"
    return "incident_packet"


def canonical_origin(url: str) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return scheme, netloc


def normalize_base_url(raw: str) -> str:
    value = raw.strip()
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"invalid base URL (expected http:// or https:// with hostname): {raw!r}")
    path = parsed.path or "/"
    return urllib.parse.urlunparse((
        parsed.scheme.lower(),
        parsed.netloc,
        path,
        "",
        parsed.query,
        "",
    ))


def resolve_target_url(base_url: str, path_or_url: str) -> str:
    raw = path_or_url.strip()
    if not raw:
        raise ValueError("empty path")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme:
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"unsupported target URL scheme or host: {raw!r}")
        return urllib.parse.urlunparse((
            parsed.scheme.lower(),
            parsed.netloc,
            parsed.path or "/",
            "",
            parsed.query,
            "",
        ))
    if not raw.startswith("/"):
        raw = "/" + raw
    base = urllib.parse.urlparse(base_url)
    return urllib.parse.urljoin(f"{base.scheme}://{base.netloc}/", raw)


def canonical_url_key(url: str) -> str:
    scheme, netloc = canonical_origin(url)
    parsed = urllib.parse.urlparse(url)
    path = parsed.path or "/"
    return urllib.parse.urlunparse((scheme, netloc, path, "", parsed.query, ""))


def deterministic_sample(items: list[str], limit: int) -> list[str]:
    """Select up to `limit` items deterministically spanning start, interior, and end."""
    if limit <= 0 or not items:
        return []
    n = len(items)
    if n <= limit:
        return list(items)
    if limit == 1:
        return [items[0]]
    indices = [round(i * (n - 1) / (limit - 1)) for i in range(limit)]
    return [items[idx] for idx in indices]


def parse_cache_control(header_values: list[str]) -> tuple[dict[str, str | None], list[str]]:
    """Parse one or more Cache-Control headers into lowercase directives."""
    directives: dict[str, str | None] = {}
    errors: list[str] = []
    combined = ",".join(v for v in header_values if v is not None)
    pos = 0
    length = len(combined)
    while pos < length:
        while pos < length and combined[pos] in " \t,":
            pos += 1
        if pos >= length:
            break
        start = pos
        while pos < length and combined[pos] not in "=, \t":
            pos += 1
        name = combined[start:pos].strip().lower()
        while pos < length and combined[pos] in " \t":
            pos += 1
        value: str | None = None
        if pos < length and combined[pos] == "=":
            pos += 1
            while pos < length and combined[pos] in " \t":
                pos += 1
            if pos < length and combined[pos] == '"':
                pos += 1
                buf: list[str] = []
                closed = False
                while pos < length:
                    ch = combined[pos]
                    if ch == "\\" and pos + 1 < length:
                        buf.append(combined[pos + 1])
                        pos += 2
                        continue
                    if ch == '"':
                        pos += 1
                        closed = True
                        break
                    buf.append(ch)
                    pos += 1
                if not closed:
                    errors.append(f"unterminated quoted value for directive {name!r}")
                value = "".join(buf)
            else:
                vstart = pos
                while pos < length and combined[pos] not in ",":
                    pos += 1
                value = combined[vstart:pos].strip()
        if name:
            directives[name] = value
        while pos < length and combined[pos] != ",":
            pos += 1
    return directives, errors


def parse_non_negative_int(value: str | None) -> int | None:
    if value is None or not re.fullmatch(r"[0-9]+", value.strip()):
        return None
    return int(value.strip())


def parse_hsts_max_age(header_values: list[str]) -> int | None:
    """Return parsed HSTS max-age when valid and > 0, else None."""
    for raw in header_values:
        for part in raw.split(";"):
            token = part.strip()
            if not token:
                continue
            if "=" in token:
                key, val = token.split("=", 1)
                if key.strip().lower() == "max-age":
                    cleaned = val.strip().strip('"')
                    parsed = parse_non_negative_int(cleaned)
                    if parsed is not None and parsed > 0:
                        return parsed
                    return None
    return None


def _xml_local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def parse_sitemap_xml(xml_text: str) -> tuple[str, list[str]]:
    """Parse sitemap XML and return ('urlset' | 'sitemapindex', deduped locs)."""
    stripped = xml_text.lstrip("\ufeff \t\r\n")
    if not stripped:
        raise ValueError("empty sitemap XML body")
    try:
        root = ET.fromstring(stripped)
    except ET.ParseError as exc:
        raise ValueError(f"invalid sitemap XML: {exc}") from exc

    kind = _xml_local_name(root.tag)
    if kind == "urlset":
        child_tag = "url"
    elif kind == "sitemapindex":
        child_tag = "sitemap"
    else:
        raise ValueError(f"unexpected sitemap root element <{kind}>")

    locs: list[str] = []
    seen: set[str] = set()
    for child in root:
        if _xml_local_name(child.tag) != child_tag:
            continue
        for sub in child:
            if _xml_local_name(sub.tag) == "loc" and sub.text:
                loc = sub.text.strip()
                if loc and loc not in seen:
                    seen.add(loc)
                    locs.append(loc)
    return kind, locs


def _decompress_bounded(raw: bytes, encoding: str, limit: int) -> bytes:
    enc = encoding.strip().lower()
    if not enc or enc == "identity":
        return raw[:limit]
    if "gzip" in enc:
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        return decompressor.decompress(raw, limit)
    if "deflate" in enc:
        try:
            decompressor = zlib.decompressobj(zlib.MAX_WBITS)
            return decompressor.decompress(raw, limit)
        except zlib.error:
            decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
            return decompressor.decompress(raw, limit)
    return raw[:limit]


class _BoundedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, max_redirects: int) -> None:
        super().__init__()
        self.max_redirects = max_redirects
        self.chain: list[str] = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if len(self.chain) >= self.max_redirects:
            raise urllib.error.HTTPError(
                req.full_url, code, f"exceeded max redirects ({self.max_redirects})", headers, fp
            )
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            raise urllib.error.URLError(f"refused non-HTTP redirect target: {newurl!r}")
        self.chain.append(newurl)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and canonical_origin(req.full_url) != canonical_origin(newurl):
            new_req.remove_header("Cookie")
            new_req.remove_header("Authorization")
        return new_req


def _read_bounded_body(stream, headers: list[tuple[str, str]], max_body_bytes: int) -> str:
    raw = stream.read(max_body_bytes + 1)
    encoding = ""
    for k, v in headers:
        if k.lower() == "content-encoding":
            encoding = v
            break
    try:
        data = _decompress_bounded(raw, encoding, max_body_bytes)
    except (OSError, zlib.error, gzip.BadGzipFile):
        data = raw[:max_body_bytes]
    return data.decode("utf-8", errors="replace")


def fetch_url(
    url: str,
    *,
    timeout: float,
    user_agent: str,
    max_redirects: int,
    max_body_bytes: int,
    extra_headers: dict[str, str] | None = None,
) -> HttpResponse:
    started = time.monotonic()
    req_headers = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml,application/json,text/plain;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip, identity",
    }
    if extra_headers:
        req_headers.update(extra_headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    redirect_handler = _BoundedRedirectHandler(max_redirects=max_redirects)
    opener = urllib.request.build_opener(redirect_handler)

    try:
        with opener.open(req, timeout=timeout) as resp:
            hdrs = list(resp.headers.items())
            body = _read_bounded_body(resp, hdrs, max_body_bytes)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return HttpResponse(
                url=url,
                final_url=resp.geturl(),
                status=resp.status,
                headers=hdrs,
                body=body,
                elapsed_ms=elapsed_ms,
                redirect_chain=list(redirect_handler.chain),
            )
    except urllib.error.HTTPError as exc:
        hdrs = list(exc.headers.items()) if exc.headers is not None else []
        body = ""
        try:
            body = _read_bounded_body(exc, hdrs, max_body_bytes)
        except Exception:
            body = ""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return HttpResponse(
            url=url,
            final_url=exc.geturl() or url,
            status=exc.code,
            headers=hdrs,
            body=body,
            elapsed_ms=elapsed_ms,
            redirect_chain=list(redirect_handler.chain),
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return HttpResponse(
            url=url,
            final_url=url,
            status=None,
            headers=[],
            body="",
            elapsed_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {exc}",
            redirect_chain=list(redirect_handler.chain),
        )


def _header_values(headers: list[tuple[str, str]], name: str) -> list[str]:
    target = name.lower()
    return [v for k, v in headers if k.lower() == target]


def _media_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def _is_html_response(content_type: str) -> bool:
    return _media_type(content_type) in ("text/html", "application/xhtml+xml")


def _is_html_or_md_response(content_type: str, url: str, probe_kind: str) -> bool:
    mt = _media_type(content_type)
    if mt in ("text/html", "application/xhtml+xml", "text/markdown", "text/x-markdown"):
        return True
    path = urllib.parse.urlparse(url).path.lower()
    if path.endswith(".md") or path.endswith("/llms.txt") or path.endswith("/llms-full.txt") or probe_kind == "llms-txt":
        return True
    return False


def _is_json_response(content_type: str) -> bool:
    mt = _media_type(content_type)
    return mt == "application/json" or mt.endswith("+json")


def _entity_rules(entity_kind: str) -> tuple[tuple[str, re.Pattern[str]], ...]:
    if entity_kind in INDEPENDENT_ENTITY_KINDS:
        return GLOBAL_CROSS_ENTITY_RULES + INDEPENDENT_CROSS_ENTITY_RULES
    return GLOBAL_CROSS_ENTITY_RULES


def scan_json_keys(data: object, url: str, probe_kind: str) -> list[Finding]:
    """Recursively inspect JSON keys for forbidden internal operational fields."""
    findings: list[Finding] = []
    stack: list[tuple[object, str, int]] = [(data, "$", 0)]
    visited = 0
    while stack and visited < MAX_JSON_NODES:
        node, path, depth = stack.pop()
        visited += 1
        if depth > MAX_JSON_DEPTH:
            continue
        if isinstance(node, dict):
            for key, val in node.items():
                key_str = str(key)
                child_path = f"{path}.{key_str}"
                if key_str in ZK_FORBIDDEN_JSON_KEYS:
                    findings.append(Finding(
                        code="zk_json_key",
                        severity="error",
                        url=url,
                        probe_kind=probe_kind,
                        message=f"forbidden internal JSON field {child_path}",
                    ))
                if isinstance(val, (dict, list)):
                    stack.append((val, child_path, depth + 1))
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                if isinstance(item, (dict, list)):
                    stack.append((item, f"{path}[{idx}]", depth + 1))
    return findings


def evaluate_response(
    resp: HttpResponse,
    *,
    probe_kind: str,
    config: OracleConfig,
    compiled_custom_patterns: list[tuple[str, re.Pattern[str]]],
    expected_statuses: tuple[int, ...] | None = None,
) -> ProbeResult:
    content_type = ", ".join(_header_values(resp.headers, "content-type"))
    cache_control = ", ".join(_header_values(resp.headers, "cache-control"))
    hsts = ", ".join(_header_values(resp.headers, "strict-transport-security"))
    req_id_vals = [v.strip() for v in _header_values(resp.headers, "x-request-id") if v.strip()]
    rev_sha_vals = [
        v.strip()
        for header_name in ("x-revision-sha", "x-sylphx-revision-sha")
        for v in _header_values(resp.headers, header_name)
        if v.strip()
    ]
    extra_secrets = (config.auth_cookie,) if config.auth_negative and config.auth_cookie else ()
    request_id = scrub_text(req_id_vals[0], extra_secrets) if req_id_vals else None
    revision_sha = rev_sha_vals[0] if rev_sha_vals else None

    result = ProbeResult(
        url=resp.url,
        final_url=resp.final_url,
        probe_kind=probe_kind,
        status=resp.status,
        elapsed_ms=resp.elapsed_ms,
        content_type=content_type,
        cache_control=cache_control,
        hsts=hsts,
        ts_utc=utc_now_rfc3339(),
        request_id=request_id,
        revision_sha=revision_sha,
    )

    if resp.error is not None or resp.status is None:
        result.findings.append(Finding(
            code="transport_error",
            severity="error",
            url=resp.url,
            probe_kind=probe_kind,
            message=scrub_text(resp.error or "request failed without an HTTP status", extra_secrets),
        ))
        return result

    allowed_statuses = expected_statuses if expected_statuses is not None else config.expected_statuses
    if probe_kind == "metrics":
        if resp.status == 200:
            result.findings.append(Finding(
                code="metrics_exposed",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message="/metrics endpoint is publicly exposed (HTTP 200); must return 401/403/404",
            ))
        elif resp.status not in METRICS_ALLOWED_REFUSAL_STATUSES:
            allowed_str = "/".join(str(s) for s in METRICS_ALLOWED_REFUSAL_STATUSES)
            result.findings.append(Finding(
                code="unexpected_status",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"expected refusal HTTP {allowed_str} for /metrics, got {resp.status}",
            ))
        prom_match = PROMETHEUS_EXPOSITION_RE.search(resp.body)
        if prom_match:
            result.findings.append(Finding(
                code="metrics_prometheus_leak",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"/metrics leaked Prometheus exposition marker: matched {prom_match.group(0).strip()!r}",
            ))
    elif probe_kind == "sourcemap":
        if resp.status == 200 and is_sourcemap_json(resp.body):
            result.findings.append(Finding(
                code="sourcemap_exposed",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message="public source map exposed (HTTP 200 valid Source Map JSON)",
            ))
    elif resp.status not in allowed_statuses:
        expected_str = ",".join(str(s) for s in allowed_statuses)
        result.findings.append(Finding(
            code="unexpected_status",
            severity="error",
            url=resp.url,
            probe_kind=probe_kind,
            message=f"expected HTTP {expected_str}, got {resp.status}",
        ))

    # 0. Prod Release Freshness Parity (DM #10996/#10997 G15)
    expected_rev = config.expected_revision_sha.strip()
    if probe_kind == "base" and expected_rev:
        if not re.fullmatch(r"[0-9a-fA-F]{7,40}", expected_rev):
            raise ValueError(f"--expected-revision-sha must be 7-40 hex chars (got {expected_rev!r})")
        if not revision_sha:
            result.findings.append(Finding(
                code="revision_sha_missing",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=(
                    f"missing x-revision-sha / x-sylphx-revision-sha header; "
                    f"cannot prove live serving matches expected revision {expected_rev!r}"
                ),
            ))
        else:
            obs_norm = revision_sha.strip().lower()
            exp_norm = expected_rev.lower()
            if not (obs_norm.startswith(exp_norm) or exp_norm.startswith(obs_norm)):
                result.findings.append(Finding(
                    code="revision_drift",
                    severity="error",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message=(
                        f"live revision SHA {revision_sha!r} drifted from expected "
                        f"admitted revision {expected_rev!r}"
                    ),
                ))

    # 1. Strict-Transport-Security
    if config.require_hsts:
        hsts_vals = _header_values(resp.headers, "strict-transport-security")
        if not hsts_vals:
            result.findings.append(Finding(
                code="hsts_missing",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message="missing Strict-Transport-Security header",
            ))
        elif parse_hsts_max_age(hsts_vals) is None:
            result.findings.append(Finding(
                code="hsts_invalid",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"Strict-Transport-Security must set positive max-age (got {hsts!r})",
            ))

    # 2. Cache-Control & Set-Cookie invariants
    set_cookies = _header_values(resp.headers, "set-cookie")
    is_html_or_md = _is_html_or_md_response(content_type, resp.final_url, probe_kind)
    primary_cc_vals = _header_values(resp.headers, "cache-control")
    primary_directives, primary_parse_errors = parse_cache_control(primary_cc_vals)
    for err in primary_parse_errors:
        result.findings.append(Finding(
            code="cache_control_malformed",
            severity="error",
            url=resp.url,
            probe_kind=probe_kind,
            message=err,
        ))

    for cc_header in CACHE_CONTROL_HEADERS:
        vals = _header_values(resp.headers, cc_header)
        if not vals:
            continue
        directives, _ = parse_cache_control(vals)

        if is_html_or_md and "s-maxage" in directives:
            s_maxage = parse_non_negative_int(directives["s-maxage"])
            if s_maxage is None:
                result.findings.append(Finding(
                    code="cache_control_s_maxage_invalid",
                    severity="error",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message=f"{cc_header} has non-integer s-maxage={directives['s-maxage']!r}",
                ))
            elif s_maxage > config.max_s_maxage:
                result.findings.append(Finding(
                    code="cache_control_s_maxage_excessive",
                    severity="error",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message=(
                        f"{cc_header} s-maxage={s_maxage} exceeds max {config.max_s_maxage}s "
                        f"on HTML/Markdown response"
                    ),
                ))

        if cc_header != "cache-control" and is_html_or_md and "max-age" in directives:
            cdn_max_age = parse_non_negative_int(directives["max-age"])
            if cdn_max_age is not None and cdn_max_age > config.max_s_maxage:
                result.findings.append(Finding(
                    code="cache_control_s_maxage_excessive",
                    severity="error",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message=f"{cc_header} max-age={cdn_max_age} exceeds max {config.max_s_maxage}s",
                ))

        if set_cookies and ("public" in directives or "s-maxage" in directives):
            result.findings.append(Finding(
                code="set_cookie_on_public_cache",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"Set-Cookie returned alongside shared caching in {cc_header}: {', '.join(vals)!r}",
            ))

        if probe_kind == "auth-negative" and ("public" in directives or "s-maxage" in directives):
            result.findings.append(Finding(
                code="auth_negative_public_cache_leak",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=(
                    f"authenticated-negative Cookie probe returned shared caching in {cc_header}: "
                    f"{', '.join(vals)!r}"
                ),
            ))

    if probe_kind == "auth-negative":
        if not primary_cc_vals:
            result.findings.append(Finding(
                code="auth_negative_cache_control_missing",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message="authenticated-negative Cookie probe omitted Cache-Control (expected private or no-store)",
            ))
        elif not ({"private", "no-store", "no-cache"} & set(primary_directives)):
            result.findings.append(Finding(
                code="auth_negative_not_private",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=(
                    f"authenticated-negative Cookie probe Cache-Control lacks private/no-store/no-cache: "
                    f"{cache_control!r}"
                ),
            ))

    if probe_kind == "base" and config.require_public_cache:
        s_max = parse_non_negative_int(primary_directives.get("s-maxage"))
        m_age = parse_non_negative_int(primary_directives.get("max-age"))
        has_bounded_ttl = (
            (s_max is not None and 0 < s_max <= config.max_s_maxage)
            or (m_age is not None and 0 < m_age <= config.max_s_maxage)
        )
        if (
            not primary_cc_vals
            or "public" not in primary_directives
            or "private" in primary_directives
            or "no-store" in primary_directives
            or not has_bounded_ttl
        ):
            result.findings.append(Finding(
                code="public_cache_required",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=(
                    f"base URL requires public bounded Cache-Control (<= {config.max_s_maxage}s), "
                    f"got {cache_control or '<missing>'!r}"
                ),
            ))

    # 3. Zero-knowledge & cross-entity header checks
    entity_rules = _entity_rules(config.entity_kind)
    seen_header_findings: set[tuple[str, str]] = set()
    for name, val in resp.headers:
        lower_name = name.lower()
        if lower_name in ZK_FORBIDDEN_HEADERS or lower_name.startswith(ZK_FORBIDDEN_HEADER_PREFIXES):
            key = ("zk_header", lower_name)
            if key not in seen_header_findings:
                seen_header_findings.add(key)
                result.findings.append(Finding(
                    code="zk_header",
                    severity="error",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message=f"forbidden internal response header {lower_name!r}",
                ))
        if lower_name == "server" and ZK_FORBIDDEN_SERVER_RE.search(val):
            result.findings.append(Finding(
                code="zk_header",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"server header leaks internal infrastructure: {val!r}",
            ))
        if lower_name.startswith("x-envoy-") or (lower_name == "server" and ENVOY_SERVER_RE.search(val)):
            key = ("zk_envoy_header", lower_name)
            if key not in seen_header_findings:
                seen_header_findings.add(key)
                result.findings.append(Finding(
                    code="zk_envoy_header",
                    severity="error" if config.strict_envoy_headers else "warning",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message=f"Envoy proxy header exposed ({lower_name}: {val!r})",
                ))
        for rule_name, pattern in entity_rules:
            if pattern.search(val):
                key = ("cross_entity_header", f"{lower_name}:{rule_name}")
                if key not in seen_header_findings:
                    seen_header_findings.add(key)
                    result.findings.append(Finding(
                        code="cross_entity_header",
                        severity="error",
                        url=resp.url,
                        probe_kind=probe_kind,
                        message=f"cross-entity leak ({rule_name}) in header {lower_name!r}",
                    ))

    # 3b. Optional opaque x-request-id enforcement for support-to-trace correlation
    if config.require_request_id and probe_kind not in ("metrics", "sourcemap"):
        if not req_id_vals:
            result.findings.append(Finding(
                code="request_id_missing",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message="missing opaque x-request-id response header",
            ))
        elif any(INTERNAL_ID_RE.search(val) for val in req_id_vals):
            result.findings.append(Finding(
                code="zk_header",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message="x-request-id header leaks internal identifier prefix",
            ))

    # 4. SSR sanity on HTML responses (skip negative security probes)
    if probe_kind not in ("metrics", "sourcemap") and _is_html_response(content_type) and resp.status in allowed_statuses:
        if not resp.body.strip():
            result.findings.append(Finding(
                code="ssr_empty_html",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message="HTML response body is empty",
            ))
        else:
            title = extract_html_title(resp.body)
            if not title:
                result.findings.append(Finding(
                    code="ssr_missing_title",
                    severity="error",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message="HTML response lacks a non-empty <title> element",
                ))
    elif probe_kind == "llms-txt" and resp.status in allowed_statuses and not resp.body.strip():
        result.findings.append(Finding(
            code="llms_txt_empty",
            severity="error",
            url=resp.url,
            probe_kind=probe_kind,
            message="/llms.txt response body is empty",
        ))

    # 5. JSON ZK key checks (skip exposed sourcemap payloads, already reported via sourcemap_exposed)
    body_stripped = resp.body.lstrip()
    should_parse_json = probe_kind != "sourcemap" and (
        _is_json_response(content_type)
        or (body_stripped.startswith(("{", "[")) and not _is_html_response(content_type))
    )
    if should_parse_json and body_stripped:
        try:
            parsed_json = json.loads(resp.body)
        except json.JSONDecodeError:
            if _is_json_response(content_type):
                result.findings.append(Finding(
                    code="invalid_json",
                    severity="error",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message="JSON Content-Type response failed to parse as JSON",
                ))
        else:
            result.findings.extend(scan_json_keys(parsed_json, resp.url, probe_kind))

    # 6. Body pattern scans: ZK, retired support emails, cross-entity, AI slop, and caller-supplied patterns
    for rule_name, pattern in ZK_BODY_RULES:
        match = pattern.search(resp.body)
        if match:
            result.findings.append(Finding(
                code="zk_body",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"zero-knowledge body leak ({rule_name}): matched {scrub_text(match.group(0), extra_secrets)!r}",
            ))

    if config.forbid_retired_support_emails:
        for rule_name, pattern in RETIRED_SUPPORT_EMAIL_RULES:
            match = pattern.search(resp.body)
            if match:
                result.findings.append(Finding(
                    code="retired_support_email",
                    severity="error",
                    url=resp.url,
                    probe_kind=probe_kind,
                    message=f"retired support email ({rule_name}): matched {match.group(0)!r}",
                ))

    for rule_name, pattern in entity_rules:
        match = pattern.search(resp.body)
        if match:
            result.findings.append(Finding(
                code="cross_entity_body",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"cross-entity contamination ({rule_name}): matched {scrub_text(match.group(0), extra_secrets)!r}",
            ))

    for rule_name, pattern in AI_SLOP_RULES:
        match = pattern.search(resp.body)
        if match:
            result.findings.append(Finding(
                code="ai_slop_body",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"placeholder copy ({rule_name}): matched {match.group(0)!r}",
            ))

    for raw_pattern, compiled in compiled_custom_patterns:
        match = compiled.search(resp.body)
        if match:
            result.findings.append(Finding(
                code="forbidden_pattern",
                severity="error",
                url=resp.url,
                probe_kind=probe_kind,
                message=f"forbidden pattern {raw_pattern!r} matched {scrub_text(match.group(0), extra_secrets)!r}",
            ))

    return result


def _validate_sitemap_locs(
    locs: list[str],
    *,
    expected_origin: tuple[str, str],
    source_url: str,
    probe_kind: str,
) -> tuple[list[str], list[Finding]]:
    valid: list[str] = []
    findings: list[Finding] = []
    for loc in locs:
        parsed = urllib.parse.urlparse(loc)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            findings.append(Finding(
                code="sitemap_invalid_url",
                severity="error",
                url=source_url,
                probe_kind=probe_kind,
                message=f"sitemap entry has invalid URL {loc!r}",
            ))
            continue
        if canonical_origin(loc) != expected_origin:
            findings.append(Finding(
                code="sitemap_cross_origin",
                severity="error",
                url=source_url,
                probe_kind=probe_kind,
                message=(
                    f"sitemap entry {loc!r} does not match target origin "
                    f"{expected_origin[0]}://{expected_origin[1]}"
                ),
            ))
            continue
        valid.append(loc)
    return valid, findings


def run_oracle(config: OracleConfig) -> dict[str, object]:
    """Execute all configured live surface probes concurrently and return a JSON-serializable report."""
    started = time.monotonic()
    base_url = normalize_base_url(config.url)
    entity_kind = config.entity_kind.strip().lower()
    if entity_kind not in VALID_ENTITY_KINDS:
        raise ValueError(f"unsupported entity_kind {config.entity_kind!r}; expected one of {VALID_ENTITY_KINDS}")
    if config.sitemap_max < 0:
        raise ValueError("sitemap_max must be >= 0")
    if config.max_s_maxage < 0:
        raise ValueError("max_s_maxage must be >= 0")
    if config.timeout <= 0:
        raise ValueError("timeout must be > 0")
    if config.concurrency < 1:
        raise ValueError("concurrency must be >= 1")

    compiled_custom: list[tuple[str, re.Pattern[str]]] = []
    for raw in config.forbid_patterns:
        text = raw.strip()
        if not text:
            continue
        try:
            compiled_custom.append((text, re.compile(text, re.IGNORECASE)))
        except re.error as exc:
            raise ValueError(f"invalid forbid_pattern {text!r}: {exc}") from exc

    trace_id = config.trace_id.strip().lower() if config.trace_id else secrets.token_hex(16)
    if not re.fullmatch(r"[0-9a-f]{32}", trace_id):
        raise ValueError(f"invalid trace_id {config.trace_id!r}; expected 32 lowercase hex characters")
    service = config.service.strip() or (urllib.parse.urlparse(base_url).hostname or "unknown")
    release_sha = config.release_sha.strip()

    normalized_config = OracleConfig(
        **{
            **config.__dict__,
            "url": base_url,
            "entity_kind": entity_kind,
            "service": service,
            "release_sha": release_sha,
            "trace_id": trace_id,
        }
    )

    results: list[ProbeResult] = []
    probed_keys: set[str] = {canonical_url_key(base_url)}

    initial_jobs: list[tuple[str, str, dict[str, str] | None, tuple[int, ...] | None]] = [
        ("base", base_url, None, normalized_config.expected_statuses),
    ]
    if normalized_config.auth_negative:
        initial_jobs.append((
            "auth-negative",
            base_url,
            {"Cookie": normalized_config.auth_cookie},
            normalized_config.expected_statuses,
        ))
    for path in normalized_config.extra_paths:
        target = resolve_target_url(base_url, path)
        key = canonical_url_key(target)
        if key not in probed_keys:
            probed_keys.add(key)
            initial_jobs.append(("extra", target, None, normalized_config.expected_statuses))

    if normalized_config.check_llms_txt:
        llms_url = resolve_target_url(base_url, "/llms.txt")
        key = canonical_url_key(llms_url)
        if key not in probed_keys:
            probed_keys.add(key)
            initial_jobs.append(("llms-txt", llms_url, None, (200,)))

    if normalized_config.check_metrics:
        metrics_url = resolve_target_url(base_url, METRICS_PATH)
        initial_jobs.append(("metrics", metrics_url, None, METRICS_ALLOWED_REFUSAL_STATUSES))

    sitemap_url = (
        resolve_target_url(base_url, normalized_config.sitemap_path)
        if normalized_config.sitemap_max > 0
        else None
    )

    def _fetch(target_url: str, extra_headers: dict[str, str] | None = None) -> HttpResponse:
        return fetch_url(
            target_url,
            timeout=normalized_config.timeout,
            user_agent=normalized_config.user_agent,
            max_redirects=normalized_config.max_redirects,
            max_body_bytes=normalized_config.max_body_bytes,
            extra_headers=extra_headers,
        )

    sitemap_discovered_total = 0
    sitemap_sampled_count = 0
    sitemap_skipped = False
    base_resp: HttpResponse | None = None

    with ThreadPoolExecutor(max_workers=normalized_config.concurrency) as pool:
        future_map = {
            pool.submit(_fetch, target_url, hdrs): (kind, target_url, statuses)
            for kind, target_url, hdrs, statuses in initial_jobs
        }
        sitemap_future = pool.submit(_fetch, sitemap_url) if sitemap_url else None

        base_final_origin = canonical_origin(base_url)
        for fut in as_completed(future_map):
            kind, _, statuses = future_map[fut]
            resp = fut.result()
            if kind == "base":
                base_resp = resp
                if resp.status is not None:
                    base_final_origin = canonical_origin(resp.final_url)
            results.append(evaluate_response(
                resp,
                probe_kind=kind,
                config=normalized_config,
                compiled_custom_patterns=compiled_custom,
                expected_statuses=statuses,
            ))

        if normalized_config.check_sourcemap:
            sourcemap_base = (
                base_resp.final_url
                if base_resp is not None and base_resp.status is not None
                else base_url
            )
            sourcemap_body = base_resp.body if base_resp is not None and base_resp.error is None else ""
            sourcemap_urls = extract_script_sourcemap_urls(sourcemap_body, sourcemap_base)
            if sourcemap_urls:
                sm_futures = {pool.submit(_fetch, sm_url): sm_url for sm_url in sourcemap_urls}
                for fut in as_completed(sm_futures):
                    results.append(evaluate_response(
                        fut.result(),
                        probe_kind="sourcemap",
                        config=normalized_config,
                        compiled_custom_patterns=compiled_custom,
                        expected_statuses=(),
                    ))

        if sitemap_future is not None and sitemap_url is not None:
            root_resp = sitemap_future.result()
            if normalized_config.sitemap_optional and root_resp.status == 404:
                sitemap_skipped = True
            else:
                discovered_urls: list[str] = []
                seen_urls: set[str] = set()
                pending_sitemaps: list[tuple[str, HttpResponse, int]] = [(sitemap_url, root_resp, 0)]
                visited_sitemaps: set[str] = {canonical_url_key(sitemap_url)}

                while pending_sitemaps:
                    next_child_urls: list[tuple[str, int]] = []
                    for sm_url, sm_resp, depth in pending_sitemaps:
                        sm_kind = "sitemap"
                        sm_eval = evaluate_response(
                            sm_resp,
                            probe_kind=sm_kind,
                            config=normalized_config,
                            compiled_custom_patterns=compiled_custom,
                            expected_statuses=(200,),
                        )
                        if sm_resp.status == 200 and sm_resp.error is None:
                            try:
                                xml_kind, locs = parse_sitemap_xml(sm_resp.body)
                            except ValueError as exc:
                                sm_eval.findings.append(Finding(
                                    code="sitemap_parse_error",
                                    severity="error",
                                    url=sm_url,
                                    probe_kind=sm_kind,
                                    message=str(exc),
                                ))
                            else:
                                if xml_kind == "sitemapindex":
                                    sm_eval.probe_kind = "sitemap-index"
                                    sm_eval.findings = [
                                        replace(f, probe_kind="sitemap-index") for f in sm_eval.findings
                                    ]
                                valid_locs, loc_findings = _validate_sitemap_locs(
                                    locs,
                                    expected_origin=base_final_origin,
                                    source_url=sm_url,
                                    probe_kind=sm_eval.probe_kind,
                                )
                                sm_eval.findings.extend(loc_findings)
                                if not locs:
                                    sm_eval.findings.append(Finding(
                                        code="sitemap_empty",
                                        severity="error",
                                        url=sm_url,
                                        probe_kind=sm_eval.probe_kind,
                                        message=f"{xml_kind} contains zero <loc> entries",
                                    ))
                                elif xml_kind == "sitemapindex":
                                    if depth >= MAX_SITEMAP_DEPTH:
                                        sm_eval.findings.append(Finding(
                                            code="sitemap_depth_exceeded",
                                            severity="error",
                                            url=sm_url,
                                            probe_kind="sitemap-index",
                                            message=f"nested sitemapindex exceeded max depth {MAX_SITEMAP_DEPTH}",
                                        ))
                                    else:
                                        child_cap = max(normalized_config.sitemap_max, 8)
                                        for child in deterministic_sample(valid_locs, child_cap):
                                            ckey = canonical_url_key(child)
                                            if ckey not in visited_sitemaps:
                                                visited_sitemaps.add(ckey)
                                                next_child_urls.append((child, depth + 1))
                                else:
                                    for loc in valid_locs:
                                        lkey = canonical_url_key(loc)
                                        if lkey not in seen_urls:
                                            seen_urls.add(lkey)
                                            discovered_urls.append(loc)
                        results.append(sm_eval)

                    pending_sitemaps = []
                    if next_child_urls:
                        child_futures = {
                            pool.submit(_fetch, child_url): (child_url, child_depth)
                            for child_url, child_depth in next_child_urls
                        }
                        for fut in as_completed(child_futures):
                            child_url, child_depth = child_futures[fut]
                            pending_sitemaps.append((child_url, fut.result(), child_depth))

                sitemap_discovered_total = len(discovered_urls)
                candidates = [u for u in discovered_urls if canonical_url_key(u) not in probed_keys]
                sampled_urls = deterministic_sample(candidates, normalized_config.sitemap_max)
                sitemap_sampled_count = len(sampled_urls)

                if sampled_urls:
                    url_futures = {pool.submit(_fetch, u): u for u in sampled_urls}
                    for fut in as_completed(url_futures):
                        resp = fut.result()
                        results.append(evaluate_response(
                            resp,
                            probe_kind="sitemap-url",
                            config=normalized_config,
                            compiled_custom_patterns=compiled_custom,
                            expected_statuses=(200,),
                        ))

    results.sort(key=lambda r: (PROBE_KIND_ORDER.get(r.probe_kind, 99), r.url))
    all_errors = [f for r in results for f in r.errors]
    all_warnings = [f for r in results for f in r.warnings]
    elapsed_ms = int((time.monotonic() - started) * 1000)
    extra_secrets = (
        (normalized_config.auth_cookie,)
        if normalized_config.auth_negative and normalized_config.auth_cookie
        else ()
    )
    inferred_release_sha = normalized_config.release_sha or next(
        (r.revision_sha for r in results if r.revision_sha),
        "",
    )
    wide_events = [
        build_wide_event(
            r,
            trace_id=normalized_config.trace_id,
            service=normalized_config.service,
            release_sha=normalized_config.release_sha,
            extra_secrets=extra_secrets,
        )
        for r in results
    ]

    return {
        "target": scrub_url(base_url, extra_secrets),
        "entity_kind": entity_kind,
        "service": normalized_config.service,
        "trace_id": normalized_config.trace_id,
        "release_sha": inferred_release_sha or None,
        "ok": len(all_errors) == 0,
        "elapsed_ms": elapsed_ms,
        "summary": {
            "probed": len(results),
            "passed": sum(1 for r in results if not r.errors),
            "failed": sum(1 for r in results if r.errors),
            "errors": len(all_errors),
            "warnings": len(all_warnings),
            "sitemap_discovered": sitemap_discovered_total,
            "sitemap_sampled": sitemap_sampled_count,
            "sitemap_skipped": sitemap_skipped,
        },
        "failures": [f.to_dict() for f in all_errors],
        "warnings": [f.to_dict() for f in all_warnings],
        "probes": [r.to_dict() for r in results],
        "wide_events": wide_events,
    }


def build_wide_event(
    probe: ProbeResult,
    *,
    trace_id: str,
    service: str,
    release_sha: str,
    extra_secrets: tuple[str, ...] = (),
) -> dict[str, object]:
    """Build one canonical scrubbed `sylphx.wide_event.v1` record for a single probe."""
    clean_url = scrub_url(probe.url, extra_secrets)
    clean_final_url = scrub_url(probe.final_url, extra_secrets)
    parsed = urllib.parse.urlparse(clean_url)
    resolved_release_sha = (release_sha.strip() or (probe.revision_sha or "").strip()) or None
    issues = [
        {
            "code": f.code,
            "severity": f.severity,
            "message": scrub_text(f.message, extra_secrets),
        }
        for f in probe.findings
    ]
    return {
        "schema": WIDE_EVENT_SCHEMA,
        "ts_utc": probe.ts_utc or utc_now_rfc3339(),
        "trace_id": trace_id,
        "span_id": secrets.token_hex(8),
        "request_id": scrub_text(probe.request_id, extra_secrets) if probe.request_id else None,
        "service": service,
        "probe_kind": probe.probe_kind,
        "host": parsed.hostname or "",
        "route_template": parsed.path or "/",
        "url": clean_url,
        "final_url": clean_final_url,
        "http_method": "GET",
        "status_code": probe.status,
        "latency_ms": probe.elapsed_ms,
        "release_sha": resolved_release_sha,
        "weight": 1.0,
        "ok": not probe.errors,
        "issues": issues,
        "actuator_hint": actuator_hint_for_findings(probe.findings),
    }


def render_ndjson(events: list[dict[str, object]]) -> str:
    """Serialize `sylphx.wide_event.v1` records as compact NDJSON (one event per line)."""
    return "\n".join(json.dumps(ev, separators=(",", ":"), sort_keys=False) for ev in events)


def _md_cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_human_report(report: dict[str, object]) -> str:
    summary = report["summary"]
    assert isinstance(summary, dict)
    status_label = "PASS" if report["ok"] else "FAIL"
    lines = [
        f"## Live Surface Oracle — {status_label}",
        "",
        (
            f"- **Target:** `{report['target']}` (`entity_kind={report['entity_kind']}`)\n"
            f"- **Probes:** {summary['probed']} total ({summary['passed']} passed, {summary['failed']} failed) "
            f"in {report['elapsed_ms']}ms\n"
            f"- **Sitemap:** {summary['sitemap_discovered']} discovered, {summary['sitemap_sampled']} sampled"
            + (" (optional 404 skipped)" if summary["sitemap_skipped"] else "")
            + f"\n- **Findings:** {summary['errors']} error(s), {summary['warnings']} warning(s)"
        ),
        "",
    ]

    failures = report["failures"]
    assert isinstance(failures, list)
    if failures:
        lines.extend([
            "### Failures",
            "",
            "| Code | Probe | URL | Detail |",
            "| --- | --- | --- | --- |",
        ])
        for item in failures:
            lines.append(
                f"| `{_md_cell(item['code'])}` | `{_md_cell(item['probe_kind'])}` "
                f"| {_md_cell(item['url'])} | {_md_cell(item['message'])} |"
            )
        lines.append("")

    warnings = report["warnings"]
    assert isinstance(warnings, list)
    if warnings:
        lines.extend([
            "### Warnings",
            "",
            "| Code | Probe | URL | Detail |",
            "| --- | --- | --- | --- |",
        ])
        for item in warnings:
            lines.append(
                f"| `{_md_cell(item['code'])}` | `{_md_cell(item['probe_kind'])}` "
                f"| {_md_cell(item['url'])} | {_md_cell(item['message'])} |"
            )
        lines.append("")

    if not failures:
        lines.extend([
            "### Probed Surfaces",
            "",
            "| Probe | Status | Cache-Control | URL |",
            "| --- | --- | --- | --- |",
        ])
        probes = report["probes"]
        assert isinstance(probes, list)
        for item in probes:
            cc = item["cache_control"] or "<none>"
            lines.append(
                f"| `{_md_cell(item['probe_kind'])}` | `{_md_cell(item['status'])}` "
                f"| `{_md_cell(cc)}` | {_md_cell(item['url'])} |"
            )
        lines.append("")

    return "\n".join(lines)


def _split_list(raw: str) -> list[str]:
    items: list[str] = []
    for part in re.split(r"[\r\n,]+", raw):
        cleaned = part.strip()
        if cleaned:
            items.append(cleaned)
    return items


def _parse_statuses(raw: str) -> tuple[int, ...]:
    statuses: list[int] = []
    for item in _split_list(raw):
        if not re.fullmatch(r"[1-5][0-9]{2}", item):
            raise ValueError(f"invalid HTTP status code: {item!r}")
        statuses.append(int(item))
    if not statuses:
        raise ValueError("expected at least one HTTP status code")
    return tuple(dict.fromkeys(statuses))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify live HTTP surface invariants, headers, sitemap links, and zero-knowledge boundaries."
    )
    parser.add_argument("--url", required=True, help="Target base URL (https://... or http://... for local tests).")
    parser.add_argument(
        "--extra-paths",
        default="",
        help="Optional comma- or newline-separated extra paths or URLs to probe.",
    )
    parser.add_argument(
        "--entity-kind",
        default="sylphx",
        choices=VALID_ENTITY_KINDS,
        help="Cross-entity isolation profile (default: sylphx).",
    )
    parser.add_argument(
        "--sitemap-max",
        type=int,
        default=DEFAULT_SITEMAP_MAX,
        help=f"Maximum sitemap URLs to sample deterministically (0 disables crawl; default: {DEFAULT_SITEMAP_MAX}).",
    )
    parser.add_argument(
        "--sitemap-path",
        default=DEFAULT_SITEMAP_PATH,
        help=f"Path to sitemap XML (default: {DEFAULT_SITEMAP_PATH}).",
    )
    parser.add_argument(
        "--sitemap-optional",
        action="store_true",
        help="Skip sitemap crawl without failing when sitemap returns HTTP 404.",
    )
    parser.add_argument(
        "--check-llms-txt",
        action="store_true",
        help="Also probe /llms.txt and enforce status, headers, and non-empty body.",
    )
    parser.add_argument(
        "--check-metrics",
        action="store_true",
        help="Probe /metrics and fail if it returns HTTP 200 or Prometheus exposition markers.",
    )
    parser.add_argument(
        "--check-sourcemap",
        action="store_true",
        help="Probe discovered same-origin .js/.mjs .map twins (or fallback /assets/app.js.map, /main.js.map) and fail if HTTP 200 valid Source Map JSON is exposed.",
    )
    parser.add_argument(
        "--require-request-id",
        action="store_true",
        help="Require an opaque x-request-id header on responses for support-to-trace correlation.",
    )
    parser.add_argument(
        "--allow-retired-support-email",
        action="store_true",
        help="Allow legacy support@sylphx.com / support@spiron.ai addresses in response bodies.",
    )
    parser.add_argument(
        "--expected-status",
        default="200",
        help="Comma-separated expected HTTP status codes for base and extra paths (default: 200).",
    )
    parser.add_argument(
        "--max-s-maxage",
        type=int,
        default=DEFAULT_MAX_S_MAXAGE,
        help=f"Maximum allowed s-maxage seconds on HTML/Markdown responses (default: {DEFAULT_MAX_S_MAXAGE}).",
    )
    parser.add_argument(
        "--no-hsts",
        action="store_true",
        help="Disable the Strict-Transport-Security header requirement.",
    )
    parser.add_argument(
        "--require-public-cache",
        action="store_true",
        help="Require public, bounded Cache-Control on the anonymous base URL probe.",
    )
    parser.add_argument(
        "--auth-negative",
        action="store_true",
        help="Send an authenticated-negative Cookie probe to the base URL and forbid shared caching.",
    )
    parser.add_argument(
        "--auth-cookie",
        default=DEFAULT_AUTH_COOKIE,
        help=f"Cookie header value for --auth-negative (default: {DEFAULT_AUTH_COOKIE!r}).",
    )
    parser.add_argument(
        "--strict-envoy-headers",
        action="store_true",
        help="Treat exposed x-envoy-* or server: envoy headers as failures instead of warnings.",
    )
    parser.add_argument(
        "--forbid-pattern",
        action="append",
        default=[],
        help="Additional case-insensitive regex forbidden in response bodies (repeatable).",
    )
    parser.add_argument(
        "--forbid-patterns",
        default="",
        help="Additional newline-separated case-insensitive regexes forbidden in response bodies.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Per-request timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help=f"Maximum concurrent HTTP probes (default: {DEFAULT_CONCURRENCY}).",
    )
    parser.add_argument(
        "--user-agent",
        default=DEFAULT_USER_AGENT,
        help=f"HTTP User-Agent header (default: {DEFAULT_USER_AGENT!r}).",
    )
    parser.add_argument(
        "--service",
        default="",
        help="Service name emitted in sylphx.wide_event.v1 records (defaults to target hostname).",
    )
    parser.add_argument(
        "--release-sha",
        default="",
        help="Release commit SHA emitted in sylphx.wide_event.v1 records (falls back to x-revision-sha header).",
    )
    parser.add_argument(
        "--expected-revision-sha",
        default="",
        help="Fail with revision_drift / revision_sha_missing if base URL x-revision-sha / x-sylphx-revision-sha does not match.",
    )
    parser.add_argument(
        "--trace-id",
        default="",
        help="Optional 32-hex W3C trace_id shared across wide events for this run (auto-generated when omitted).",
    )
    parser.add_argument(
        "--ndjson",
        action="store_true",
        help="Emit one scrubbed sylphx.wide_event.v1 JSON object per probe as NDJSON on stdout.",
    )
    parser.add_argument(
        "--ndjson-out",
        default="",
        help="Optional path to write sylphx.wide_event.v1 NDJSON lines.",
    )
    parser.add_argument(
        "--json-out",
        default="",
        help="Optional path to write the JSON report.",
    )
    parser.add_argument(
        "--summary-out",
        default="",
        help="Optional path to append the human-readable Markdown summary (e.g. $GITHUB_STEP_SUMMARY).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        expected_statuses = _parse_statuses(args.expected_status)
        forbid_list = list(args.forbid_pattern)
        for line in args.forbid_patterns.splitlines():
            stripped = line.strip()
            if stripped:
                forbid_list.append(stripped)
        config = OracleConfig(
            url=args.url,
            extra_paths=tuple(_split_list(args.extra_paths)),
            entity_kind=args.entity_kind,
            sitemap_max=args.sitemap_max,
            sitemap_path=args.sitemap_path,
            sitemap_optional=args.sitemap_optional,
            check_llms_txt=args.check_llms_txt,
            check_metrics=args.check_metrics,
            check_sourcemap=args.check_sourcemap,
            require_request_id=args.require_request_id,
            forbid_retired_support_emails=not args.allow_retired_support_email,
            expected_statuses=expected_statuses,
            max_s_maxage=args.max_s_maxage,
            require_hsts=not args.no_hsts,
            require_public_cache=args.require_public_cache,
            auth_negative=args.auth_negative,
            auth_cookie=args.auth_cookie,
            strict_envoy_headers=args.strict_envoy_headers,
            forbid_patterns=tuple(forbid_list),
            service=args.service,
            release_sha=args.release_sha,
            expected_revision_sha=args.expected_revision_sha,
            trace_id=args.trace_id,
            timeout=args.timeout,
            concurrency=args.concurrency,
            user_agent=args.user_agent,
        )
        report = run_oracle(config)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    json_text = json.dumps(report, indent=2, sort_keys=False)
    wide_events = report.get("wide_events")
    assert isinstance(wide_events, list)
    ndjson_text = render_ndjson(wide_events)
    human_text = render_human_report(report)

    if args.ndjson:
        print(ndjson_text)
    else:
        print(json_text)
    print(human_text, file=sys.stderr)

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            fh.write(json_text + "\n")
    if args.ndjson_out:
        with open(args.ndjson_out, "w", encoding="utf-8") as fh:
            fh.write(ndjson_text + ("\n" if ndjson_text else ""))
    if args.summary_out:
        with open(args.summary_out, "a", encoding="utf-8") as fh:
            fh.write(human_text + "\n")

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
