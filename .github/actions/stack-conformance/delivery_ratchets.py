"""Forward-only CI, Cargo package size, and SQL migration identity checks."""
from collections import Counter, defaultdict
from datetime import datetime
import fnmatch
import importlib.util
from pathlib import Path, PurePosixPath
import re

PR_RUNNER = "no-pr-xlarge-gate"
TRUNK_CANCEL = "no-cancel-in-progress-trunk-verify"
CRATE_GROWTH = "no-mega-crate-growth"
MIGRATION_NAME = "no-sequential-sql-migrations"
HARDCODED_MERGE_RUNNER = "no-hardcoded-merge-runner"
HARDCODED_MERGE_LABEL = re.compile(r"\bsylphx-linux-(?:small|standard|large|xlarge|2xlarge|review|poller)-merge\b")
WORKFLOW_PATH = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
BIG_RUNNERS = frozenset(f"sylphx-linux-{size}{suffix}" for size in ("xlarge", "2xlarge") for suffix in ("", "-merge"))
PRE_MERGE = {"pull_request", "pull_request_target", "merge_group"}
TRUNK_LANE = re.compile(r"(?<![a-z])(?:verif(?:y|ication)|release|deploy(?:ment)?|publish)(?![a-z])", re.I)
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


def workflow_debt(workflows, *, repository=""):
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
    for path, document in documents.items():
        trigger = document.get("on")
        event_map = trigger if isinstance(trigger, dict) else dict.fromkeys(gh.events(document))
        contexts = [{"github.event_name": {event}, "github.ref": {"refs/heads/main"}, "github.ref_name": {"main"}}
                    for event, config in event_map.items()
                    if event in {"push", "workflow_dispatch", "schedule", "workflow_run", "repository_dispatch", "release"}
                    and starts_on_main(config)]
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
                    f"{location} cancels in-flight trunk runs. Set cancel-in-progress: false or restrict it to pull_request.")
    return debt


def workflow_findings(head, base, current, previous, changed, *, repository=""):
    if not any(WORKFLOW_PATH.fullmatch(path) for path in changed):
        return
    head_files = sorted(p for p in current if WORKFLOW_PATH.fullmatch(p))
    base_files = sorted(p for p in previous if WORKFLOW_PATH.fullmatch(p))
    head._prefetch(head_files)
    base._prefetch(base_files)
    after = workflow_debt({p: head.read(p, encoding_errors="replace") for p in head_files}, repository=repository)
    before = workflow_debt({p: base.read(p, encoding_errors="replace") for p in base_files}, repository=repository)
    for rule in sorted(after.keys() - before.keys()):
        yield after[rule]


def crate_counts(tree, paths, skip):
    """Assign each Rust source to the nearest actual package, not its workspace."""
    manifests = sorted(p for p in paths if PurePosixPath(p).name == "Cargo.toml" and not skip(p))
    tree._prefetch(manifests)
    roots = set()
    for path in manifests:
        # The existing Cargo recognizer supplies TOML support on older runtimes.
        text = tree.read(path, encoding_errors="replace") or ""
        if re.search(r"(?m)^\s*\[\s*package\s*\]\s*(?:#.*)?$", text):
            roots.add(str(PurePosixPath(path).parent))
    counts = Counter()
    for path in paths:
        if not path.endswith(".rs") or skip(path):
            continue
        for directory in PurePosixPath(path).parents:
            if str(directory) in roots:
                counts[str(directory)] += 1
                break
    return counts


def crate_findings(head, base, current, previous, added, removed, skip):
    if not any(path.endswith(".rs") or PurePosixPath(path).name == "Cargo.toml" for path in added | removed):
        return
    before = crate_counts(base, previous, skip)
    if not any(n >= 250 for n in before.values()):
        return
    after = crate_counts(head, current, skip)
    for root in sorted(before):
        if before[root] >= 250 and after[root] > before[root]:
            yield row(str(PurePosixPath(root, "Cargo.toml")), CRATE_GROWTH,
                      f"Rust package grew from {before[root]} to {after[root]} .rs files. Extract a crate or reduce its net file count.")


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


def findings(head, base, changed, regular_paths, skip, *, repository=""):
    current = regular_paths(head.entries(), head.entries())
    previous = regular_paths(base.entries(), base.entries())
    added, removed = current - previous, previous - current
    yield from workflow_findings(head, base, current, previous, changed, repository=repository)
    yield from crate_findings(head, base, current, previous, added, removed, skip)
    yield from migration_findings(current, added, skip)
