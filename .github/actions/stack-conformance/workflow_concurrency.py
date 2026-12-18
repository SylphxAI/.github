"""Workflow concurrency ratchets for trunk release safety and push queue deduplication."""
from pathlib import PurePosixPath
import fnmatch
import re

TRUNK_CANCEL = "no-cancel-in-progress-trunk-verify"
PER_RUN_PUSH_CONCURRENCY = "no-per-run-push-concurrency"
# Only mutating release/deploy/publish lanes must refuse in-flight trunk
# cancellation. Read-only cumulative Verify/CI lanes on Direct-Trunk SHOULD
# preempt superseded runs with cancel-in-progress: true (ADR-01KYTNE0B96325DDAD28FD1341).
TRUNK_LANE = re.compile(r"(?<![a-z])(?:release|deploy(?:ment)?|publish)(?![a-z])", re.I)
EXPR_BLOCK_RE = re.compile(r"\$\{\{(.*?)\}\}", re.S)
PER_RUN_TOKEN_RE = re.compile(r"\bgithub\.(?:run_id|sha)\b", re.I)
TERNARY_RE = re.compile(r"^(?P<cond>.+?)&&(?P<then>.+?)\|\|(?P<else>.+)$", re.S)
PUSH_CTX = {"github.event_name": {"push"}, "github.ref": {"refs/heads/main"}, "github.ref_name": {"main"}}


def starts_on_main(config):
    config = config or {}
    if not isinstance(config, dict):
        return True
    if "branches" in config:
        enabled = False
        for pattern in config["branches"] or []:
            if fnmatch.fnmatchcase("main", pattern.removeprefix("!")):
                enabled = not pattern.startswith("!")
        return enabled
    if "tags" in config or "tags-ignore" in config:
        return "branches-ignore" in config and not any(
            fnmatch.fnmatchcase("main", pattern) for pattern in (config["branches-ignore"] or [])
        )
    return not any(fnmatch.fnmatchcase("main", pattern) for pattern in (config.get("branches-ignore") or []))


def has_branch_push(event_map):
    if "push" not in event_map:
        return False
    cfg = event_map.get("push")
    if not isinstance(cfg, dict):
        return True
    if ("tags" in cfg or "tags-ignore" in cfg) and "branches" not in cfg and "branches-ignore" not in cfg:
        return False
    return True


def per_run_tokens_on_push(group, gh):
    if not isinstance(group, str) or not PER_RUN_TOKEN_RE.search(group):
        return ()
    found = set()
    for match in EXPR_BLOCK_RE.finditer(group):
        expr = match.group(1).strip()
        if not PER_RUN_TOKEN_RE.search(expr):
            continue
        ternary = TERNARY_RE.match(expr)
        if ternary and gh is not None:
            cond_vals = gh.expression("${{ " + ternary.group("cond").strip() + " }}", PUSH_CTX)
            if cond_vals == {False}:
                found.update(m.group(0).lower() for m in PER_RUN_TOKEN_RE.finditer(ternary.group("else")))
                continue
            if cond_vals == {True}:
                found.update(m.group(0).lower() for m in PER_RUN_TOKEN_RE.finditer(ternary.group("then")))
                continue
        found.update(m.group(0).lower() for m in PER_RUN_TOKEN_RE.finditer(expr))
    return tuple(sorted(found))


def collect_concurrency_debt(path, document, gh, row, debt):
    trigger = document.get("on")
    event_map = trigger if isinstance(trigger, dict) else dict.fromkeys(gh.events(document))
    contexts = [
        {"github.event_name": {event}, "github.ref": {"refs/heads/main"}, "github.ref_name": {"main"}}
        for event, config in event_map.items()
        if event in {"push", "workflow_dispatch", "schedule", "workflow_run", "repository_dispatch", "release"}
        and starts_on_main(config)
    ]
    workflow_lane = TRUNK_LANE.search(PurePosixPath(path).stem) or TRUNK_LANE.search(str(document.get("name", "")))
    trunk_locs = [("workflow", document)] if workflow_lane else []
    trunk_locs.extend(
        (f"job {job_id!r}", job)
        for job_id, job in document["jobs"].items()
        if isinstance(job, dict) and (workflow_lane or TRUNK_LANE.search(job_id) or TRUNK_LANE.search(str(job.get("name", ""))))
    )
    for location, config in trunk_locs:
        concurrency = config.get("concurrency")
        if not isinstance(concurrency, dict) or "cancel-in-progress" not in concurrency:
            continue
        cancel = concurrency["cancel-in-progress"]
        if any(gh.runnable(config, ctx) and gh.expression(cancel, ctx) == {True} for ctx in contexts):
            debt[(path, TRUNK_CANCEL, location)] = row(
                path, TRUNK_CANCEL,
                f"{location} cancels in-flight trunk release/deploy/publish runs. Set cancel-in-progress: false or restrict it to pull_request.",
            )
    if not has_branch_push(event_map):
        return
    all_locs = [("workflow", document)] + [
        (f"job {job_id!r}", job) for job_id, job in document["jobs"].items() if isinstance(job, dict)
    ]
    for location, config in all_locs:
        concurrency = config.get("concurrency")
        group = concurrency if isinstance(concurrency, str) else (concurrency.get("group") if isinstance(concurrency, dict) else None)
        if not group or not gh.runnable(config, PUSH_CTX):
            continue
        tokens = per_run_tokens_on_push(group, gh)
        if tokens:
            joined = ", ".join(tokens)
            debt[(path, PER_RUN_PUSH_CONCURRENCY, location)] = row(
                path, PER_RUN_PUSH_CONCURRENCY,
                f"{location} uses per-run concurrency token ({joined}) on push, disabling GitHub Actions queue deduplication (Axiom 4/10). Key push concurrency on github.ref instead.",
            )
