"""Forward-only CI, Cargo package size, and SQL migration identity checks."""
from collections import Counter, defaultdict
from datetime import date, datetime
import fnmatch
import importlib.util
from pathlib import Path, PurePosixPath
import re
import tomllib

PR_RUNNER = "no-pr-xlarge-gate"
TRUNK_CANCEL = "no-cancel-in-progress-trunk-verify"
TEST_BINARY_BLOAT = "no-integration-test-binary-bloat"
ORPHAN_WORKSPACE = "no-orphan-cargo-workspace"
MIGRATION_NAME = "no-sequential-sql-migrations"
HARDCODED_MERGE_RUNNER = "no-hardcoded-merge-runner"
PR_LABEL_RUNNER_ROUTING = "no-pr-label-runner-routing"
PUBLIC_ONLY_JOB_GATE = "no-public-only-job-gate-in-private-repo"
SYLPHX_MIGRATE_LINT_PARITY = "sylphx-migrate-lint-ci-parity"
DUAL_MIGRATION_DIRS = "no-dual-migration-dirs"
UNBOUNDED_DUAL_TRACK = "no-unbounded-dual-track"
DUAL_TRACK_MAX_DAYS = 14
DUAL_TRACK_EXTS = frozenset({".rs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py", ".go"})
DUAL_TRACK_SKIP_PARTS = frozenset({
    "test", "tests", "__tests__", "spec", "specs", "fixture", "fixtures",
    "example", "examples", "bench", "benches", "vendor", "third_party",
    "docs", "migrations", "migrations_pg", "drizzle", ".github",
})
DUAL_TRACK_STEM = re.compile(
    r"(?:^|[_-])(?:compat[_-]?shim|dual[_-]?track|dual[_-]?write"
    r"|legacy[_-]?(?:adapter|bridge|compat|fallback|handler|http|kata|proxy|route|router|runtime|server|client|shim|store|v1)"
    r")(?=$|[_-])|^legacy$|[_-]legacy$",
    re.I | re.ASCII,
)
DUAL_TRACK_BRIDGE_RE = re.compile(
    r"\bdual-track-bridge:\s*(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})\b",
)
SYLPHX_MIGRATE_LINT_ACTION_RE = re.compile(
    r"^(?:sylphxai/\.github/|\./)\.github/actions/sylphx-migrate-lint(?:@|$)",
    re.I,
)
SYLPHX_MIGRATE_LINT_CMD_RE = re.compile(r"\bsylphx\s+migrate\s+lint\b")
HARDCODED_MERGE_LABEL = re.compile(r"\bsylphx-linux-(?:small|standard|large|xlarge|2xlarge|review|poller)-merge\b")
PR_LABEL_RUNNER_EXPR = re.compile(
    r"\bgithub\.event\.pull_request\.labels\b|['\"](?:ci:priority|priority:p0|priority:revenue|sev0|sev-0)['\"]",
    re.I,
)
PRIORITY_LABEL_LITERAL = re.compile(
    r"['\"](?:ci:priority|priority:p0|priority:revenue|sev0|sev-0)['\"]",
    re.I,
)
RUNNER_LABEL_TOKEN = re.compile(
    r"\bsylphx-linux-(?:small|standard|large|xlarge|2xlarge|control|review|poller|io)(?:-merge)?\b|runner-select",
    re.I,
)
HARD_FAIL_WORKFLOW_RULES = frozenset({PR_LABEL_RUNNER_ROUTING})
MAX_INTEGRATION_TEST_BINARIES = 10
WORKFLOW_PATH = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
SPEND_PATH = re.compile(r"^\.github/workflows/[^/]+\.(?i:ya?ml)$")
BIG_RUNNERS = frozenset(f"sylphx-linux-{size}{suffix}" for size in ("xlarge", "2xlarge") for suffix in ("", "-merge"))
PRE_MERGE = {"pull_request", "pull_request_target", "merge_group"}
# Release/deploy/publish never inherit the cumulative Verify exception.
TRUNK_LANE = re.compile(r"(?<![a-z])(?:release|deploy(?:ment)?|publish)(?![a-z])", re.I)
MIGRATION_DIRS = {"migrations", "migrations_pg", "drizzle"}
ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}", re.I | re.ASCII)


def row(path, rule, reason, line=1):
    return {"path": path, "line": line, "rule": rule, "reason": reason}


def starts_on_main(config):
    config = config or {}
    if not isinstance(config, dict):
        return True
    if "branches" in config:
        # GitHub's negative patterns are ordered: a later inclusion can re-add main.
        enabled = False
        for pattern in config["branches"] or []:
            if fnmatch.fnmatchcase("main", pattern.removeprefix("!")):
                enabled = not pattern.startswith("!")
        return enabled
    if "tags" in config or "tags-ignore" in config:
        return "branches-ignore" in config and not any(
            fnmatch.fnmatchcase("main", p) for p in (config["branches-ignore"] or []))
    return not any(fnmatch.fnmatchcase("main", p) for p in (config.get("branches-ignore") or []))


def _raw_merge_labels(value):
    found = set()
    if isinstance(value, str):
        found.update(HARDCODED_MERGE_LABEL.findall(value))
    elif isinstance(value, list):
        for item in value:
            found.update(_raw_merge_labels(item))
    elif isinstance(value, dict):
        for v in value.values():
            found.update(_raw_merge_labels(v))
    return found


def _raw_pr_label_routing(value):
    found = set()
    if isinstance(value, str):
        found.update(m.group(0).lower() for m in PR_LABEL_RUNNER_EXPR.finditer(value))
    elif isinstance(value, list):
        for item in value:
            found.update(_raw_pr_label_routing(item))
    elif isinstance(value, dict):
        for v in value.values():
            found.update(_raw_pr_label_routing(v))
    return found


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)


def _indirect_pr_label_runner_routing(job):
    """Catch jobs that compute runner labels from PR priority labels in env/outputs/steps."""
    texts = [s for k, v in job.items() if k != "runs-on" for s in _strings(v)]
    if not texts:
        return False
    combined = "\n".join(texts)
    return bool(
        PRIORITY_LABEL_LITERAL.search(combined)
        and ("github.event.pull_request.labels" in combined.lower() or RUNNER_LABEL_TOKEN.search(combined))
    )


def workflow_debt(workflows, *, repository="", visibility=""):
    # Use the same GitHub event, job-if, matrix and runner selector semantics
    # as workflow-lint; local reusable jobs inherit the event of their caller.
    import yaml
    spec = importlib.util.spec_from_file_location("delivery_merge_lane", Path(__file__).resolve().parents[3] / "scripts/merge_lane.py")
    gh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gh)

    documents = {}
    job_lines = {}
    for path, text in workflows.items():
        try:
            docs = yaml.load(text, Loader=gh.WorkflowLoader)
        except yaml.YAMLError:
            # Syntax/ref validation belongs to workflow-lint, not this ratchet.
            continue
        if isinstance(docs, dict) and isinstance(docs.get("jobs"), dict):
            documents[path] = docs
            try:
                node = yaml.compose(text, Loader=yaml.BaseLoader)
                fields = dict((k.value, v) for k, v in node.value) if isinstance(node, yaml.MappingNode) else {}
                jnode = fields.get("jobs")
                if isinstance(jnode, yaml.MappingNode):
                    job_lines[path] = {k.value: v.start_mark.line + 1 for k, v in jnode.value}
            except yaml.YAMLError:
                pass
    debt = {}
    org = repository.split("/", 1)[0] if "/" in repository else None
    for result in gh.runner_evaluations({path: workflows[path] for path in documents}, only_events=PRE_MERGE, org=org):
        for label in sorted(BIG_RUNNERS.intersection(result.values)):
            path = ".github/workflows/" + result.file
            debt[(path, PR_RUNNER, result.job, label)] = row(path, PR_RUNNER,
                f"Job {result.job!r} can select {label} before merge. Use standard/large or move the heavy lane off the write path.",
                result.line)
    # Rule #45 (DM #1153 / DM #1169): zero-exemption full-repo hard-fail across all 4 Orgs.
    for path, document in documents.items():
        for job_id, job in document["jobs"].items():
            if not isinstance(job, dict):
                continue
            if ("runs-on" in job and _raw_pr_label_routing(job["runs-on"])) or _indirect_pr_label_runner_routing(job):
                debt[(path, PR_LABEL_RUNNER_ROUTING, job_id)] = row(
                    path,
                    PR_LABEL_RUNNER_ROUTING,
                    f"Job {job_id!r} routes runners from pull_request labels (DM #1153 / Rule #45 zero-exemption hard-fail). "
                    f"Derive dispatch strictly from authoritative event context via runner-select@main; never self-promote via PR labels.",
                    job_lines.get(path, {}).get(job_id, 1),
                )
    if repository.strip().lower() != "sylphxai/.github":
        for path, document in documents.items():
            for job_id, job in document["jobs"].items():
                if not isinstance(job, dict) or "runs-on" not in job:
                    continue
                for label in sorted(_raw_merge_labels(job["runs-on"])):
                    debt[(path, HARDCODED_MERGE_RUNNER, job_id, label)] = row(
                        path,
                        HARDCODED_MERGE_RUNNER,
                        f"Job {job_id!r} hardcodes {label!r} in runs-on (DM #712). Call "
                        f"SylphxAI/.github/.github/actions/runner-select@main in a sylphx-linux-control "
                        f"plan job and reference ${{{{ needs.plan.outputs.runner-<size> }}}} instead.",
                        job_lines.get(path, {}).get(job_id, 1),
                    )
        if visibility.strip().lower() == "private":
            priv_ctx = {"github.event.repository.visibility": {"private"}}
            pub_ctx = {"github.event.repository.visibility": {"public"}}
            for path, document in documents.items():
                for job_id, job in document["jobs"].items():
                    if not isinstance(job, dict):
                        continue
                    cond = job.get("if")
                    if not isinstance(cond, str) or "visibility" not in cond.lower():
                        continue
                    if not gh.runnable(job, priv_ctx) and gh.runnable(job, pub_ctx):
                        debt[(path, PUBLIC_ONLY_JOB_GATE, job_id)] = row(
                            path,
                            PUBLIC_ONLY_JOB_GATE,
                            f"Job {job_id!r} requires repository visibility == 'public' in a private repository, "
                            f"silently skipping execution forever (Charter Law 5 / HQ #884). Remove the public-only "
                            f"gate or support private self-hosted execution.",
                            job_lines.get(path, {}).get(job_id, 1),
                        )
    for path, document in documents.items():
        trigger = document.get("on")
        event_map = trigger if isinstance(trigger, dict) else dict.fromkeys(gh.events(document))
        contexts = [{"github.event_name": {event}, "github.ref": {"refs/heads/main"}, "github.ref_name": {"main"}}
                    for event, config in event_map.items()
                    if event in {"push", "workflow_dispatch", "schedule", "workflow_run", "repository_dispatch", "release"}
                    and starts_on_main(config)]
        concurrency = document.get("concurrency")
        if (gh.epiow_verify(repository, path) and isinstance(concurrency, dict)
                and any(ctx["github.event_name"] == {"push"} for ctx in contexts)
                and gh.unsafe_verify_push(repository, path, workflows[path], concurrency.get("cancel-in-progress", False))):
            debt[(path, TRUNK_CANCEL, "workflow")] = row(path, TRUNK_CANCEL,
                "Only the reviewed cumulative Verify may cancel a main push. Set cancel-in-progress: false.")
        workflow_lane = TRUNK_LANE.search(PurePosixPath(path).stem) or TRUNK_LANE.search(str(document.get("name", "")))
        locations = [("workflow", document)] if workflow_lane else []
        locations.extend((f"job {job_id!r}", job) for job_id, job in document["jobs"].items()
                         if isinstance(job, dict) and (workflow_lane or TRUNK_LANE.search(job_id)
                                                        or TRUNK_LANE.search(str(job.get("name", "")))))
        for location, config in locations:
            concurrency = config.get("concurrency")
            if not isinstance(concurrency, dict) or "cancel-in-progress" not in concurrency:
                continue
            cancel = concurrency["cancel-in-progress"]
            if any(gh.runnable(config, ctx) and gh.expression(cancel, ctx) == {True} for ctx in contexts):
                debt[(path, TRUNK_CANCEL, location)] = row(path, TRUNK_CANCEL,
                    f"{location} cancels in-flight trunk release/deploy/publish runs. Set cancel-in-progress: false or restrict it to pull_request.")
    return debt


def full_tree_findings(head, regular_paths, *, repository="", visibility=""):
    """Zero-exemption full-repo hard-fail rules (runs with or without a base commit)."""
    current = regular_paths(head.entries(), head.entries())
    head_files = sorted(p for p in current if WORKFLOW_PATH.fullmatch(p))
    if head_files:
        head._prefetch(head_files)
        after = workflow_debt({p: head.read(p, encoding_errors="replace") for p in head_files}, repository=repository, visibility=visibility)
        for key in sorted(after):
            if key[1] in HARD_FAIL_WORKFLOW_RULES:
                yield after[key]
    yield from sylphx_migrate_lint_findings(head, current)
    yield from _ci_standard.full_tree_findings(head, current, repository=repository)


def workflow_findings(head, base, current, previous, changed, *, repository="", visibility=""):
    if visibility != "public" and any(SPEND_PATH.fullmatch(path) for path in changed):
        yield from _load_sibling("runner_spend").findings(head, SPEND_PATH, row)
    head_files = sorted(p for p in current if WORKFLOW_PATH.fullmatch(p))
    if not head_files:
        return
    head._prefetch(head_files)
    after = workflow_debt({p: head.read(p, encoding_errors="replace") for p in head_files}, repository=repository, visibility=visibility)
    # Zero-exemption hard-fail workflow rules fire unconditionally on the full repo tree.
    emitted = {key for key in after if key[1] in HARD_FAIL_WORKFLOW_RULES}
    for key in sorted(emitted):
        yield after[key]
    if not any(WORKFLOW_PATH.fullmatch(path) for path in changed):
        return
    base_files = sorted(p for p in previous if WORKFLOW_PATH.fullmatch(p))
    base._prefetch(base_files)
    before = workflow_debt({p: base.read(p, encoding_errors="replace") for p in base_files}, repository=repository, visibility=visibility)
    for key in sorted(after.keys() - before.keys() - emitted):
        yield after[key]


def _crate_stats(tree, paths, skip):
    """Return (rs_counts, integration_test_binary_counts) per nearest actual Cargo package."""
    manifests = sorted(p for p in paths if PurePosixPath(p).name == "Cargo.toml" and not skip(p))
    tree._prefetch(manifests)
    roots = set()
    for path in manifests:
        # The existing Cargo recognizer supplies TOML support on older runtimes.
        text = tree.read(path, encoding_errors="replace") or ""
        if re.search(r"(?m)^\s*\[\s*package\s*\]\s*(?:#.*)?$", text):
            roots.add(str(PurePosixPath(path).parent))
    counts = Counter()
    test_binaries = Counter()
    for path in paths:
        if not path.endswith(".rs") or skip(path):
            continue
        posix = PurePosixPath(path)
        for directory in posix.parents:
            root = str(directory)
            if root in roots:
                counts[root] += 1
                rel = posix.relative_to(directory).parts
                # Cargo auto-discovers tests/<name>.rs and tests/<dir>/main.rs as separate test binaries.
                if len(rel) == 2 and rel[0] == "tests":
                    test_binaries[root] += 1
                elif len(rel) == 3 and rel[0] == "tests" and rel[2] == "main.rs":
                    test_binaries[root] += 1
                break
    return counts, test_binaries


def crate_counts(tree, paths, skip):
    """Assign each Rust source to the nearest actual package, not its workspace."""
    counts, _ = _crate_stats(tree, paths, skip)
    return counts


def crate_findings(head, base, current, previous, added, removed, skip):
    if not any(path.endswith(".rs") or PurePosixPath(path).name == "Cargo.toml" for path in added | removed):
        return
    _, after_bins = _crate_stats(head, current, skip)
    if not any(n > MAX_INTEGRATION_TEST_BINARIES for n in after_bins.values()):
        return
    _, before_bins = _crate_stats(base, previous, skip)
    for root in sorted(after_bins):
        prev = before_bins.get(root, 0)
        if after_bins[root] > MAX_INTEGRATION_TEST_BINARIES and after_bins[root] > prev:
            yield row(str(PurePosixPath(root, "Cargo.toml")), TEST_BINARY_BLOAT,
                      f"Rust package integration test binaries grew from {prev} to {after_bins[root]} (ceiling: <={MAX_INTEGRATION_TEST_BINARIES}). Consolidate tests/*.rs into grouped harnesses (tests/<group>/main.rs or tests/<group>.rs + submodule directory) to prevent multi-GB linker bloat.")


def migration_path(path, skip):
    parts = PurePosixPath(path).parts
    return (path.lower().endswith(".sql") and not skip(path)
            and any(part in MIGRATION_DIRS for part in parts[:-1]))


def migration_id(path):
    prefix, separator, slug = PurePosixPath(path).name[:-4].partition("_")
    if not separator or not slug:
        return None
    if ULID.fullmatch(prefix):
        return prefix.upper()
    if re.fullmatch(r"[0-9]{14}", prefix):
        try:
            datetime(int(prefix[:4]), *(int(prefix[i:i+2]) for i in range(4, 14, 2)))
            return prefix
        except ValueError:
            pass
    return None


def migration_findings(current, added, skip):
    new = sorted(p for p in added if migration_path(p, skip))
    if not new:
        return
    # Engines order migrations within their directory. Independent stores can
    # use the same second; two migration IDs for one store cannot.
    ids = defaultdict(list)
    for path in sorted(current):
        if migration_path(path, skip) and (key := migration_id(path)):
            ids[PurePosixPath(path).parent, key].append(path)
    for path in new:
        key = migration_id(path)
        if not key:
            yield row(path, MIGRATION_NAME, "Use a valid YYYYMMDDHHMMSS_<slug>.sql (UTC) or ULID_<slug>.sql. Do not rename applied migrations (ADR-081).")
        elif len(paths := ids[PurePosixPath(path).parent, key]) > 1:
            yield row(path, MIGRATION_NAME, f"Migration ID {key} also belongs to {', '.join(p for p in paths if p != path)}. Assign a unique timestamp or ULID.")


def _parse_sylphx_migrate_config(tree, paths):
    """Return (mig_dir, baseline_path) if sylphx.toml declares engine = 'sylphx', else None."""
    if "sylphx.toml" not in paths:
        return None
    tree._prefetch(["sylphx.toml"])
    text = tree.read("sylphx.toml", encoding_errors="replace") or ""
    try:
        data = tomllib.loads(text)
    except ValueError:
        return None
    db = data.get("database")
    if not isinstance(db, dict):
        return None
    mig = db.get("migrations")
    if not isinstance(mig, dict):
        return None
    if str(mig.get("engine", "")).strip().lower() != "sylphx":
        return None
    mig_dir = str(mig.get("dir", "migrations")).strip().strip("/")
    baseline = str(mig.get("legacy_lint_baseline", "")).strip().strip("/")
    return mig_dir or "migrations", baseline


def _step_invokes_sylphx_migrate_lint(step):
    if not isinstance(step, dict):
        return False
    uses = step.get("uses")
    if isinstance(uses, str) and SYLPHX_MIGRATE_LINT_ACTION_RE.search(uses.strip()):
        return True
    run = step.get("run")
    if isinstance(run, str):
        for line in run.splitlines():
            code = line.split("#", 1)[0]
            if SYLPHX_MIGRATE_LINT_CMD_RE.search(code):
                return True
    return False


def _has_premerge_sylphx_migrate_lint(tree, paths):
    """Return True if at least one pre-merge workflow runs sylphx migrate lint (directly or via local reusable workflow)."""
    import yaml

    wf_paths = sorted(p for p in paths if WORKFLOW_PATH.fullmatch(p))
    if not wf_paths:
        return False
    tree._prefetch(wf_paths)
    spec = importlib.util.spec_from_file_location("delivery_merge_lane", Path(__file__).resolve().parents[3] / "scripts/merge_lane.py")
    gh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gh)

    docs = {}
    for p in wf_paths:
        text = tree.read(p, encoding_errors="replace") or ""
        try:
            doc = yaml.load(text, Loader=gh.WorkflowLoader)
        except yaml.YAMLError:
            continue
        if isinstance(doc, dict) and isinstance(doc.get("jobs"), dict):
            docs[p] = doc

    direct_lint = set()
    calls = defaultdict(set)
    for p, doc in docs.items():
        for job in doc["jobs"].values():
            if not isinstance(job, dict):
                continue
            uses = job.get("uses")
            if isinstance(uses, str):
                target = uses.strip().split("@", 1)[0].removeprefix("./")
                if target in docs:
                    calls[p].add(target)
            steps = job.get("steps")
            if isinstance(steps, list) and any(_step_invokes_sylphx_migrate_lint(s) for s in steps):
                direct_lint.add(p)

    # Fixed-point propagation across local reusable workflows (uses: ./.github/workflows/*.yml).
    lint_wfs = set(direct_lint)
    changed_fp = True
    while changed_fp:
        changed_fp = False
        for caller, targets in calls.items():
            if caller not in lint_wfs and (targets & lint_wfs):
                lint_wfs.add(caller)
                changed_fp = True

    for p in lint_wfs:
        if PRE_MERGE.intersection(gh.events(docs[p])):
            return True
    return False


def sylphx_migrate_lint_findings(head, current):
    """DM #10996/#10997 (G15): zero-exemption full-repo hard-fail requiring pre-merge
    sylphx migrate lint CI parity for every [database.migrations] engine = 'sylphx' repo."""
    cfg = _parse_sylphx_migrate_config(head, current)
    if cfg is None:
        return
    mig_dir, _baseline = cfg
    if _has_premerge_sylphx_migrate_lint(head, current):
        return
    yield row(
        "sylphx.toml",
        SYLPHX_MIGRATE_LINT_PARITY,
        f"sylphx.toml declares [database.migrations] engine = 'sylphx' (dir={mig_dir!r}), "
        f"but no pull_request/merge_group workflow runs `sylphx migrate lint` (DM #10996/#10997 G15 zero-exemption hard-fail). "
        f"Add `uses: SylphxAI/.github/.github/actions/sylphx-migrate-lint@main` so deploy-blocking MIG* "
        f"findings fail pre-merge instead of silently pinning Production.",
    )


def _declared_migration_dir(tree, paths):
    """Return normalized [database.migrations].dir from sylphx.toml if declared, else None."""
    if "sylphx.toml" not in paths:
        return None
    tree._prefetch(["sylphx.toml"])
    text = tree.read("sylphx.toml", encoding_errors="replace") or ""
    try:
        data = tomllib.loads(text)
    except ValueError:
        return None
    db = data.get("database")
    if not isinstance(db, dict):
        return None
    mig = db.get("migrations")
    if not isinstance(mig, dict):
        return None
    raw_dir = mig.get("dir")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        return None
    return PurePosixPath(raw_dir.strip().strip("/")).as_posix()


def _is_root_competing_migration_file(path, skip):
    if not path.lower().endswith(".sql") or skip(path):
        return False
    parent = PurePosixPath(path).parent.as_posix()
    return parent in {"migrations", "migrations_pg", "drizzle", "db/migrations", "db/sql", "prisma/migrations", "migrations/drizzle"}


def dual_migration_dir_findings(head, current, added, skip):
    """HQ #965 (G16): forbid adding SQL migrations outside the canonical [database.migrations] dir or creating db/sql + db/migrations dual trees."""
    declared = _declared_migration_dir(head, current)
    new_sql = sorted(p for p in added if p.lower().endswith(".sql") and not skip(p))
    if not new_sql:
        return
    # Case 1: sylphx.toml declares a single canonical root migration dir -> reject newly added SQL in competing root migration dirs.
    if declared:
        for path in new_sql:
            parent = PurePosixPath(path).parent.as_posix()
            if parent != declared and _is_root_competing_migration_file(path, skip):
                yield row(
                    path,
                    DUAL_MIGRATION_DIRS,
                    f"sylphx.toml declares canonical [database.migrations] dir = {declared!r}, "
                    f"so adding SQL into competing directory {parent!r} creates a dual-track schema tree. "
                    f"Add migrations strictly under {declared!r} (HQ #965 G16).",
                )
    # Case 2: same <scope>/db/ parent carrying BOTH db/sql/*.sql and db/migrations/*.sql simultaneously.
    db_dirs = defaultdict(set)
    for path in current:
        if not path.lower().endswith(".sql") or skip(path):
            continue
        parts = PurePosixPath(path).parent.parts
        if len(parts) >= 2 and parts[-2] == "db" and parts[-1] in {"sql", "migrations"}:
            scope = PurePosixPath(*parts[:-2]).as_posix() if len(parts) > 2 else ""
            db_dirs[scope].add(PurePosixPath(*parts).as_posix())
    for path in new_sql:
        parts = PurePosixPath(path).parent.parts
        if len(parts) >= 2 and parts[-2] == "db" and parts[-1] in {"sql", "migrations"}:
            scope = PurePosixPath(*parts[:-2]).as_posix() if len(parts) > 2 else ""
            parent = PurePosixPath(*parts).as_posix()
            if len(db_dirs[scope]) > 1 and (not declared or parent != declared):
                dirs = ", ".join(sorted(db_dirs[scope]))
                yield row(
                    path,
                    DUAL_MIGRATION_DIRS,
                    f"Competing SQL migration directories under '{scope or '<repo-root>'}/db/' ({dirs}). "
                    f"Consolidate onto one canonical migration directory (HQ #965 G16).",
                )


def _is_dual_track_prod_source(path, skip):
    if skip(path):
        return False
    p = PurePosixPath(path)
    if p.suffix.lower() not in DUAL_TRACK_EXTS:
        return False
    lower_parts = {part.lower() for part in p.parts[:-1]}
    if lower_parts & DUAL_TRACK_SKIP_PARTS:
        return False
    stem = p.stem.lower()
    if (
        stem.startswith("test_")
        or stem.endswith(("_test", "_tests", ".test", ".spec"))
        or ".test." in p.name.lower()
        or ".spec." in p.name.lower()
    ):
        return False
    return True


def _parse_bridge_span(header_text):
    """Return ('missing', None) | ('invalid', msg) | ('ok', span_days)."""
    m = DUAL_TRACK_BRIDGE_RE.search(header_text)
    if not m:
        return "missing", None
    try:
        start = date.fromisoformat(m.group(1))
        end = date.fromisoformat(m.group(2))
    except ValueError:
        return "invalid", f"Invalid ISO date in '{m.group(0)}'; expected YYYY-MM-DD..YYYY-MM-DD."
    span = (end - start).days
    if span <= 0 or span > DUAL_TRACK_MAX_DAYS:
        return "invalid", (
            f"Dual-track bridge '{m.group(0)}' spans {span}d (allowed: 1..={DUAL_TRACK_MAX_DAYS}d). "
            f"Execute a one-shot clean-cut instead of long-lived dual-tracks (HQ #965 G16)."
        )
    return "ok", span


def dual_track_findings(head, current, added, changed, skip):
    """HQ #965 (G16): block newly added unbounded legacy/compat/dual-track production source modules (>14d)."""
    added_dual = sorted(
        p for p in added
        if _is_dual_track_prod_source(p, skip) and DUAL_TRACK_STEM.search(PurePosixPath(p).stem)
    )
    changed_prod = sorted(
        p for p in changed
        if p in current and p not in added_dual and _is_dual_track_prod_source(p, skip)
    )
    to_read = added_dual + changed_prod
    if not to_read:
        return
    head._prefetch(to_read)
    for path in added_dual:
        text = head.read(path, encoding_errors="replace") or ""
        header = "\n".join(text.splitlines()[:40])
        status, info = _parse_bridge_span(header)
        if status == "missing":
            yield row(
                path,
                UNBOUNDED_DUAL_TRACK,
                f"Newly added legacy/dual-track module '{path}' lacks a bounded "
                f"'dual-track-bridge: YYYY-MM-DD..YYYY-MM-DD' header (max {DUAL_TRACK_MAX_DAYS}d). "
                f"Cut over directly and delete the predecessor in the same PR (HQ #965 G16).",
            )
        elif status == "invalid":
            yield row(path, UNBOUNDED_DUAL_TRACK, info)
    for path in changed_prod:
        text = head.read(path, encoding_errors="replace") or ""
        header = "\n".join(text.splitlines()[:40])
        if "dual-track-bridge:" in header:
            status, info = _parse_bridge_span(header)
            if status == "invalid":
                yield row(path, UNBOUNDED_DUAL_TRACK, info)


def _load_sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod
_orphan_workspace, _ci_standard = _load_sibling("orphan_workspace"), _load_sibling("ci_standard")
def findings(head, base, changed, regular_paths, skip, *, repository="", visibility=""):
    current, previous = regular_paths(head.entries(), head.entries()), regular_paths(base.entries(), base.entries())
    added, removed = current - previous, previous - current
    yield from workflow_findings(head, base, current, previous, changed, repository=repository, visibility=visibility)
    yield from crate_findings(head, base, current, previous, added, removed, skip)
    yield from _orphan_workspace.orphan_workspace_findings(head, base, current, previous, added, removed, changed, skip, row)
    yield from migration_findings(current, added, skip)
    yield from dual_migration_dir_findings(head, current, added, skip)
    yield from dual_track_findings(head, current, added, changed, skip)
    yield from sylphx_migrate_lint_findings(head, current)
    yield from _ci_standard.findings(head, base, current, previous, changed, repository=repository)
