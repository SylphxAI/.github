#!/usr/bin/env python3
"""Stack conformance: a ratchet on departures from the company's default stack.

The default stack uses Rust for backend services, PostgreSQL for service state,
SolidJS for web apps, and sylphx migrate for first-party schemas. Existing
departures are reported as notices in PRs; the optional shrinking baseline
(default .github/stack-departures.txt) records debt for standalone audits.
The checker reads committed manifests and config paths, not resolved build artifacts.

Product source also refuses literal vendor model version ids. Omit the id for
the organization's runtime default, or use a Sylphx AI
<provider>/<line>-latest alias. Catalog/routing owners and fixtures are exempt.
Existing pins have a separate model-pin category in the same shrinking baseline;
first adoption can seed only pins independently present at the base.

Subcommands:

  check --base REV --head REV   the pull-request gate: fail on new departures or
                                unauthorized baseline growth; unchanged
                                base findings need no baseline entry
  scan [--rev REV]              print the departures of one tree, one per
                                line, in baseline format (seeds a baseline)
  all DIR...                    scan each checkout at HEAD and print how many
                                have no departure at all

It reads git objects only, so base and head need no second checkout.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import importlib.util
import json
import os
import pathlib
import posixpath
import re
import subprocess
import sys
import time
import weakref
from collections import Counter

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: the regex reader below is enough.
    tomllib = None

BASELINE = ".github/stack-departures.txt"
STACK_STANDARD = "org:standards/universal-application-engineering-standard"
CLEAN_CUT = "org:rulings/de-glue-clean-cut-mandate"
CONVERGENCE_CATEGORIES = frozenset({"migration-config", "migration-package", "sqlite-runtime", "web-runtime"})
HOSTED_RECIPE = "hosted-dockerfile"
SHADOW_INSTRUCTION_CATEGORY = "shadow-instruction-file"
SHADOW_INSTRUCTION_NAMES = {"agents.md", "claude.md"}; MAX_ROOT_AGENTS_MD_LINES = 120
SHADOW_INSTRUCTION_FIXTURE_DIRS = {"fixtures", "__fixtures__", "testdata"}
RATCHET_FIXTURE_DIRS = SHADOW_INSTRUCTION_FIXTURE_DIRS | {"test", "tests", "__tests__", "docs"}
TEST_FILENAME = re.compile(r"^test_|[._-](?:test|spec)\.", re.I)
RETIRED_HOST_CATEGORY = "retired-split-api-hostname"
RLS_CATEGORY = "rls-without-force"
WHOLESALE_CATEGORY = "bespoke-partner-wholesale-route"
REGULAR_FILE_MODES = {"100644", "100755"}
SYMLINK_MODE = "120000"
ZK_PLUMBING = "zk-internal-api-plumbing-leak"
ZK_DOCS = "zk-public-docs-split-brain-leak"
ZK_WHITELABEL = "zk-cross-entity-whitelabel-leak"
ZK_LEGAL = "zk-public-legal-vendor-leak"
TREE_RATCHET_CATEGORIES = {HOSTED_RECIPE, SHADOW_INSTRUCTION_CATEGORY, RETIRED_HOST_CATEGORY, RLS_CATEGORY, WHOLESALE_CATEGORY,
                          ZK_PLUMBING, ZK_DOCS, ZK_WHITELABEL, ZK_LEGAL,
                          "strict-env-isolation-required", "ha-no-public-max-instances-one",
                          "ha-tier1-min-instances-floor", "ha-no-unwaived-recreate", "k8s-job-ttl-required",
                          "k8s-cronjob-bounds-required", "product-standard-opt-out-ttl",
                          "hq510-ssr-auth-theme-flash", "next-force-static-cache-bound", "client-ad-conversion-postback",
                          "product-platform-bypass", "engine-product-policy", "craton-purity", "retired-host-entity-contamination",
                          "no-bespoke-observability-sdk", "no-silent-error-swallow", "no-silent-conflict-swallow",
                          "no-operational-state-in-migrations", "no-product-workloads-in-infra",
                          "no-pr-xlarge-gate", "no-cancel-in-progress-trunk-verify",
                          "no-integration-test-binary-bloat", "no-orphan-cargo-workspace",
                          "no-sequential-sql-migrations",
                          "no-hardcoded-merge-runner", "no-pr-label-runner-routing",
                          "no-public-only-job-gate-in-private-repo",
                          "no-unsafe-browser-launch-flags", "no-new-rsa",
                          "keel-proprietary-perimeter", "no-legacy-ai-completions-endpoint",
                          "no-cell-asymmetry-drift", "no-string-matched-retry-whitelist", "no-public-saas-plumbing-leak",
                          "sylphx-migrate-lint-ci-parity", "no-dual-migration-dirs", "no-unbounded-dual-track", "ci-standard-no-adhoc-workflow", "ci-standard-5-gate-structure", "ci-standard-formal-proofs", "ci-standard-lean-no-sorry-or-axiom", "ci-standard-no-combined-rls-role", "ci-standard-no-unregistered-ignore"}
# api.sandboxes.sylphx.net is the dedicated isolated tenant-content origin,
# not a split platform API. Never redirect its traffic to the platform API.
RETIRED_HOSTS = re.compile(
    r"(?<![a-z0-9_.-])(?:api\.(?:identity|commerce|compute|data|events|observability|sandboxes)\.sylphx\.com"
    r"|sandboxes\.sylphx\.net|(?:api\.)?models\.sylphx\.ai"
    r"|registry-v2\.sylphx\.com|registry\.sylphx\.net)(?![a-z0-9_-]|\.[a-z0-9_.-])",
    re.I | re.ASCII,
)
PARTNER_PATH = "/partner-api/v1"
PARTNER_REGISTRATION = re.compile(
    r"\b(?P<register>route|route_service|nest|nest_service|add_route|add_api_route|path|HandleFunc|Handle|Group)"
    r"\s*\(\s*"
    r"|(?P<decorator>@)?\b(?:app|router|server|bp|blueprint|\w+(?:Router|_router))\s*\.\s*"
    r"(?P<verb>get|post|put|patch|delete|options|head|all|use|mount|GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD|Any)"
    r"\s*\(\s*"
)
PARTNER_LITERAL = re.compile(
    r"(?P<quote>[\"'\x60])(?:(?P<method>GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS) )?"
    r"(?P<path>/partner-api/v1(?:/[^\"'\x60\r\n]*)?)(?P=quote)"
)
ROUTER_SOURCE = {".rs", ".py", ".go", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}


# These are source boundaries, not a crawler or a semantic detector. Use exact
# path components/token boundaries so e.g. docs/specs and apiary are not pages.
ZK_PRIVATE_DIRS = (RATCHET_FIXTURE_DIRS - {"docs"}) | {
    ".github", "adr", "adrs", "spec", "specs", "runbooks", "internal", "scripts", "tools", "tooling",
    "ci", "policy", "policies", "vendor", "vendored", "node_modules", "bench", "benches",
    "test-support", "test-utils", "__mocks__", "__snapshots__",
}
ZK_GUARD_PATH = re.compile(
    r"(?:^|[._-])(?:stack[._-]conformance|deny[._-]?lists?|block[._-]?lists?|"
    r"guards?|baselines?|departures|grandfather|scans?|scanners?|gitleaks|"
    r"(?:audit|check)[._-](?:legacy|leaks?|secrets?))(?=$|[._-])",
)
ZK_BACKEND_DIRS = {"server", "backend", "api", "infra", "infrastructure", "deploy", "env"}
ZK_SERVER_FILE = re.compile(r"(?:^|[._-])(?:server|backend|env|config|router)(?=$|[._-])")
ZK_APP_DIRS = {"api", "app", "apps", "backend", "server", "services", "src", "web"}
ZK_WEB_DIR = re.compile(r"^(?:web|site|website|frontend|storefront|console)(?:$|[-_])|(?:[-_])web$")
ZK_WEB_DIRS = {"app", "pages", "routes", "public", "components", "layouts"}
ZK_LEGAL_PATH = re.compile(r"^(?:legal|privacy|terms)(?=$|[._-])")
ZK_CSP_PATH = re.compile(r"^(?:csp|content-security-policy)(?=$|[._-])")
ZK_OTHER_ENTITIES = {"epiowai", "cubeage", "ozyrixltd"}
ZK_WEB_SOURCE = {".ts", ".tsx", ".html", ".mdx"}


def zk_literals(*terms):
    alternatives = (re.escape(term) + (r"(?![@-]|\.[\w.-])" if term.endswith(".com") else "")
                    for term in terms)
    return re.compile(r"(?<!\w)(?:" + "|".join(alternatives) + r")(?!\w)", re.I)


ZK_PATTERNS = {
    ZK_PLUMBING: zk_literals("pure_crate", "native_postgres", "pureStatusSelfTransition",
                            "sylphx-apps-api/mgmt_surface", "Sylphx-Upstream-Provider"),
    ZK_DOCS: zk_literals("not routed at api.sylphx.com", "not served at api.sylphx.com",
                        "write to hi@sylphx.com", "fenced holder", "The environment has no namespace yet"),
    ZK_WHITELABEL: re.compile(
        r"(?<![a-z0-9_.-])(?:https://(?:(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?|\*)\.)+sylphx\.com"
        r"|mark\.sylphx\.com)(?![a-z0-9_@-]|\.[a-z0-9_.-])"
        r"|\btrading as Sylphx Money\b", re.I | re.ASCII,
    ),
    ZK_LEGAL: zk_literals("Hetzner Online GmbH", "OpenRouter"),
}
ZK_REMEDIES = {
    ZK_PLUMBING: "Keep implementation details out of API/application contracts.",
    ZK_DOCS: "Describe the supported public API and user-facing behavior.",
    ZK_WHITELABEL: "Use the customer-facing entity's own domain and legal identity.",
    ZK_LEGAL: "Use the approved recipient category in public legal copy.",
}


def zk_rules(path, separate_entity):
    parts = path.lower().split("/")
    *dirs, name = parts
    stem, suffix = posixpath.splitext(name)
    if (ZK_PRIVATE_DIRS.intersection(dirs) or TEST_FILENAME.search(name) or stem in {"test", "tests"}
            or any(ZK_GUARD_PATH.search(part) for part in parts)):
        return ()
    documentation = "docs" in dirs
    app_docs = parts[0] == "apps" and len(parts) >= 4 and parts[2] == "docs"
    public_docs = parts[:3] == ["web", "content", "docs"] or app_docs
    web = any(part in ZK_WEB_DIRS or ZK_WEB_DIR.search(part) for part in dirs)
    backend = bool(ZK_BACKEND_DIRS.intersection(dirs))
    config = bool({"config", "router"}.intersection(dirs) or ZK_SERVER_FILE.search(stem))
    legal = any(ZK_LEGAL_PATH.match(part) for part in parts)
    legal_content = (parts[:3] == ["packages", "content", "src"]
                     or parts[:2] == ["src", "lib"] and "legal" in dirs)
    rules = []
    if (suffix in ROUTER_SOURCE and not documentation
            and (ZK_APP_DIRS.intersection(dirs) or stem in {"api", "app", "server"})):
        rules.append(ZK_PLUMBING)
    web_copy = not (backend or config)
    # Inside a documented public root, api/ is a documentation section,
    # not a backend route. Only prose gets that more specific classification.
    public_prose = public_docs and suffix in {".md", ".mdx"}
    if public_prose or web_copy and (public_docs and suffix in ZK_WEB_SOURCE
                                     or name == "page.tsx" or suffix == ".mdx"):
        rules.append(ZK_DOCS)
    if separate_entity:
        web_source = public_prose or web_copy and (
            web or public_docs or legal_content or suffix in {".tsx", ".html", ".mdx"})
        csp = not backend and ZK_CSP_PATH.match(name)
        if parts == ["profile", "readme.md"] or suffix in ZK_WEB_SOURCE and (web_source or csp):
            rules.append(ZK_WHITELABEL)
    if (web_copy and legal and (web or documentation or legal_content)
            and (suffix in ZK_WEB_SOURCE | {".md", ".json"} or suffix == ".rs" and web)):
        rules.append(ZK_LEGAL)
    return rules


def zk_matches(rule, text):
    # Count by exact token (not one allowance for the entire category). Treat a
    # bare mark host and the same HTTPS host as one occurrence, not two rules.
    return Counter(match[0].lower().removeprefix("https://") for match in ZK_PATTERNS[rule].finditer(text))


def baseline_shard_dir(baseline: str) -> str:
    """Companion directory for sharded baseline files (e.g. .github/stack-departures.d)."""
    normalized = posixpath.normpath(baseline) if baseline.startswith("./") and not baseline.endswith("/") else baseline
    stem = normalized[:-4] if normalized.endswith(".txt") else normalized
    return stem + ".d"


def baseline_shard_paths(tree, baseline: str) -> list[str]:
    """Sorted .txt shard paths under the companion .d directory."""
    prefix = baseline_shard_dir(baseline) + "/"
    return sorted(p for p in tree.paths() if p.startswith(prefix) and p.endswith(".txt"))


def read_baseline(tree, baseline: str) -> str | None:
    """Read monolithic baseline file, companion .d/*.txt shards, or their union."""
    parts: list[str] = []
    monolithic = tree.read(baseline)
    if monolithic is not None:
        parts.append(monolithic)
    for shard in baseline_shard_paths(tree, baseline):
        text = tree.read(shard)
        if text is not None:
            parts.append(text)
    if not parts:
        return None
    return "\n".join(parts)

_architecture_spec = importlib.util.spec_from_file_location(
    "architecture", pathlib.Path(__file__).with_name("architecture.py"))
architecture = importlib.util.module_from_spec(_architecture_spec)
_architecture_spec.loader.exec_module(architecture)

ssr_flash = architecture.source_scope.load_sibling("ssr_flash")
web_ratchets = architecture.source_scope.load_sibling("web_ratchets")
storage_keys = architecture.source_scope.load_sibling("storage_keys")
platform_ratchets = architecture.source_scope.load_sibling("platform_ratchets")

model_pins = architecture.source_scope.load_sibling("model_pins")

no_force_push = architecture.source_scope.load_sibling("no_force_push")

adoption = architecture.source_scope.load_sibling("adoption")

_source_spec = importlib.util.spec_from_file_location(
    "source_provenance", pathlib.Path(__file__).resolve().parents[3] / "scripts/source_provenance.py")
source_provenance = importlib.util.module_from_spec(_source_spec)
_source_spec.loader.exec_module(source_provenance)

delivery_ratchets = architecture.source_scope.load_sibling("delivery_ratchets")

staged_retirement = architecture.source_scope.load_sibling("staged_retirement")

# Server frameworks whose presence as a runtime dependency makes a package a
# TypeScript backend.
SERVER_FRAMEWORKS = frozenset({
    "hono", "express", "fastify", "elysia", "koa", "@trpc/server",
    "@nestjs/core", "@hapi/hapi", "h3",
})

# Identify web containers separately from web stack conformance, so a legacy
# web app isn't also misclassified as a TypeScript backend service.
LEGACY_WEB_RUNTIME = frozenset({"next", "react"})
BENCHMARK_DIRS = frozenset({"bench", "benches", "benchmarks"})
WEB_PRODUCT_DIRS = frozenset({"web", "apps", "packages"})
DRIZZLE_PACKAGES = frozenset({"drizzle-orm", "drizzle-kit"})
WEB_FRAMEWORKS = frozenset({
    "next", "astro", "nuxt", "@sveltejs/kit", "@remix-run/node",
    "@remix-run/react", "react-router", "@react-router/node", "vite",
    "@tanstack/react-start", "@tanstack/start", "gatsby", "@angular/core",
    "vike", "waku", "@solidjs/start", "solid-js", "vinxi",
})

SKIP_DIRS = frozenset({
    "node_modules", "vendor", "target", "dist", "build", ".next", ".output", ".vinxi",
})

JS_RUNTIME_IMAGE = re.compile(r"^(node|nodejs\d*|bun)$")

# The executables that start a JavaScript service. A command that names none
# of them and does not start with a shell script runs something else.
JS_LAUNCHERS = frozenset({
    "bun", "bunx", "node", "npm", "npx", "pnpm", "yarn", "tsx", "sh", "bash",
    "docker-entrypoint.sh",
})


def partial_clone(repo):
    """Avoid extra Git processes for ordinary, complete repositories.

    Git records a partial clone in its config and marks downloaded promisor
    packs. Inspect those local markers; unfamiliar layouts take the safe,
    inventory-first path. Linked worktrees share their common object store.
    """
    root = pathlib.Path(repo).resolve()
    gitdir = pathlib.Path(os.environ.get("GIT_DIR", root / ".git"))
    if not gitdir.is_absolute():
        gitdir = root / gitdir
    try:
        if gitdir.is_file():
            marker = gitdir.read_text().strip()
            if not marker.startswith("gitdir: "):
                return True
            gitdir = (gitdir.parent / marker[8:]).resolve()
        elif not gitdir.is_dir():
            if (root / "HEAD").is_file() and (root / "config").is_file():
                gitdir = root  # A bare repository.
            else:
                return True
        common = gitdir
        if (gitdir / "commondir").is_file():
            common = (gitdir / (gitdir / "commondir").read_text().strip()).resolve()
        for config in {common / "config", gitdir / "config.worktree"}:
            if config.is_file() and re.search(
                    r"(?im)^\s*(?:promisor(?:\s*=\s*(?:true|yes|on|1))?\s*(?:[#;].*)?$|"
                    r"partialclone\s*=\s*\S+)", config.read_text()):
                return True
        return any((common / "objects" / "pack").glob("*.promisor"))
    except (OSError, UnicodeError):
        return True


def missing_git_objects(repo, rev):
    if not partial_clone(repo):
        return frozenset()
    tree = git(repo, "rev-parse", rev + "^{tree}").strip()
    return _missing_git_tree_objects(repo, tree)


def _missing_git_tree_objects(repo, tree):
    # --missing=print inventories promisor objects without triggering lazy
    # fetches. A sparse checkout may legitimately omit unsupported assets.
    out = git(repo, "rev-list", "--objects", "--no-object-names", "--missing=print", "--no-walk", tree)
    return frozenset(line[1:] for line in out.splitlines() if line.startswith("?"))


def blob_candidate(path):
    """Source, configuration and policy inputs; leave unrelated binary assets absent."""
    p = pathlib.PurePosixPath(path)
    # This scan inspects contents before excluding non-automation libraries;
    # its read domain includes test/docs sources other scans may exclude.
    if no_force_push.candidate(path):
        return True
    if (path == BASELINE
            or (path.startswith(baseline_shard_dir(BASELINE) + "/") and p.suffix == ".txt")
            or (path.startswith(".github/") and p.suffix in {".yml", ".yaml", ".json"})):
        return True
    if not model_pins.excluded(path) and p.suffix in model_pins.SOURCE:
        return True
    if not architecture.excluded(path) and (p.suffix in architecture.SOURCE | architecture.CONFIG
            or p.name in {".env.example", ".env.sample", "env.schema.json"}):
        return True
    return not skipped(path) and (p.name in {"package.json", "Cargo.toml", "sylphx.toml", "build.settings"}
        or p.suffix in {".rs", ".sql"} or p.name.startswith("Dockerfile") or not p.suffix)


class GitObjectFetchError(Exception):
    """A required source acquisition failed; stop instead of retrying other rules."""


def fetch_objects(repo, remote, *options, refs=(), payload=None, failure):
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    token = env.pop("GH_TOKEN", "")
    server = env.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    if token and re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", server):
        # Inspect Git's effective fetch URL, including any insteadOf rewrite.
        url = subprocess.run(["git", "-C", repo, "remote", "get-url", "--", remote],
                             text=True, errors="surrogateescape", stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env)
        if url.returncode == 0 and url.stdout.lower().startswith(server.lower() + "/"):
            existing = subprocess.run(["git", "-C", repo, "config", "--get-urlmatch", "http.extraHeader",
                                       url.stdout.rstrip("\n")], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      env=env)
            # Use the action token only if checkout did not leave its own auth.
            if not re.match(rb"\s*authorization\s*:", existing.stdout, re.I):
                settings = {
                    f"http.{server}/.extraHeader": "AUTHORIZATION: basic " +
                        base64.b64encode(("x-access-token:" + token).encode()).decode("ascii"),
                    f"http.{server}/.followRedirects": "false",
                }
                count = int(env.get("GIT_CONFIG_COUNT", "0"))
                for i, (key, value) in enumerate(settings.items(), count):
                    env[f"GIT_CONFIG_KEY_{i}"] = key
                    env[f"GIT_CONFIG_VALUE_{i}"] = value
                env["GIT_CONFIG_COUNT"] = str(count + len(settings))
                env.pop("GIT_CURL_VERBOSE", None)
                env.update(GIT_TRACE_CURL="0", GIT_TRACE_REDACT="1",
                           GIT_TRACE2_CONFIG_PARAMS="", GIT_TRACE2_ENV_VARS="")
    # Never emit transport diagnostics: Git can include authenticated URLs or
    # header values in them. Both acquisition paths must fail closed.
    try:
        result = subprocess.run(["git", "-C", repo, "-c", "fetch.negotiationAlgorithm=noop",
                                 "fetch", "--no-tags", "--recurse-submodules=no", *options,
                                 "--", remote, *refs], input=payload, text=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, timeout=60)
    except subprocess.TimeoutExpired:
        raise GitObjectFetchError(f"{failure} (timed out after 60s); source was not reviewed") from None
    if result.returncode:
        raise GitObjectFetchError(f"{failure} (exit {result.returncode}); source was not reviewed")


def fetch_missing_blobs(repo, rev, objects):
    """One explicit promisor fetch, never one automatic fetch per cat-file request."""
    config = subprocess.run(["git", "-C", repo, "config", "--get-regexp", r"^remote\..*\.promisor$"],
                            text=True, capture_output=True)
    remotes = [line.split()[0][7:-9] for line in config.stdout.splitlines()
               if len(line.split()) == 2 and line.split()[1].lower() in {"true", "yes", "on", "1"}]
    if not remotes:
        raise GitObjectFetchError("cannot bulk-fetch required Git blobs for " + rev +
                         ": blob:none/partial checkout has no configured promisor remote; source was not reviewed")
    print(f"stack conformance: bulk-fetching {len(objects)} missing candidate Git blobs for {rev}",
          file=sys.stderr, flush=True)
    # Direct blob wants work with blob:none; the filter still excludes unrelated objects.
    fetch_objects(repo, remotes[0], "--no-write-fetch-head", "--filter=blob:none", "--stdin",
                  payload="".join(oid + "\n" for oid in sorted(objects)),
                  failure="bulk-fetch of required Git blobs failed for " + rev)


class Tree:
    """Read-only view of one git revision."""

    def __init__(self, repo: str, rev: str, progress=None, blob_cache=None, extra_paths=()):
        self.repo, self.rev = repo, rev
        self._missing = missing_git_objects(repo, rev)
        self._progress = progress
        self._reads = 0
        self._last_progress = time.monotonic()
        self._blob_cache = blob_cache if blob_cache is not None else {}
        out = git(repo, "ls-tree", "-r", "-z", rev)
        self._paths = []
        self._blobs = {}
        self._entries = {}
        for entry in filter(None, out.split("\0")):
            metadata, path = entry.split("\t", 1)
            mode, kind, oid = metadata.split()
            self._entries[path] = (mode, oid)
            if mode != SYMLINK_MODE:
                self._paths.append(path)
            if kind == "blob" and mode in REGULAR_FILE_MODES:
                self._blobs[path] = oid
        self._reader = None
        self._finish = None
        self._prefetch(extra_paths, link_oids=self._link_oids(extra_paths))

    def _link_oids(self, paths):
        return {
            entry[1]
            for path in paths
            if (entry := self._entries.get(path)) is not None and entry[0] == SYMLINK_MODE
        }

    def entries(self):
        """All tracked leaf identities, including symlinks and gitlinks."""
        return self._entries

    def _prefetch(self, requested=(), *, link_oids=()):
        # Include every ordinary scan input in this tree in the same request.
        # An explicitly requested nonstandard baseline/Dockerfile is an input
        # too, independent of its extension. Missing assets need no download.
        if not self._missing:
            return
        objects = {oid for path, oid in self._blobs.items()
                   if oid in self._missing and (blob_candidate(path) or path in requested)}
        objects.update(self._missing.intersection(link_oids))
        if not objects:
            return
        fetch_missing_blobs(self.repo, self.rev, objects)
        self._missing = missing_git_objects(self.repo, self.rev)
        if objects & self._missing:
            raise GitObjectFetchError("bulk-fetch left required Git blobs missing for " + self.rev +
                             "; blob:none/partial checkout source was not reviewed")

    def paths(self) -> list[str]:
        """Scan paths; symlink metadata lives only in entries()."""
        return self._paths

    def blob_oid(self, path: str) -> str | None:
        if path.startswith("./") and not path.endswith("/"):
            path = posixpath.normpath(path)
        return self._blobs.get(path)

    def read(self, path: str, *, encoding_errors="strict") -> str | None:
        # Git interprets a leading ./ relative to the repository root. The
        # public --baseline argument may use it even though ls-tree never does.
        if path.startswith("./") and not path.endswith("/"):
            path = posixpath.normpath(path)
        oid = self._blobs.get(path)
        if oid is None:
            return None
        if oid in self._missing:
            self._prefetch({path})
        return self._read_blob(oid, encoding_errors)

    def symlink_targets(self):
        """Yield metadata-only links and their direct, committed file targets."""
        links = [(path, oid) for path, (mode, oid) in self._entries.items() if mode == SYMLINK_MODE]
        if not links:
            return
        self._prefetch(link_oids={oid for _, oid in links})
        directories = {""}
        for path in self._entries:
            parent = posixpath.dirname(path)
            while parent not in directories:
                directories.add(parent)
                parent = posixpath.dirname(parent)
        for path, oid in links:
            value = self._read_blob(oid, "surrogateescape")
            target = tracked_link_target(path, value, directories)
            yield path, target if target in self._blobs else None

    def _read_blob(self, oid, encoding_errors):
        self._reads += 1
        now = time.monotonic()
        if self._progress is not None and now - self._last_progress >= 5:
            self._progress(self._reads)
            self._last_progress = now
        if encoding_errors in ("strict", "surrogateescape") and oid in self._blob_cache:
            cached = self._blob_cache[oid]
            if isinstance(cached, str):
                return cached
            return None if encoding_errors == "strict" else cached[1]
        if self._reader is None:
            self._reader = subprocess.Popen(
                ["git", "-C", self.repo, "cat-file", "--batch"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
            # Short-lived Tree instances in the policy readers must reap their
            # child too; the callback holds the process, never the Tree itself.
            self._finish = weakref.finalize(self, self._close_reader, self._reader)
        reader = self._reader
        try:
            # Request immutable object IDs, so even newline-containing paths
            # cannot become extra batch commands. Read exactly the byte length:
            # blob contents may contain newlines, NULs or batch-looking text.
            reader.stdin.write(oid.encode("ascii") + b"\n")
            reader.stdin.flush()
            header = reader.stdout.readline().split()
            if len(header) != 3 or header[:2] != [oid.encode("ascii"), b"blob"]:
                self.close()
                return None
            contents = reader.stdout.read(int(header[2]))
            if len(contents) != int(header[2]) or reader.stdout.read(1) != b"\n":
                self.close()
                return None
            try:
                text = contents.decode("utf-8", errors="strict")
                self._blob_cache[oid] = text
                return text
            except UnicodeDecodeError:
                surr = contents.decode("utf-8", errors="surrogateescape")
                self._blob_cache[oid] = (None, surr)
                if encoding_errors == "strict":
                    return None
                if encoding_errors == "surrogateescape":
                    return surr
                return contents.decode("utf-8", errors=encoding_errors)
        except (OSError, ValueError):
            self.close()
            return None

    def read_model_source(self, path):
        # Vendor ids are ASCII. Preserve non-UTF-8 legacy source bytes without
        # guessing an encoding or silently skipping a model-bearing file.
        return self.read(path, encoding_errors="surrogateescape")

    @staticmethod
    def _close_reader(reader):
        try:
            reader.stdin.close()
        except BrokenPipeError:
            pass  # A failed Git process may already have closed its input.
        reader.stdout.close()
        reader.wait()

    def close(self):
        if self._finish is not None:
            self._finish()
        self._reader = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class DictTree:
    """A tree from a dict of path -> text (tests)."""

    def __init__(self, files: dict[str, str]):
        self.files = files

    def paths(self) -> list[str]:
        return sorted(self.files)

    def read(self, path: str) -> str | None:
        return self.files.get(path)

    read_model_source = read

    def entries(self):
        import hashlib
        return {path: ("100644", hashlib.sha1(b"blob " + str(len(value.encode())).encode()
                     + b"\0" + value.encode()).hexdigest()) for path, value in self.files.items()}


def tracked_link_target(path, value, directories):
    """Resolve one relative Git link without following any filesystem entry."""
    if not value or value.startswith("/") or "\0" in value:
        return None
    target = posixpath.dirname(path)
    for component in value.split("/"):
        # Do not normalize through missing components, other links or gitlinks.
        if target not in directories:
            return None
        if component == "..":
            if not target:
                return None
            target = posixpath.dirname(target)
        elif component not in {"", "."}:
            target = posixpath.join(target, component)
    return target


def link_errors(tree, repository, baseline=BASELINE, source_roots=()):
    baseline = posixpath.normpath(baseline)
    shards = baseline_shard_dir(baseline) + "/"
    portable = architecture.project_portability
    owner, _, repo = repository.lower().partition("/")
    separate_entity = bool(repo and owner in ZK_OTHER_ENTITIES)

    def scope(path):
        return next((row["prefix"] for row in source_roots if path.startswith(row["prefix"] + "/")), "")

    def local_path(path, root):
        return path[len(root) + 1:] if root else path

    def ordinary_toml(path, root):
        local = local_path(path, root)
        return (path.endswith(".toml") and posixpath.basename(path) not in {"Cargo.toml", "sylphx.toml"}
                and ratchet_scope(path) and not (architecture.excluded(local) or portable.manifest(local)
                    or model_pins.excluded(path) or model_pins.exemption(repository, path)))

    def content_input(path, root):
        local = local_path(path, root)
        return (blob_candidate(path) or blob_candidate(local) or portable.supported(local))

    for path, target in tree.symlink_targets():
        root = scope(path)
        local = local_path(path, root)
        if target is None:
            reason = "must point directly to a tracked regular file inside the repository"
        elif (root != scope(target) or local == baseline or (local.startswith(shards) and local.endswith(".txt"))
              or migration_config(local) or zk_rules(path, separate_entity)):
            reason = "cannot substitute for a policy input or cross a checked source root"
        elif not (content_input(path, root) or content_input(target, root)):
            continue
        elif ordinary_toml(path, root) and ordinary_toml(target, root):
            continue  # The canonical regular file is the only content input.
        else:
            reason = "cannot alias a checked input under a different format or policy scope"
        yield f"tracked symlink {path!r} {reason}"


def git(repo: str, *args: str, no_lazy_fetch: bool = False) -> str:
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"} if no_lazy_fetch else None
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, env=env)
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed in {repo}: {r.stderr.decode(errors='replace').strip()}")
    # NUL-delimited tree and diff paths must preserve literal CR and LF bytes.
    return r.stdout.decode(errors="surrogateescape")


def skipped(path: str) -> bool:
    return any(part in SKIP_DIRS for part in path.split("/")[:-1])


def named(tree, name: str) -> list[str]:
    return [p for p in tree.paths() if posixpath.basename(p) == name and not skipped(p)]


def parse_toml(text: str) -> dict:
    if tomllib is not None:
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            pass
    return parse_toml_lines(text)


def parse_toml_lines(text: str) -> dict:
    """The facts we need, read line by line: the migration engine, every
    `dockerfile` value and a Cargo `[package]` name. Used when tomllib is missing or the file does not parse."""
    data: dict = {"_dockerfiles": []}
    section = ""
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        m = re.match(r"^\[\[?\s*([^\]]+?)\s*\]\]?$", line)
        if m:
            section = m.group(1)
            continue
        m = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"', line)
        if not m:
            continue
        key, value = m.groups()
        if section == "database.migrations" and key == "engine":
            data.setdefault("database", {}).setdefault("migrations", {})["engine"] = value
        if key == "dockerfile":
            data["_dockerfiles"].append(value)
        if section == "package" and key == "name":
            data["package"] = {"name": value}
    return data


def dockerfiles(data) -> list[str]:
    """Every `dockerfile = "..."` value anywhere in a parsed sylphx.toml."""
    found = list(data.get("_dockerfiles", [])) if isinstance(data, dict) else []
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "dockerfile" and isinstance(value, str):
                    found.append(value)
                else:
                    stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
    return sorted(set(found))


def package(tree, path: str) -> dict:
    text = tree.read(path)
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def deps(pkg: dict, *fields: str) -> set[str]:
    names: set[str] = set()
    for field in fields:
        value = pkg.get(field)
        if isinstance(value, dict):
            names.update(value)
    return names


def package_targets(pkg: dict, *fields: str) -> set[str]:
    """Include the actual package when a manifest uses an npm alias."""
    names = set()
    for field in fields:
        table = pkg.get(field)
        if isinstance(table, dict):
            for key, spec in table.items():
                names.add(key)
                if isinstance(spec, str) and spec.startswith("npm:"):
                    names.add(spec[4:].split("@", 1)[0])
    return names


def migration_config(path: str) -> str | None:
    name = posixpath.basename(path)
    if name == "atlas.hcl":
        return "atlas"
    if name.startswith("drizzle.config."):
        return "drizzle"
    return None


def cargo_runtime_tables(manifest: dict):
    yield manifest.get("dependencies", {})
    for target in manifest.get("target", {}).values():
        yield target.get("dependencies", {})


def cargo_workspace_deps(path: str, manifests: dict) -> dict:
    manifest = manifests[path]
    parent = posixpath.dirname(path)
    workspace = manifest.get("package", {}).get("workspace")
    if workspace is not None:
        root = posixpath.normpath(posixpath.join(parent, workspace, "Cargo.toml"))
        return manifests.get(root, {}).get("workspace", {}).get("dependencies", {})
    while True:
        candidate = manifests.get(posixpath.join(parent, "Cargo.toml"), {})
        if "workspace" in candidate:
            return candidate["workspace"].get("dependencies", {})
        if not parent:
            return {}
        parent = posixpath.dirname(parent)


def cargo_uses_sqlite(path: str, manifests: dict) -> bool:
    for table in cargo_runtime_tables(manifests[path]):
        for name, spec in table.items():
            if isinstance(spec, dict) and spec.get("workspace") is True:
                workspace = cargo_workspace_deps(path, manifests)
                if name not in workspace:
                    continue
                spec = workspace[name]
            if (spec.get("package", name) if isinstance(spec, dict) else name) == "rusqlite":
                return True
    return False


def final_stage(text: str) -> tuple[str | None, list[str]]:
    """The base image of the last stage (following `FROM <stage>` aliases) and
    the words of its command: ENTRYPOINT then CMD, exec or shell form."""
    stages: dict[str, str] = {}
    image = None
    entrypoint: list[str] = []
    cmd: list[str] = []
    for raw in text.splitlines():
        m = re.match(r"^\s*(FROM|CMD|ENTRYPOINT)\s+(.*)$", raw, re.IGNORECASE)
        if not m:
            continue
        op, rest = m.group(1).upper(), m.group(2).strip()
        if op == "FROM":
            words = [w for w in rest.split() if not w.startswith("--")]
            if not words:
                continue
            image = stages.get(words[0].lower(), words[0])
            if len(words) >= 3 and words[1].lower() == "as":
                stages[words[2].lower()] = image
            entrypoint, cmd = [], []
            continue
        try:
            words = json.loads(rest) if rest.startswith("[") else rest.split()
        except ValueError:
            words = rest.split()
        words = [w for w in words if isinstance(w, str)]
        if op == "ENTRYPOINT":
            entrypoint = words
        else:
            cmd = words
    return image, entrypoint + cmd


def image_name(image: str) -> str:
    image = image.split("@", 1)[0]
    name = image.rsplit("/", 1)[-1]
    return name.split(":", 1)[0].lower()


def nearest_package(paths: set[str], start: str, *, include_root: bool = True) -> str | None:
    d = start
    while d or include_root:
        candidate = posixpath.join(d, "package.json")
        if candidate in paths:
            return candidate
        if not d:
            break
        d = posixpath.dirname(d)
    return None


def service_packages(paths: set[str], dockerfile: str, command: list[str]) -> list[str]:
    """Find the Dockerfile package and the nearest package of each launch path.

    A launch path can include a container prefix and generated directories,
    as in /app/apps/web/.output/server/index.mjs. Try the longest path first
    and stop at the closest tracked manifest rather than inheriting its parent.
    """
    found = []
    nearest = nearest_package(paths, posixpath.dirname(dockerfile))
    if nearest:
        found.append(nearest)
    for word in command[1:]:
        parts = [p for p in word.strip("/").split("/") if p not in ("", ".")]
        for i in range(len(parts) - 1):
            d = "/".join(parts[i:-1])
            nearest = nearest_package(paths, d, include_root=False)
            if nearest:
                found.append(nearest)
                break
    return found


def benchmark_web_package(path: str) -> bool:
    # The first scope wins: a web comparison inside a harness is not a
    # product, but a product named "bench" under apps/ still ships.
    for directory in path.split("/")[:-1]:
        if directory in WEB_PRODUCT_DIRS:
            return False
        if directory in BENCHMARK_DIRS:
            return True
    return False


def departures(tree) -> list[str]:
    found: set[str] = set()
    all_paths = set(tree.paths())
    packages = {path: package(tree, path) for path in named(tree, "package.json")}
    web_runtime = {path: package_targets(pkg, "dependencies", "optionalDependencies")
                   & LEGACY_WEB_RUNTIME for path, pkg in packages.items()}
    web_apps = {path for path, pkg in packages.items()
                if web_runtime[path] or deps(pkg, "dependencies", "devDependencies") & WEB_FRAMEWORKS}
    deployed_packages: set[str] = set()
    for toml in named(tree, "sylphx.toml"):
        data = parse_toml(tree.read(toml) or "")
        database = data.get("database", {})
        engine = database.get("migrations", {}) if isinstance(database, dict) else {}
        engine = engine.get("engine") if isinstance(engine, dict) else None
        if isinstance(engine, str) and engine and engine.lower() not in {"sylphx", "data-migrate"}:
            found.add(f"migrations {toml} {engine}")
        base = posixpath.dirname(toml)
        manifest_package = posixpath.join(base, "package.json")
        if manifest_package in packages:
            deployed_packages.add(manifest_package)
        for ref in dockerfiles(data):
            path = posixpath.normpath(ref)
            if tree.read(path) is None and base:
                path = posixpath.normpath(posixpath.join(base, ref))
            text = tree.read(path)
            if text is None:
                continue
            image, command = final_stage(text)
            service = service_packages(all_paths, path, command)
            deployed_packages.update(service)
            if not image or not JS_RUNTIME_IMAGE.match(image_name(image)):
                continue
            if command and not command[0].endswith(".sh") and not any(
                    posixpath.basename(w) in JS_LAUNCHERS for w in command):
                continue  # e.g. an atlas migrator image built on a Bun base
            if web_apps.intersection(service):
                continue
            found.add(f"bun-node-service {path}")
    for path, pkg in packages.items():
        for name in deps(pkg, "dependencies") & SERVER_FRAMEWORKS:
            found.add(f"ts-server {path} {name}")
        if path in deployed_packages or not benchmark_web_package(path):
            for name in web_runtime[path]:
                found.add(f"web-runtime {path} {name}")
        for name in package_targets(pkg, "dependencies", "optionalDependencies", "devDependencies") & DRIZZLE_PACKAGES:
            found.add(f"migration-package {path} {name}")
    manifests = {path: parse_toml(tree.read(path) or "") for path in named(tree, "Cargo.toml")}
    for path, manifest in manifests.items():
        if "package" in manifest and cargo_uses_sqlite(path, manifests):
            found.add(f"sqlite-runtime {path} rusqlite")
    for path in all_paths:
        if not skipped(path) and (engine := migration_config(path)):
            found.add(f"migration-config {path} {engine}")
    for bs_path in named(tree, "build.settings"):
        parent = posixpath.dirname(bs_path)
        main_lua = posixpath.join(parent, "main.lua") if parent else "main.lua"
        if main_lua in all_paths and re.search(r"\bsettings\s*=\s*\{", tree.read(bs_path) or ""):
            found.add(f"solar2d {bs_path}")
    return sorted(found)


def dockerfile_path(path: str) -> bool:
    parts = posixpath.basename(path).lower().split(".")
    return parts[-1] != "dockerignore" and "dockerfile" in (parts[0], parts[-1])


def hosted_recipes(tree) -> set[tuple[str, str]]:
    # Count implicit inputs too. Never fetch recipe blobs just for this check.
    recipes = {("", path) for path in tree.entries() if dockerfile_path(path)}
    for path in named(tree, "sylphx.toml"):
        for ref in dockerfiles(parse_toml(tree.read(path) or "")):
            if ref and not dockerfile_path(ref):
                recipes.add((path, posixpath.normpath(ref)))
    return recipes


def check_hosted_recipes(head, base, repository, errors):
    repo = repository.lower()
    if repo.partition("/")[0] not in platform_ratchets.GROUP_ORGS:
        return []
    if not (platform_ratchets.product_repository(repo, architecture.CATALOG_DATA)
            or named(head, "sylphx.toml") or (base and named(base, "sylphx.toml"))):
        return []
    current = hosted_recipes(head)
    if base is not None:
        for manifest, path in sorted(current - hosted_recipes(base)):
            via = f" via {manifest!r}" if manifest else ""
            errors.append(f"new {HOSTED_RECIPE} {path!r}{via}. Use Zero-Config Hosting; "
                          "justify exceptional native images in shared policy before adoption.")
    return [{"manifest": manifest or None, "path": path} for manifest, path in sorted(current)]


def shadow_instruction_paths(tree) -> set[str]:
    return {
        path for path in tree.entries()
        for *dirs, name in [path.split("/")]
        if name.lower() in SHADOW_INSTRUCTION_NAMES and SHADOW_INSTRUCTION_FIXTURE_DIRS.isdisjoint(dirs)
        and not (not dirs and name == "AGENTS.md" and (c := tree.read(path)) is not None and len(c.splitlines()) <= MAX_ROOT_AGENTS_MD_LINES)
    }


def tree_ratchet_records(baseline) -> set[str]:
    return {entry for entry in baseline or () if entry.partition(" ")[0] in TREE_RATCHET_CATEGORIES}


def ratchet_scope(path, *, route_docs=False):
    *directories, name = path.split("/")
    if route_docs and "app" in directories:
        start = directories.index("app") + 1
        directories = directories[:start] + [part for part in directories[start:] if part.lower() != "docs"]
    return (RATCHET_FIXTURE_DIRS.isdisjoint(d.lower() for d in directories)
            and not name.lower().endswith(".md") and not TEST_FILENAME.search(name)
            and not path.startswith(".github/actions/stack-conformance/"))


def partner_routes(path, text):
    """Count explicit handler/mount registrations, not general references to the path."""
    suffix = pathlib.PurePosixPath(path).suffix
    found = Counter()
    if PARTNER_PATH not in text or suffix not in ROUTER_SOURCE:
        return found
    try:
        clean, code, _ = architecture.source_views(text, suffix)
    except ValueError:
        # The source checker owns syntax errors; do not infer routes from unparsed Python.
        return found
    for site in PARTNER_REGISTRATION.finditer(clean):
        literal = PARTNER_LITERAL.match(clean, site.end())
        if not literal or not code[site.start():site.end()].strip():
            continue
        tail = clean[literal.end():].lstrip()
        if not (tail.startswith(",") or site["decorator"]
                or (site["register"] in {"route", "Group"} and tail.startswith(")"))):
            continue  # e.g. a one-argument client request, not handler registration
        method = site["register"] or site["verb"]
        if literal["method"]:
            if method not in {"Handle", "HandleFunc"}:
                continue
            method += " " + literal["method"]
        found[method, literal["path"]] += 1
    return found


def rls_migration(path):
    return path.lower().endswith(".sql") and bool({"migrations", "drizzle", "sql"} & set(path.split("/")[:-1]))


def rls_actions(text, sql):
    enables, forces = Counter(), set()
    upper = text.upper()
    if "SECURITY" not in upper or "ALTER" not in upper:
        return enables, forces
    tokens, _ = sql.lex(text, "postgres")
    for statement in sql.sql_statements(tokens, "postgres"):
        if not sql.starts(statement, "ALTER", "TABLE"):
            continue
        at = 4 if sql.starts(statement[2:], "IF", "EXISTS") else 2
        if sql.starts(statement[at:], "ONLY"):
            at += 1
        table, end = sql.snapshot_name(statement, at, "postgres")
        if end < len(statement) and statement[end].kind == "symbol" and statement[end].value == "*":
            end += 1
        table = sql.relation_key(table, "postgres")
        for action in sql.split(statement[end:], ","):
            if len(action) != 4:
                continue
            if sql.starts(action, "ENABLE", "ROW", "LEVEL", "SECURITY"):
                enables[table] += 1
            elif sql.starts(action, "FORCE", "ROW", "LEVEL", "SECURITY"):
                forces.add(table)
    return enables, forces


def rls_findings(tree, cache, sql):
    paths = {path for path, (mode, _) in tree.entries().items()
             if mode in REGULAR_FILE_MODES and rls_migration(path) and ratchet_scope(path)}
    tree._prefetch(paths)
    enables, forces = {}, set()
    for path in sorted(paths):
        oid = tree.blob_oid(path)
        if oid not in cache:
            try:
                cache[oid] = rls_actions(tree.read_model_source(path) or "", sql)
            except sql.SqlError:
                # The migration guard owns SQL validity. A string we cannot
                # recognize is neither evidence of ENABLE nor of FORCE.
                cache[oid] = Counter(), set()
        file_enables, file_forces = cache[oid]
        if file_enables:
            enables[path] = file_enables
        forces.update(file_forces)
    return Counter({(path, table): count for path, file_enables in enables.items()
                    for table, count in file_enables.items() if table not in forces})


def retired_hosts(path, text):
    if (path == BASELINE or path.startswith("scripts/audit-legacy-api-hostnames")
            or rls_migration(path) or "sylphx." not in text.lower()):
        return Counter()
    # HQ #587 owns retired split API hosts in executable source. Preserve
    # the independent configuration guard and the rest of the retired list.
    hosts = (host.lower() for host in RETIRED_HOSTS.findall(text))
    covered_by_source_rule = platform_ratchets.source_path(path, architecture)
    return Counter(host for host in hosts if not (covered_by_source_rule and host in platform_ratchets.SPLIT_HOSTS))


def regular_paths(entries, paths):
    return {path for path in paths if path in entries and entries[path][0] in REGULAR_FILE_MODES}


def clean_cut_errors(head, base, repository, baseline=BASELINE):
    before, after = base.entries(), head.entries()
    delta = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    changed = {path for path in delta if ratchet_scope(path)}
    owner, _, repo = repository.lower().partition("/")
    separate_entity = bool(repo and owner in ZK_OTHER_ENTITIES)
    baseline = posixpath.normpath(baseline)
    shards = baseline_shard_dir(baseline) + "/"
    zk = {path: rules for path in delta & after.keys()
          if path != baseline and not path.startswith(shards) and after[path][0] in REGULAR_FILE_MODES
          and (rules := zk_rules(path, separate_entity))}
    current_files = regular_paths(after, changed) | zk.keys()
    # Batch reads for changed files that are outside the other rules' static
    # prefetch domains; don't fetch unchanged assets just to scan literals.
    head._prefetch(current_files)
    platform = repository.lower() == "sylphxai/sylphx"
    candidates = {}
    for path in sorted(current_files):
        current = head.read_model_source(path) or ""
        if "\0" in current:
            continue
        hosts = retired_hosts(path, current) if path in changed else Counter()
        routes = partner_routes(path, current) if path in changed and not platform else Counter()
        leaks = {rule: hits for rule in zk.get(path, ()) if (hits := zk_matches(rule, current))}
        if hosts or routes or leaks:
            candidates[path] = hosts, routes, leaks
    base_files = regular_paths(before, candidates)
    base._prefetch(base_files)
    errors = []
    for path, (hosts, routes, leaks) in candidates.items():
        previous = (base.read_model_source(path) or "") if path in base_files else ""
        if "\0" in previous:
            previous = ""
        for host, count in sorted((hosts - retired_hosts(path, previous)).items()):
            target = ("registry.sylphx.com" if host.startswith("registry") else
                      "sylphx.ai" if host.endswith(".sylphx.ai") else "api.sylphx.com")
            errors.append(f"new {RETIRED_HOST_CATEGORY} {path!r}: {host} (+{count}). Use {target} instead.")
        if routes:
            for (method, route), count in sorted((routes - partner_routes(path, previous)).items()):
                errors.append(f"new {WHOLESALE_CATEGORY} {path!r}: {method} {route!r} (+{count}). "
                              "Use native Sylphx Money Partner-Resold wholesale instead.")
        for rule, hits in leaks.items():
            for token, count in sorted((hits - zk_matches(rule, previous)).items()):
                errors.append(f"new {rule} {path!r}: {token!r} (+{count}). {ZK_REMEDIES[rule]}")
    if any(rls_migration(path) for path in changed):
        # Reuse the migration guard's PostgreSQL tokenizer so comments, dollar
        # strings and quoted identifiers have exactly the same SQL boundaries.
        sql_path = pathlib.Path(__file__).resolve().parents[1] / "migration-guard" / "migration_guard.py"
        spec = importlib.util.spec_from_file_location("stack_migration_guard", sql_path)
        sql = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sql)
        cache = {}
        prior_rls = rls_findings(base, cache, sql)
        current_rls = rls_findings(head, cache, sql)
        for (path, table), count in sorted((current_rls - prior_rls).items()):
            name = ".".join('"' + part.replace('"', '""') + '"' for part in table)
            errors.append(f"new {RLS_CATEGORY} {path!r}: {name} has ENABLE ROW LEVEL SECURITY "
                          f"without FORCE (+{count}). Add ALTER TABLE {name} FORCE ROW LEVEL SECURITY in a migration.")
    return errors


def keel_game(tree) -> bool:
    """Detect consumers from Cargo dependencies, including workspace/renamed/target deps.

    Engine workspaces own their primitives and commerce types; only consumers are checked.
    No repository-name allowlist or network metadata is needed.
    """
    uses_keel = False
    for manifest in named(tree, "Cargo.toml"):
        text = tree.read(manifest) or ""
        data = parse_toml(text)
        name = package_name((data.get("package") or {}).get("name", ""))
        if name in ("keel", "keel-commerce", "sylphx-keel-engine", "sylphx-keel-commerce", "cubeage-kit"):
            return False
        # Read dependency sections directly as well, for runners without tomllib.
        section = ""
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if line.startswith("["):
                section = line.strip("[] ")
            if "dependencies" not in section.split("."):
                continue
            if re.search(r'\b(?:(?:sylphx[-_])?keel(?:[-_]\w+)?|cubeage[-_]kit)\b\s*(?:=|[\]"\'])', line):
                uses_keel = True
    return uses_keel


def keel_findings(tree):
    """Keel boundaries keyed by stage and pack command, not line number."""
    if not keel_game(tree):
        return []
    found = []
    pack_path = pathlib.Path(__file__).parent.parent / "keel-repin" / "pack_source.py"
    pack_spec = importlib.util.spec_from_file_location("keel_pack_source", pack_path)
    pack_source = importlib.util.module_from_spec(pack_spec)
    pack_spec.loader.exec_module(pack_source)
    paths = set(tree.paths())
    for path in sorted(paths):
        if pack_source.dockerfile(path):
            text = tree.read(path) or ""
            missing = pack_source.missing_stages(text, path, paths, tree.read)
            if not missing:
                continue
            stages, runs, occurrences = {}, {}, {}
            for first, last, instruction, argument in pack_source.instructions(text):
                if instruction == "FROM":
                    occurrences[argument] = occurrences.get(argument, 0) + 1
                    stages[last] = (argument, occurrences[argument])
                elif instruction == "RUN":
                    runs[first] = argument
            for from_line, line, stage in missing:
                found.append(((path, stages[from_line], runs[line]), f"keel-pack-source {path}:{line} {stage}"))
    return found


def keel_departures(tree) -> list[str]:
    return sorted(label for _, label in keel_findings(tree))


def decide_keel(found: list[str]) -> list[str]:
    remedies = {
        "keel-pack-source": "add ARG SYLPHX_GIT_COMMIT_SHA after FROM in the stage running keel pack, before its packing RUN, so VERSION.json names the exact source commit",
    }
    return [f"Keel game boundary: '{line}'; {remedies[line.split()[0]]}. "
            "This rule cannot be waived in .github/stack-departures.txt."
            for line in found]


def package_name(norm: str) -> str:
    return norm.lower().replace("_", "-")


def parse_baseline(text: str | None) -> set[str] | None:
    if text is None:
        return None
    entries = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            entries.add(" ".join(line.split()))
    return entries


def stack_convergence_departure(line: str) -> bool:
    kind, _, detail = line.partition(" ")
    return (kind in CONVERGENCE_CATEGORIES
            or (kind == "migrations" and detail.lower().endswith(" atlas")))


# Reviewed 1-to-1 legacy departure relocations owned by the shared checker.
# A destination is accepted only when its exact source was present at base and
# deleted from head; duplicating the departure in both places still fails.
APPROVED_DEPARTURE_RELOCATIONS = {
    (
        "sylphxai/sylphx",
        "sqlite-runtime crates/spiron-cli/Cargo.toml rusqlite",
    ): "sqlite-runtime crates/sylphx-agent-kernel/Cargo.toml rusqlite",
}


def decide(found: list[str], head_baseline: set[str] | None,
           base_baseline: set[str] | None, *, previous=None, allow_convergence_seed=False,
           repository: str = "", notice=lambda _: None) -> list[str]:
    """Compare independently scanned findings; validate baseline growth separately.

    New records still require rule-scoped adoption (or initial seeding for
    older categories). Without a base, audit against the committed records.
    """
    head = head_baseline or set()
    base = base_baseline or set()
    present = set(found)
    repo_key = repository.lower()
    relocated = {}
    if previous is not None and repo_key:
        for dest in present:
            src = APPROVED_DEPARTURE_RELOCATIONS.get((repo_key, dest))
            if src is not None and src in previous and src not in present:
                relocated[dest] = src
    allowed = head & base
    if previous is not None:
        allowed &= previous
    errors = []
    for line in sorted(head - base):
        src = relocated.get(line)
        if src is not None and src in base and src not in head:
            allowed.add(line)
            continue
        inherited = previous is None or line in previous
        if stack_convergence_departure(line):
            can_seed = allow_convergence_seed and previous is not None and line in present
        else:
            can_seed = base_baseline is None
        if inherited and can_seed:
            allowed.add(line)
        else:
            errors.append(f"baseline grew: '{line}' is not in the base's baseline; a recorded "
                          "departure may only be removed, never added")
    for line in found:
        if line in allowed:
            continue
        if previous is not None and line in previous:
            notice(f"inherited departure from the default stack: '{line}' (already present at base)")
        elif line in relocated:
            notice(f"approved departure relocation: '{line}' (moved from removed base departure '{relocated[line]}')")
        else:
            errors.append(f"new departure from the default stack: '{line}' ({STACK_STANDARD}; {CLEAN_CUT})")
    for line in sorted(head - present):
        notice(f"stale baseline line: '{line}' is no longer found; consider removing it")
    for line in sorted(base - head - present):
        notice(f"baseline shrank: '{line}' is no longer found or recorded")
    return errors


def has_rev(repo: str, rev: str) -> bool:
    return subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{rev}^{{commit}}"],
                          capture_output=True, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"}).returncode == 0



def ssr_scope(path):
    p = pathlib.PurePosixPath(path)
    return (p.suffix in {".tsx", ".jsx"} and not re.search(r"[._-](?:story|stories)\.", p.name, re.I)
            and {"stories", "__stories__", ".storybook"}.isdisjoint(part.lower() for part in p.parts))


# A file can match multiple scopes. Text-only rules also see deletion-only
# changes; existing added-line rules keep their original trigger semantics.
def config_ratchet(scan):
    return lambda _path, text, old, lines: scan(text, old, lines)


RATCHETS = (
    (lambda path: posixpath.basename(path) == "sylphx.toml", True,
     config_ratchet(architecture.deployment_ratchets.service_findings)),
    (lambda path: posixpath.basename(path) in {"product-standard.toml", "game-standard.toml"}, False,
     config_ratchet(architecture.deployment_ratchets.product_standard_findings)),
    (lambda path: path.endswith((".yaml", ".yml")) and ".github" not in path.split("/"), True,
     config_ratchet(architecture.deployment_ratchets.kubernetes_findings)),
    (ssr_scope, True, lambda path, text, old, lines: ssr_flash.findings(
        text, old, pathlib.PurePosixPath(path).suffix, lines, architecture)),
    (lambda path: web_ratchets.route_scope(path) and ratchet_scope(path, route_docs=True), False, lambda path, text, old, lines: web_ratchets.static_cache(
        path, text, old, lines, architecture)),
    (lambda path: web_ratchets.browser_scope(path) and ratchet_scope(path) and not architecture.excluded(path), False, lambda path, text, old, lines: web_ratchets.client_postbacks(
        path, text, old, lines, architecture)),
)


def ratchets_for(repository):
    repository = repository.lower()
    owner, sep, name = repository.partition("/")
    if sep and name and owner in platform_ratchets.GROUP_ORGS:
        base = (
            *RATCHETS,
            (platform_ratchets.contamination_path, "own",
             lambda path, text, _old, lines: platform_ratchets.contamination_findings(
                 path, text, lines, architecture, repository=repository)),
            (platform_ratchets.silent_swallow_path, True,
             lambda path, text, _old, lines: platform_ratchets.silent_swallow_findings(
                 path, text, lines, architecture)),
            (platform_ratchets.conflict_swallow_path, True,
             lambda path, text, _old, lines: platform_ratchets.conflict_swallow_findings(
                 path, text, lines, architecture)),
            (platform_ratchets.migration_state_path, "own",
             lambda path, text, _old, lines: platform_ratchets.migration_state_findings(
                 path, text, lines, architecture)),
            (platform_ratchets.unsafe_browser_flags_path, "own",
             lambda path, text, _old, lines: platform_ratchets.unsafe_browser_flags_findings(
                 path, text, lines, architecture)),
            (platform_ratchets.no_new_rsa_path, False,
             lambda path, text, old, lines: platform_ratchets.no_new_rsa_findings(
                 path, text, old, lines, architecture)),
            (lambda path: platform_ratchets.legacy_ai_completions_path(path, repository=repository), "own",
             lambda path, text, _old, lines: platform_ratchets.legacy_ai_completions_findings(
                 path, text, lines, architecture, repository=repository)),
            (lambda path: platform_ratchets.retry_string_whitelist_path(path, repository=repository), "own",
             lambda path, text, _old, lines: platform_ratchets.retry_string_whitelist_findings(
                 path, text, lines, architecture, repository=repository)),
            (lambda path: platform_ratchets.public_saas_plumbing_path(path, repository=repository), "own",
             lambda path, text, _old, lines: platform_ratchets.public_saas_plumbing_findings(
                 path, text, lines, architecture, repository=repository)),
            (lambda path: platform_ratchets.legacy_migration_runner_path(path, repository=repository), "own",
             lambda path, text, _old, lines: platform_ratchets.legacy_migration_runner_findings(
                 path, text, lines, architecture, repository=repository)),
        )
        if platform_ratchets.observability_app_repository(repository):
            base = (
                *base,
                (platform_ratchets.observability_manifest_path, True,
                 lambda path, text, old, lines: platform_ratchets.observability_sdk_findings(
                     path, text, old, lines)),
            )
    else:
        base = RATCHETS
    if repository == platform_ratchets.CRATON:
        return (*base, (platform_ratchets.craton_path, False,
                        lambda path, text, _old, lines, root_toml=None: platform_ratchets.craton_findings(
                            path, text, lines, architecture, root_toml_text=root_toml)))
    if repository == platform_ratchets.INFRA_REPO:
        return (
            *base,
            (platform_ratchets.infra_workload_path, "own",
             lambda path, text, old, lines: platform_ratchets.infra_workload_findings(
                 path, text, old, lines, architecture)),
            (lambda path: platform_ratchets.cell_symmetry_path(path, repository=repository), False,
             lambda path, text, old, lines: platform_ratchets.cell_symmetry_findings(
                 path, text, old, lines, architecture, repository=repository)),
        )
    if repository == platform_ratchets.SYLPHX_REPO:
        base = (
            *base,
            (lambda path: platform_ratchets.cell_symmetry_path(path, repository=repository), False,
             lambda path, text, old, lines: platform_ratchets.cell_symmetry_findings(
                 path, text, old, lines, architecture, repository=repository)),
        )
    if repository == platform_ratchets.KEEL_REPO:
        keel_check = lambda path, text, old, lines, root_toml=None, old_root_toml=None: platform_ratchets.keel_proprietary_findings(
            path, text, old, lines, architecture, root_toml_text=root_toml, old_root_toml_text=old_root_toml)
        keel_check._needs_keel_root_toml = True
        base = (*base, (platform_ratchets.keel_proprietary_path, False, keel_check))
    if repository in platform_ratchets.ENGINES:
        scope, engine = platform_ratchets.engine_path, True
    elif platform_ratchets.product_repository(repository, architecture.CATALOG_DATA):
        scope, engine = platform_ratchets.production_path, False
    else:
        return base
    return (*base, (lambda path: scope(path, architecture), True,
                    lambda path, text, _old, lines: platform_ratchets.findings(
                        path, text, lines, architecture, engine=engine)))


def new_line_findings(head, base, changed, repository=""):
    """Read changed regular blobs once and dispatch every applicable rule."""
    before, after = base.entries(), head.entries()
    candidates = {}
    ratchets = ratchets_for(repository)
    for path in sorted(regular_paths(after, changed)):
        if before.get(path) == after[path]:
            continue
        lines = changed[path]
        line_scope = lines and ratchet_scope(path) and not architecture.excluded(path)
        checks = [
            check for scope, needs_lines, check in ratchets
            if ((needs_lines is True and line_scope) or (needs_lines == "own" and lines) or not needs_lines)
            and scope(path)
        ]
        if checks:
            candidates[path] = lines, checks
    head._prefetch(candidates)
    old_paths = regular_paths(before, candidates)
    base._prefetch(old_paths)
    repo_low = repository.lower()
    craton_root_toml = head.read_model_source("Cargo.toml") if repo_low == platform_ratchets.CRATON else None
    keel_root_toml = head.read_model_source("Cargo.toml") if repo_low == platform_ratchets.KEEL_REPO else None
    keel_old_root_toml = (
        base.read_model_source("Cargo.toml")
        if repo_low == platform_ratchets.KEEL_REPO and "Cargo.toml" in before
        else None
    )
    for path, (lines, checks) in candidates.items():
        text = head.read_model_source(path) or ""
        old = (base.read_model_source(path) or "") if path in old_paths else ""
        if "\0" not in text:
            for check in checks:
                if repo_low == platform_ratchets.CRATON and check is ratchets[-1][2]:
                    found = check(path, text, old, lines, root_toml=craton_root_toml)
                elif getattr(check, "_needs_keel_root_toml", False):
                    found = check(path, text, old, lines, root_toml=keel_root_toml, old_root_toml=keel_old_root_toml)
                else:
                    found = check(path, text, old, lines)
                for line, rule, reason in found:
                    yield {"path": path, "line": line, "rule": rule, "reason": reason}


def changed_diff_paths(repo, base, head, repository=""):
    """Classify changed paths via blob-free tree diff into (all_paths, diff_paths)."""
    paths = [p for p in git(repo, "diff", "--name-only", "--no-renames", "-z", base, head, "--").split("\0") if p]
    ratchets = ratchets_for(repository)
    diff_paths = set()
    for path in paths:
        # Only structural source/configuration consumes line hunks. Retain
        # other changed names for contract/schema rescan triggers, but never
        # materialize an unrelated binary asset just to calculate its diff.
        line_scope = ratchet_scope(path) and not architecture.excluded(path)
        needs_diff = (
            (line_scope and any(needs_lines is True and scope(path) for scope, needs_lines, _ in ratchets))
            or any(needs_lines == "own" and scope(path) for scope, needs_lines, _ in ratchets)
        )
        if (needs_diff
                or (not architecture.excluded(path)
                    and pathlib.PurePosixPath(path).suffix in architecture.SOURCE | architecture.CONFIG)):
            diff_paths.add(path)
    return paths, diff_paths


def added_lines(repo, base, head, repository="", *, head_tree=None, base_tree=None):
    """NUL-delimited names and hunk line numbers; source text is never logged."""
    if not base:
        return None
    paths, diff_paths = changed_diff_paths(repo, base, head, repository)
    if diff_paths:
        if base_tree is not None:
            base_tree._prefetch(diff_paths, link_oids=base_tree._link_oids(diff_paths))
        if head_tree is not None:
            head_tree._prefetch(diff_paths, link_oids=head_tree._link_oids(diff_paths))
    no_lazy_fetch = base_tree is not None or head_tree is not None
    changed = {}
    for path in paths:
        if path not in diff_paths:
            changed[path] = set()
            continue
        diff = git(repo, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                   "--unified=0", base, head, "--", path, no_lazy_fetch=no_lazy_fetch)
        lines = set()
        for match in re.finditer(r"(?m)^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff):
            start, count = int(match[1]), int(match[2] if match[2] is not None else 1)
            lines.update(range(start, start + count))
        changed[path] = lines
    return changed


def workflow_escape(value, property=False):
    value = str(value).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if property else value


def checker_revision():
    supplied = os.environ.get("STACK_CONFORMANCE_CHECKER_COMMIT", "")
    if re.fullmatch(r"[0-9a-f]{40}", supplied):
        return supplied
    if supplied == "main":
        # A downloaded composite exposes its ref, not the resolved commit.
        # Do not substitute a later main lookup or the caller commit.
        return None
    local = subprocess.run(["git", "-C", str(pathlib.Path(__file__).parent), "rev-parse", "HEAD"],
                           text=True, capture_output=True)
    if local.returncode == 0:
        return local.stdout.strip()
    raise ValueError("checker revision is not immutable; pin the shared action by commit")


def cmd_check(args) -> int:
    started = time.monotonic()
    def progress(message):
        print("stack conformance: " + message, file=sys.stderr, flush=True)
    def reads(count):
        progress(f"read {count} Git blobs ({time.monotonic() - started:.1f}s elapsed)")
    progress("reading the head Git tree")
    blob_cache = {}
    head = Tree(args.repo, args.head, progress=reads, blob_cache=blob_cache)
    base_tree = None
    try:
        found = departures(head)
        head_text = read_baseline(head, args.baseline)
        head_lines = (head_text or "").splitlines()
        head_baseline = parse_baseline(head_text)
        head_architecture_adopted = architecture.BASELINE_MARKER in head_lines
        head_architecture_baseline = {line for line in head_baseline or () if line.startswith("architecture ")}
        head_model_adopted = model_pins.BASELINE_MARKER in head_lines
        head_model_baseline = {line for line in head_baseline or () if line.startswith("model-pin ")}
        head_force_adopted = no_force_push.BASELINE_MARKER in head_lines
        head_force_baseline = {line for line in head_baseline or () if line.startswith("force-push ")}
        head_baseline = None if head_baseline is None else head_baseline - head_architecture_baseline - head_model_baseline - head_force_baseline
        errors, notices = [], []
        errors.extend(pin_errors := adoption.sha_pin_errors(head, args.repository))

        def legacy_decide(found, current, old, *, previous=None):
            return decide(found, current, old, previous=previous, notice=notices.append,
                          allow_convergence_seed=adoption.STACK_CONVERGENCE_RULE in introduced,
                          repository=args.repository)

        base_baseline = base_text = None
        base_architecture_baseline = set()
        base_architecture_adopted = base_model_adopted = False
        base_model_baseline = set()
        base_force_baseline = set()
        base_force_adopted = False
        if args.base:
            progress("reading the base Git tree")
            if not has_rev(args.repo, args.base):
                fetch_objects(args.repo, "origin", "--quiet", "--depth=1", "--filter=blob:none",
                              refs=(args.base,), failure="base commit is unavailable: fetch failed for " + args.base)
            if not has_rev(args.repo, args.base):
                raise SystemExit("base commit is unavailable; check did not review the change")
            paths, diff_paths = changed_diff_paths(args.repo, args.base, args.head, args.repository)
            if args.repository.lower() in storage_keys.STORAGE_REPOS:
                diff_paths.update(paths)
            if diff_paths:
                head._prefetch(diff_paths, link_oids=head._link_oids(diff_paths))
            base_tree = Tree(args.repo, args.base, progress=reads, blob_cache=blob_cache, extra_paths=diff_paths)
            errors.extend(storage_keys.storage_errors(base_tree, head, args.repository))
            base_text = read_baseline(base_tree, args.baseline)
            base_lines = (base_text or "").splitlines()
            base_baseline = parse_baseline(base_text)
            base_architecture_adopted = architecture.BASELINE_MARKER in base_lines
            if base_baseline is not None:
                base_architecture_baseline = {line for line in base_baseline if line.startswith("architecture ")}
                base_baseline -= base_architecture_baseline
                base_model_baseline = {line for line in base_baseline if line.startswith("model-pin ")}
                base_model_adopted = model_pins.BASELINE_MARKER in base_lines
                base_baseline -= base_model_baseline
                base_force_baseline = {line for line in base_baseline if line.startswith("force-push ")}
                base_force_adopted = no_force_push.BASELINE_MARKER in base_lines
                base_baseline -= base_force_baseline
        errors += adoption.baseline_validation(head_text, base_text if args.base else head_text, architecture)
        # Compare absolute Git paths before source relocation or baseline rules
        # can reclassify them. A rename to a path absent at base is new debt.
        recipes = check_hosted_recipes(head, base_tree, args.repository, errors)
        shadow_paths = shadow_instruction_paths(head)
        base_shadow_paths = shadow_instruction_paths(base_tree) if base_tree is not None else shadow_paths
        remedy = "Put durable instructions in Workspace instructions and Org/Domain knowledge, not in repository files."
        for path in sorted(shadow_paths - base_shadow_paths):
            errors.append(f"new {SHADOW_INSTRUCTION_CATEGORY} {path!r}. {remedy}")
        for path in sorted(shadow_paths & base_shadow_paths):
            notices.append(f"{SHADOW_INSTRUCTION_CATEGORY} {path!r}: {remedy}")
        current_records = tree_ratchet_records(head_baseline)
        old_records = tree_ratchet_records(base_baseline) if base_tree is not None else current_records
        for record in sorted(current_records - old_records):
            errors.append(f"{record.partition(' ')[0]} baseline record cannot be added: {record!r}")
        if head_baseline is not None:
            head_baseline -= current_records
        if base_baseline is not None:
            base_baseline -= old_records
        if base_tree is not None:
            errors += clean_cut_errors(head, base_tree, args.repository, args.baseline)
        introduced = set()
        if not args.base:
            # A base-less trunk run validates the committed ratchet against itself.
            base_baseline = head_baseline
            base_architecture_baseline = head_architecture_baseline
            base_model_baseline = head_model_baseline
            base_model_adopted = head_model_adopted
            base_force_baseline = head_force_baseline
            base_force_adopted = head_force_adopted
        shared_views = {}
        model_cache = {}
        force_cache = {}
        arch_cache = {}
        relocated = set()
        base_models = None
        try:
            aliases = model_pins.load_aliases(getattr(args, "model_aliases", None))
            progress("scanning head vendor model references")
            models = model_pins.scan(head, args.repository, aliases, architecture.source_views,
                                     cache=model_cache, shared_views=shared_views)
            progress("scanning base vendor model references")
            base_models = model_pins.scan(base_tree, args.repository, aliases, architecture.source_views,
                                          cache=model_cache, shared_views=shared_views) if args.base else models
            if base_tree is not None:
                relocated = model_pins.relocated_records(base_tree, head, base_models["findings"],
                    models["findings"], base_model_baseline, head_model_baseline)
            for row in models["unreadable"] + base_models["unreadable"]:
                errors.append("model policy input not reviewed: " + row["path"] + ": " + row["reason"])
        except (OSError, ValueError, TypeError) as error:
            models = {"findings": [], "unreadable": [{"path": str(model_pins.POLICY), "reason": str(error)}]}
            base_models = None
            errors.append("model-alias policy unavailable: " + str(error))
        if args.base:
            try:
                introduced = adoption.seed_permissions(base_tree, head_text, base_text,
                    (head_architecture_baseline | head_model_baseline | head_force_baseline)
                    - (base_architecture_baseline | base_model_baseline | base_force_baseline | relocated),
                    shared_repo=getattr(args, "shared_source", None), source_tree=adoption.PublishedCheckerTree,
                    head_tree=head)
            except (OSError, ValueError, TypeError, KeyError) as error:
                errors.append("rule adoption refused: " + str(error))
        if base_models is not None:
            errors += model_pins.decide(models["findings"], head_model_baseline, base_model_baseline,
                                       base_models["findings"], head_model_adopted, base_model_adopted,
                                       allow_seed="model-pin" in introduced, seed_rules=introduced, relocated=relocated,
                                       has_base=base_tree is not None, notice=notices.append)
        source_base = base_tree
        source_roots = source_provenance.roots(args.repo, args.base, args.head, args.repository,
            getattr(args, "source_provenance_policy", source_provenance.POLICY))
        errors.extend(link_errors(head, args.repository, args.baseline, source_roots))
        outer_head = source_provenance.outer(head, source_roots)
        outer_base = source_provenance.outer(source_base, source_roots) if source_base else None
        errors += staged_retirement.check(outer_head, outer_base, head_baseline, base_baseline,
            departures, legacy_decide, baseline=args.baseline, allow_seed=staged_retirement.RULE in introduced,
            notice=notices.append)
        try:
            found = staged_retirement.findings(head, head_baseline, departures, args.baseline,
                                               previous_lines=base_baseline)
        except ValueError:
            pass  # Invalid records are already refused by the retirement check.
        errors += source_provenance.legacy_errors(head, source_base, source_roots, args.baseline,
                                                 departures, parse_baseline, decide, staged_retirement, notice=notices.append)
        progress("scanning head branch-update commands")
        force_pushes = no_force_push.scan(head, cache=force_cache)
        progress("scanning base branch-update commands")
        base_force_pushes = no_force_push.scan(base_tree, cache=force_cache) if args.base else force_pushes
        errors += no_force_push.decide(force_pushes["findings"], head_force_baseline, base_force_baseline,
                                      base_force_pushes["findings"], head_force_adopted, base_force_adopted,
                                      allow_seed="force-push" in introduced, has_base=base_tree is not None,
                                      notice=notices.append)
        for row in force_pushes["unreadable"] + base_force_pushes["unreadable"]:
            errors.append("branch-update input not reviewed: " + row["path"] + ": " + row["reason"])
        keel = keel_findings(head)
        base_keel = {key for key, _ in keel_findings(base_tree)} if base_tree is not None else set()
        errors += decide_keel([label for key, label in keel if key not in base_keel])
        notices.extend(f"inherited Keel game boundary: '{label}' (already present at base)"
                       for key, label in keel if key in base_keel)
        today = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(
            datetime.timezone.utc).date()
        checker_commit = None
        changed = added_lines(args.repo, args.base, args.head, args.repository, head_tree=head, base_tree=base_tree)
        try:
            checker_commit = checker_revision()
            progress("scanning head architecture rules")
            report = architecture.evaluate(outer_head, args.repository, changed, today,
                                           file_cache=arch_cache, shared_views=shared_views)
        except (ValueError, TypeError, AttributeError) as error:
            report = {"findings": [], "unreadable": [{"path": "architecture configuration", "reason": str(error)}],
                      "semantic_census_complete": False, "limits": architecture.LIMITS}
        try:
            progress("scanning base architecture rules")
            base_report = architecture.evaluate(outer_base, args.repository, None, today, ignore_expired=True,
                                                file_cache=arch_cache, shared_views=shared_views) if args.base else {"findings": [], "unreadable": []}
            base_findings = base_report["findings"]
            if introduced:
                report["unreadable"] += base_report["unreadable"]
        except (ValueError, TypeError, AttributeError) as error:
            base_findings = []
            if introduced:
                report["unreadable"].append({"path": "base architecture configuration", "reason": str(error)})
        if args.base and any(row["rule"] == "cache-economy" for row in report["findings"]):
            try:
                if adoption.cache_adoption_requested(base_tree, head, base_text, head_text):
                    errors += adoption.cache_approval_errors(report["findings"], args.repository)
            except (OSError, ValueError, TypeError, KeyError) as error:
                errors.append("cache rule adoption refused: " + str(error))
        if base_tree is not None:
            architecture.compare_base(report["findings"], base_findings)
        if base_architecture_adopted and not head_architecture_adopted:
            errors.append("architecture ratchet marker cannot be removed")
        if head_architecture_baseline and not head_architecture_adopted:
            errors.append("architecture baseline records require " + architecture.BASELINE_MARKER)
        if head_architecture_baseline or base_architecture_baseline:
            try:
                errors += architecture.baseline_errors(report["findings"], head_architecture_baseline,
                                                        base_architecture_baseline, base_findings, introduced,
                                                        notice=notices.append, has_base=bool(args.base))
                for row in report["findings"]:
                    if row["baseline_recorded"] and not args.base:
                        row["changed"] = False
            except (ValueError, TypeError, AttributeError) as error:
                report["unreadable"].append({"path": args.baseline, "reason": str(error)})
        imported, imported_errors = source_provenance.architecture_report(
            head, source_base, source_roots, args.baseline, changed, today, architecture, parse_baseline,
            shared_views=shared_views, notice=notices.append)
        errors += imported_errors
        for key in ("findings", "unreadable", "reviewed_paths", "excluded_paths", "decision_errors"):
            report.setdefault(key, []).extend(imported[key])
        report["source_relocations"] = source_roots
        report.update({"repository": args.repository, "commit": git(args.repo, "rev-parse", f"{args.head}^{{commit}}").strip(),
                       "base_commit": git(args.repo, "rev-parse", f"{args.base}^{{commit}}").strip() if args.base else None,
                       "checker_commit": checker_commit,
                       "model_pins": models,
                       "force_pushes": force_pushes,
                       "legacy_departures": found, "legacy_errors": errors.copy(),
                       "keel_departures": sorted(label for _, label in keel),
                       "hosted_dockerfiles": recipes,
                       "shadow_instruction_files": sorted(shadow_paths),
                       "notices": notices, "shared_pin_errors": pin_errors})
        for row in report["findings"]:
            row.update({"repository": report["repository"], "commit": report["commit"]})
            if row.get("scope_warning"):
                row["changed"] = False
                row["disposition"] = "warning"
                continue
            row["disposition"] = "justified-exception" if row["decision"] else "regression" if row["changed"] else "inherited"
            if (not row["changed"] and not row["decision"] and base_tree is not None
                    and not row.get("baseline_recorded")):
                notices.append(f"inherited architecture finding: {row['path']}:{row['line']}: "
                               f"{row['class']} {row['rule']} (already present at base)")
            if row["changed"] and not row["decision"]:
                message = f"{row['class']} {row['rule']}: {row['reason']} ({row['contract']})"
                print(f"::error file={workflow_escape(row['path'], True)},line={row['line']}::{workflow_escape(message)}")
                errors.append(message)
        errors.extend(row["reason"] for row in report.get("decision_errors", []))
        for row in report["unreadable"]:
            errors.append("input not reviewed: " + row["path"] + ": " + row["reason"])
        deal_rows = [row for row in report["findings"] if row["rule"] == "deal-randomness"]
        report["deal_randomness"] = {"raw_emissions": len(deal_rows), "warnings": sum(row["disposition"] == "warning" for row in deal_rows), "refusals": sum(row["disposition"] == "regression" for row in deal_rows)}
        report["new_line_ratchets"] = list(new_line_findings(head, base_tree, changed, args.repository)) if base_tree is not None else []
        if args.repository.lower().partition("/")[0] in platform_ratchets.GROUP_ORGS:
            if base_tree is not None:
                report["new_line_ratchets"].extend(delivery_ratchets.findings(
                    head, base_tree, changed, regular_paths, skipped,
                    repository=args.repository,
                    visibility=getattr(args, "visibility", ""),
                ))
            else:
                report["new_line_ratchets"].extend(delivery_ratchets.full_tree_findings(
                    head, regular_paths,
                    repository=args.repository,
                    visibility=getattr(args, "visibility", ""),
                ))
        for row in report["new_line_ratchets"]:
            message = f"{row['rule']}: {row['reason']}"
            print(f"::error file={workflow_escape(row['path'], True)},line={row['line']}::{workflow_escape(message)}")
            errors.append(f"new {row['rule']} {row['path']!r}:{row['line']}: {row['reason']}")
        report["passed"] = not errors
        destination = pathlib.Path(getattr(args, "report", "stack-conformance-report.json"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        for n in notices:
            print(f"::notice::{workflow_escape(n)}")
        for e in errors:
            print(f"::error::{workflow_escape(e)}")
        print(f"{len(found)} departure(s) found, {len(head_baseline or ())} recorded in {args.baseline}; "
              f"{len(keel)} Keel game boundary violation(s)")
        print(f"{len(models['findings'])} vendor model pin(s), {len(head_model_baseline)} recorded in {args.baseline}")
        print(f"{len(force_pushes['findings'])} forced branch update(s), {len(head_force_baseline)} recorded in {args.baseline}")
        if errors:
            print(f"Move the change onto the default stack. A departure is recorded only through a "
                  f"company decision, by the owner of {args.baseline}.")
            return 1
        return 0
    finally:
        head.close()
        if base_tree is not None:
            base_tree.close()


def cmd_scan(args) -> int:
    print(f"# Recorded departures from the default stack ({STACK_STANDARD}; {CLEAN_CUT}).")
    print("# This list may only shrink; the stack-conformance check enforces it.")
    tree = Tree(args.repo, args.rev)
    roots = source_provenance.roots(args.repo, None, args.rev, args.repository)
    if errors := list(link_errors(tree, args.repository, source_roots=roots)):
        raise ValueError("; ".join(errors))
    for line in departures(tree):
        print(line)
    models = model_pins.scan(tree, getattr(args, "repository", ""), model_pins.load_aliases(getattr(args, "model_aliases", None)), architecture.source_views)
    print(model_pins.BASELINE_MARKER)
    for row in models["findings"]:
        print(model_pins.baseline_key(row))
    if models["unreadable"]:
        raise SystemExit("source unreadable; model baseline scan incomplete")
    force_pushes = no_force_push.scan(tree)
    print(no_force_push.BASELINE_MARKER)
    for row in force_pushes["findings"]:
        print(no_force_push.baseline_key(row))
    if force_pushes["unreadable"]:
        raise SystemExit("source unreadable; branch-update baseline scan incomplete")
    today = datetime.datetime.now(datetime.timezone.utc).date()
    report = architecture.evaluate(tree, getattr(args, "repository", ""), None, today)
    print(architecture.BASELINE_MARKER)
    for row in report["findings"]:
        print(architecture.baseline_key(row))
    if report["decision_errors"]:
        raise SystemExit("; ".join(row["reason"] for row in report["decision_errors"]))
    if report["unreadable"]:
        raise SystemExit("source unreadable; baseline scan incomplete")
    for line in keel_departures(tree):
        print(f"# not recordable in a local baseline: {line}")
    for path in sorted(shadow_instruction_paths(tree)):
        print(f"# not recordable in a local baseline: {SHADOW_INSTRUCTION_CATEGORY} {path!r}")
    return 0


def cmd_all(args) -> int:
    clean = 0
    for repo in args.dirs:
        tree = Tree(repo, args.rev)
        found = departures(tree) + keel_departures(tree)
        found += [f"{SHADOW_INSTRUCTION_CATEGORY} {path!r}" for path in sorted(shadow_instruction_paths(tree))]
        if not found:
            clean += 1
        print(f"{repo}\t{len(found)}\t{'; '.join(found)}")
    total = len(args.dirs)
    pct = f" ({100 * clean / total:.0f}%)" if total else ""
    print(f"Products fully on our own stack (stack conformance): {clean} of {total}{pct}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--repo", default=".")
    c.add_argument("--base", default="")
    c.add_argument("--head", default="HEAD")
    c.add_argument("--baseline", default=BASELINE)
    c.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""),
                   help="owner/name of the checked repository (default $GITHUB_REPOSITORY)")
    c.add_argument("--visibility", default=os.environ.get("GITHUB_REPOSITORY_VISIBILITY", ""),
                   help="Visibility of the checked repository (private/public; default $GITHUB_REPOSITORY_VISIBILITY)")
    c.add_argument("--source-provenance-policy", default=str(source_provenance.POLICY), help="Shared-checker-owned source provenance registry; not an action input")
    c.add_argument("--shared-source", help="Optional offline shared checkout for rule adoption evidence")
    c.add_argument("--model-aliases", help="Optional pinned catalog alias declaration; default permits the <provider>/<line>-latest contract")
    c.add_argument("--today", default="", help="YYYY-MM-DD; default today in UTC (tests)")
    c.add_argument("--report", default="stack-conformance-report.json", help="Structured C1–C7 findings, coverage and limits")
    s = sub.add_parser("scan")
    s.add_argument("--repo", default=".")
    s.add_argument("--rev", default="HEAD")
    s.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    s.add_argument("--model-aliases", help="Optional pinned catalog alias declaration")
    a = sub.add_parser("all")
    a.add_argument("--rev", default="HEAD")
    a.add_argument("dirs", nargs="+")
    args = p.parse_args(argv)
    try:
        return {"check": cmd_check, "scan": cmd_scan, "all": cmd_all}[args.cmd](args)
    except (ValueError, GitObjectFetchError) as error:
        print("::error::" + str(error), file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())
