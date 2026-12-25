#!/usr/bin/env python3
"""Bound jobs, forbid manual gates and keep required failures visible.

Actionlint owns syntax and reference resolution. PyYAML's base nodes preserve
source locations and accept both block and flow YAML without implicit booleans.
Reusable-workflow call jobs cannot declare timeout-minutes in GitHub's schema;
the executable jobs in the called workflow are checked instead.
"""

from __future__ import annotations

import datetime
import fnmatch
import json
import os
import pathlib
import posixpath
import re
import shlex
import sys
import tomllib
from collections import Counter
from typing import NamedTuple

import yaml

import agent_native
from workflow_baseline import available_base, git_output
from concurrency_group import scan_concurrency_group
from perf_gate import delivered, excludes_pre_merge, _strip_comment
from expected_checks import DECLARATION, check_declaration

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "scripts"))
from merge_lane import WorkflowLoader, expression, merge_lane_findings, runner_evaluations
from trunk_verify import epiow_verify, unsafe_verify_push
from audit_optimistic_merge import load_policy, exemption_for, waived_rows
from workflow_ref_policy import ENTERPRISE_SOURCES, FULL_SHA, GITHUB_REF, LAST_PROVIDER_SHA, retired, valid_ref
from artifact_retention import (
    action_problems as artifact_retention_action_problems,
    ci_workflows as artifact_ci_workflows,
    is_failure_only_diagnostic,
    workflow_problems as artifact_retention_workflow_problems,
)

VALID_RULES = ("all", "artifact-retention")


class Finding(NamedTuple):
    file: str
    line: int
    problem: str
    blocking: bool = False


def fields(node):
    return {key.value: value for key, value in node.value} if isinstance(node, yaml.MappingNode) else {}


def scalar(node):
    return node.value if isinstance(node, yaml.ScalarNode) else ""


def sequence(node):
    return node.value if isinstance(node, yaml.SequenceNode) else []


def dependencies(job):
    node = fields(job).get("needs")
    return [scalar(n) for n in sequence(node)] if isinstance(node, yaml.SequenceNode) else [scalar(node)]


def masks_failure(command):
    lexer = shlex.shlex(command.replace("\\\n", ""), posix=False, punctuation_chars="|&;")
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        # Non-shell run bodies can contain unmatched shell quotes. Still check
        # the explicit failure-swallowing idiom without making shell syntax a gate.
        return "|| true" in command or "||true" in command
    return any(a == "||" and b.strip("\"'") == "true" for a, b in zip(tokens, tokens[1:]))


def required_jobs(jobs):
    roots = []
    for name, node in jobs.items():
        job = fields(node)
        actions = [scalar(fields(step).get("uses")) for step in sequence(job.get("steps"))]
        if name == "ci-ok" or scalar(job.get("name")) == "ci-ok" or any(
            any(f"/actions/{aggregate}@" in action for aggregate in ("needs-pass", "ci-ok", "ci-ok-polling"))
            for action in actions
        ):
            roots.append(name)
    # ci-ok can aggregate all checks via the API, with no local needs graph.
    if not roots or any(not scalar(fields(jobs[root]).get("needs")) and
                        not sequence(fields(jobs[root]).get("needs")) for root in roots):
        return set(jobs)
    required = set()
    pending = roots[:]
    while pending:
        name = pending.pop()
        if name in required or name not in jobs:
            continue
        required.add(name)
        pending.extend(dependencies(jobs[name]))
    return required


PRE_MERGE_EVENTS = frozenset({"pull_request", "pull_request_target", "merge_group"})
HEAVY_BUILD_RUNNER = re.compile(
    r"\bsylphx-linux-(?:small|standard|large|xlarge|2xlarge)(?:-merge)?\b"
)
SYNC_VERIFY_CALL = re.compile(r"^\./\.github/workflows/verify\.ya?ml$", re.I)
DOCKER_BUILD_CMD = re.compile(r"\bdocker(?:\s+buildx)?\s+build\b")
DOCKER_BUILD_ACTION = re.compile(r"^docker/build-push-action@", re.I)
DIRECT_TRUNK_VERIFY_LANE = re.compile(r"(?<![a-z])(?:verif(?:y|ication)|ci)(?![a-z])", re.I)
MUTATING_SHIP_LANE = re.compile(r"(?<![a-z])(?:release|deploy(?:ment)?|publish)(?![a-z])", re.I)
CACHE_READBACK_PROBE = re.compile(r"actions-cache-door-readback", re.I)
GHA_CACHE_MODE_MAX = re.compile(r"type=gha[^\s'\"]*mode=max|mode=max[^\s'\"]*type=gha", re.I)
CONTROL_ONLY_ACTIONS = frozenset({
    "actions/checkout",
    "dorny/paths-filter",
    "auth-surface-guard",
    "brand",
    "chat-senders",
    "ci-ok",
    "ci-ok-polling",
    "ci-policy",
    "ci-range",
    "contribution-policy",
    "expected-checks",
    "identifiers",
    "keel-pin-check",
    "literal-address-guard",
    "main-red-gate",
    "migration-guard",
    "needs-pass",
    "plain-language",
    "pr-base-ci",
    "repository-binding",
    "secret-scan",
    "stack-conformance",
    "tree-verified-check",
    "workflow-lint",
    "zh-hant",
})


def _workflow_event_map(document):
    triggers = fields(document).get("on")
    if isinstance(triggers, yaml.MappingNode):
        return fields(triggers)
    if isinstance(triggers, yaml.SequenceNode):
        return {scalar(n): None for n in triggers.value}
    if isinstance(triggers, yaml.ScalarNode):
        return {scalar(triggers): None}
    return {}


def _runs_on_pre_merge(event_map, job_if):
    pre = set(event_map) & PRE_MERGE_EVENTS
    if not pre:
        return False
    if not job_if:
        return True
    if excludes_pre_merge(job_if):
        return False
    cond = unwrap_expression(job_if)
    # Explicit positive guard restricting the job strictly to non-pre-merge events.
    if "||" not in cond:
        for term in split_expression(cond, "&&"):
            m = re.fullmatch(
                r"\s*github\.event_name\s*==\s*(['\"])([a-z_]+)\1\s*", term
            )
            if m and m.group(2) not in PRE_MERGE_EVENTS:
                return False
    return True


def _workflow_has_pre_merge_paths(event_map):
    pre = [e for e in PRE_MERGE_EVENTS if e in event_map]
    if not pre:
        return False
    return all(
        "paths" in fields(event_map[e]) or "paths-ignore" in fields(event_map[e])
        for e in pre
    )


def _action_kind(uses_value):
    uses_value = uses_value.strip()
    if not uses_value:
        return ""
    base = uses_value.split("@", 1)[0]
    if "/.github/actions/" in base:
        return base.rsplit("/.github/actions/", 1)[1]
    if base.startswith("./.github/actions/"):
        return base.removeprefix("./.github/actions/")
    return base


def _is_control_only_job(job):
    steps = sequence(job.get("steps"))
    if not steps:
        return False
    saw_control_action = False
    for step in steps:
        props = fields(step)
        if "run" in props:
            return False
        action = _action_kind(scalar(props.get("uses")))
        if not action or action not in CONTROL_ONLY_ACTIONS:
            return False
        if action != "actions/checkout":
            saw_control_action = True
    return saw_control_action


def scan_ci_theater(document, name, node, add):
    job = fields(node)
    event_map = _workflow_event_map(document)
    job_if = scalar(job.get("if")).strip()
    pre_merge = _runs_on_pre_merge(event_map, job_if)

    # 1. Forbid synchronous verify.yml calls inside pull_request/merge_group.
    uses_node = job.get("uses")
    if pre_merge and uses_node is not None and SYNC_VERIFY_CALL.fullmatch(scalar(uses_node).strip()):
        add(
            uses_node,
            f"job {name}: synchronous call to verify.yml in pull_request/merge_group duplicates post-merge verification; keep verify.yml post-merge/async",
        )

    # 2. Forbid control-only jobs sitting on standard/large/xlarge build runners.
    runner_node = job.get("runs-on")
    if runner_node is not None and HEAVY_BUILD_RUNNER.search(node_text(runner_node)) and _is_control_only_job(job):
        add(
            runner_node,
            f"job {name}: control-only job runs on a build pool ({node_text(runner_node)}); move to sylphx-linux-control to avoid build-queue contention",
        )

    # 3. Forbid ungated docker build steps in pull_request/merge_group.
    if pre_merge and not job_if and not _workflow_has_pre_merge_paths(event_map):
        for step in sequence(job.get("steps")):
            props = fields(step)
            if scalar(props.get("if")).strip():
                continue
            step_uses = props.get("uses")
            if step_uses is not None and DOCKER_BUILD_ACTION.search(scalar(step_uses).strip()):
                add(
                    step_uses,
                    f"job {name}: ungated docker build action in pull_request/merge_group; gate on affected-path outputs or move post-merge",
                )
                break
            step_run = props.get("run")
            if step_run is not None:
                cmd = "\n".join(_strip_comment(line) for line in scalar(step_run).splitlines())
                if DOCKER_BUILD_CMD.search(cmd):
                    add(
                        step_run,
                        f"job {name}: ungated docker build in pull_request/merge_group; gate on affected-path outputs or move post-merge",
                    )
                    break


def _push_starts_on_main(push_node):
    if push_node is None:
        return True
    cfg = fields(push_node)
    if not cfg:
        return True
    if "branches" in cfg:
        enabled = False
        for item in sequence(cfg.get("branches")):
            pattern = scalar(item)
            if fnmatch.fnmatchcase("main", pattern.removeprefix("!")):
                enabled = not pattern.startswith("!")
        return enabled
    if "tags" in cfg or "tags-ignore" in cfg:
        return "branches-ignore" in cfg and not any(
            fnmatch.fnmatchcase("main", scalar(item)) for item in sequence(cfg.get("branches-ignore"))
        )
    return not any(
        fnmatch.fnmatchcase("main", scalar(item)) for item in sequence(cfg.get("branches-ignore"))
    )


def scan_direct_trunk_concurrency(file, document, add, repository, text):
    stem = pathlib.PurePosixPath(file).stem
    wf_name = scalar(fields(document).get("name"))
    if not epiow_verify(repository, file) and (MUTATING_SHIP_LANE.search(stem) or MUTATING_SHIP_LANE.search(wf_name)):
        return
    if not (DIRECT_TRUNK_VERIFY_LANE.search(stem) or DIRECT_TRUNK_VERIFY_LANE.search(wf_name)):
        return
    event_map = _workflow_event_map(document)
    if "push" not in event_map or not _push_starts_on_main(event_map["push"]):
        return
    conc_node = fields(document).get("concurrency")
    conc = fields(conc_node)
    if not conc or "cancel-in-progress" not in conc:
        return
    cancel_node = conc["cancel-in-progress"]
    if unsafe_verify_push(repository, file, text, scalar(cancel_node), expression):
        add(
            cancel_node,
            "trunk push workflow cancels active main verification; set cancel-in-progress: false "
            "or use cancel-in-progress: ${{ github.event_name == 'pull_request' }} for PRs",
        )


def scan_gha_cache_mode_max(file, name, node, add):
    if CACHE_READBACK_PROBE.search(file):
        return
    job = fields(node)
    for step in sequence(job.get("steps")):
        props = fields(step)
        step_with = fields(props.get("with"))
        cache_to = step_with.get("cache-to")
        if cache_to is not None and GHA_CACHE_MODE_MAX.search(scalar(cache_to)):
            add(
                cache_to,
                f"job {name}: BuildKit cache export type=gha with mode=max stalls on multi-GB layers; "
                "use internal registry cache (type=registry,ref=registry.sylphx.com/...) via image-lane.yml or mode=min + sccache",
            )
            continue
        step_run = props.get("run")
        if step_run is not None:
            cmd = "\n".join(_strip_comment(line) for line in scalar(step_run).splitlines())
            if GHA_CACHE_MODE_MAX.search(cmd):
                add(
                    step_run,
                    f"job {name}: BuildKit cache export type=gha with mode=max stalls on multi-GB layers; "
                    "use internal registry cache (type=registry,ref=registry.sylphx.com/...) via image-lane.yml or mode=min + sccache",
                )


def scan_sylphx_toml_direct_trunk(root):
    manifest = root / "sylphx.toml"
    if not manifest.is_file():
        return []
    try:
        text = manifest.read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return []
    ci = data.get("ci")
    if isinstance(ci, dict) and ci.get("merge") == "optimistic":
        line = 1
        for idx, raw in enumerate(text.splitlines(), 1):
            if re.match(r'^\s*merge\s*=\s*["\']optimistic["\']', raw):
                line = idx
                break
        return [Finding(
            "sylphx.toml",
            line,
            'sylphx.toml: [ci] merge = "optimistic" is retired under Enterprise Direct-Trunk; '
            'remove the legacy override (Enterprise defaults to direct + auto-revert) or set merge = "direct"',
            False,
        )]
    return []


def _is_blocking_runner_finding(problem):
    """Retired -merge build aliases warn under report-only and fail under enforce."""
    return "runs-on selects retired build runner aliases" not in problem


def scan_workflow(file, text, evaluations=None, *, artifact_ci_caller=False, repository=""):
    document = yaml.compose(text, Loader=WorkflowLoader)
    jobs = fields(fields(document).get("jobs"))
    required = required_jobs(jobs)
    findings = []
    if evaluations is None:
        evaluations = runner_evaluations({file: text})
        for finding in merge_lane_findings({}, evaluations=evaluations, check_all_events=True, canonical=True):
            findings.append(Finding(file, finding.line,
                f"job {finding.job}: {finding.problem}",
                _is_blocking_runner_finding(finding.problem)))

    def add(node, problem, *, blocking=False):
        findings.append(Finding(file, node.start_mark.line + 1, problem, blocking))

    scan_direct_trunk_concurrency(file, document, add, repository, text)
    scan_concurrency_group(fields(document).get("concurrency"), "workflow", add)

    for name, node in jobs.items():
        job = fields(node)
        scan_concurrency_group(job.get("concurrency"), f"job {name}", add)
        routes = [e for e in evaluations if e.job == name and
                  e.file == file.removeprefix('.github/workflows/')]
        scan_io_job(document, name, node, add, routes)
        scan_ci_theater(document, name, node, add)
        scan_gha_cache_mode_max(file, name, node, add)
        if "uses" not in job and "timeout-minutes" not in job:
            add(node, f"job {name}: missing timeout-minutes")
        # Manual gates are forbidden even outside the required needs graph.
        for part in [node, *sequence(job.get("steps"))]:
            properties = fields(part)
            action = properties.get("uses")
            if "manual-approval" in scalar(action).lower():
                add(action, f"job {name}: manual approval gate is forbidden; deployments and checks must run automatically", blocking=True)
            for key in ("if", "run"):
                gate = properties.get(key)
                value = scalar(gate).lower()
                if "window:booked" in value or "maintenance-window" in value:
                    add(gate, f"job {name}: manual maintenance-window booking (window:booked) is forbidden; use rolling updates or workload-scheduled automatic windows", blocking=True)
            if name not in required:
                continue
            ignore = properties.get("continue-on-error")
            if (ignore is not None and scalar(ignore).lower() != "false"
                    and (part is node or not is_failure_only_diagnostic(part))):
                add(ignore, f"job {name}: continue-on-error can hide a required failure")
            run = properties.get("run")
            if run is not None and masks_failure(scalar(run)):
                add(run, f"job {name}: || true hides a required failure")
    findings.extend(Finding(file, line, problem, True)
                    for line, problem in artifact_retention_workflow_problems(text, ci_caller=artifact_ci_caller))
    return findings


IO_LABEL = "sylphx-linux-io"
SHA = re.compile(r"[0-9a-fA-F]{40}\Z")
FORK_GUARD = "github.event.workflow_run.head_repository.full_name==github.repository"


def node_text(node):
    if isinstance(node, yaml.ScalarNode):
        return node.value
    if isinstance(node, yaml.SequenceNode):
        return " ".join(node_text(n) for n in node.value)
    return " ".join(node_text(n) for n in fields(node).values())


def split_expression(value, operator):
    """Split only top-level operators, respecting strings and parentheses."""
    parts, start, depth, quote, index = [], 0, 0, False, 0
    while index < len(value):
        char = value[index]
        if char == "'":
            if quote and index + 1 < len(value) and value[index + 1] == "'":
                index += 2
                continue
            quote = not quote
        elif not quote:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif depth == 0 and value.startswith(operator, index):
                parts.append(value[start:index].strip())
                index += len(operator)
                start = index
                continue
        index += 1
    return parts + [value[start:].strip()]


def unwrap_expression(value):
    value = value.strip()
    if value.startswith("${{") and value.endswith("}}"):
        value = value[3:-2].strip()
    while value.startswith("(") and value.endswith(")"):
        # Only strip parentheses enclosing the entire expression.
        depth, quote, closes_early = 0, False, False
        for index, char in enumerate(value):
            if char == "'":
                quote = not quote
            elif not quote:
                depth += (char == "(") - (char == ")")
                if depth == 0 and index < len(value) - 1:
                    closes_early = True
                    break
        if closes_early:
            break
        value = value[1:-1].strip()
    return value


def requires_same_repository(value):
    value = unwrap_expression(value)
    alternatives = split_expression(value, "||")
    if len(alternatives) > 1:
        return all(requires_same_repository(part) for part in alternatives)
    terms = split_expression(value, "&&")
    if len(terms) > 1:
        return any(requires_same_repository(part) for part in terms)
    return re.sub(r"\s+", "", value) == FORK_GUARD


def guarded_io_route(value, guarded=False):
    value = unwrap_expression(value)
    alternatives = split_expression(value, "||")
    if len(alternatives) > 1:
        return all(guarded_io_route(part, guarded) for part in alternatives)
    terms = split_expression(value, "&&")
    if len(terms) > 1:
        guarded = guarded or any(requires_same_repository(part) for part in terms)
        return all(guarded_io_route(part, guarded) for part in terms)
    return IO_LABEL not in value or guarded


def scan_io_job(document, name, node, add, routes):
    job = fields(node)
    runner = job.get("runs-on")
    route = node_text(runner)
    matrix_io = "matrix." in route and IO_LABEL in node_text(job.get("strategy"))
    io_events = {e.event for e in routes if IO_LABEL in e.values}
    triggers = fields(document).get("on")
    event_names = set(fields(triggers)) or {scalar(n) for n in sequence(triggers)} or {scalar(triggers)}
    if not routes and event_names - {'workflow_call', ''}:
        return
    if routes and not io_events:
        return
    if not routes and IO_LABEL not in route and not matrix_io:
        return

    def fail(where, problem):
        add(where, f"job {name}: io pool: {problem}", blocking=True)

    steps = sequence(job.get("steps"))
    checkouts = []
    for step in steps:
        props = fields(step)
        if "run" in props:
            fail(props["run"], "inline run is forbidden; use SHA-pinned actions")
        action = props.get("uses")
        target = scalar(action)
        if not action:
            continue
        if target.startswith("./"):
            path = posixpath.normpath(target)
            providers = [(base, trusted) for base, trusted in checkouts
                         if path == base or path.startswith(base + "/") or base == "."]
            overwritten = any(not trusted and base.startswith(path + "/")
                              for base, trusted in checkouts)
            if (path.startswith("../") or path == ".." or overwritten or not providers
                    or not max(providers, key=lambda p: len(p[0]))[1]):
                fail(action, "local action requires a preceding SylphxAI/.github checkout with a 40-hex ref")
        elif not valid_ref(target):
            fail(action, "remote uses must be pinned to a 40-hex SHA or be an enterprise .github @main reference")
        if target.lower().startswith("actions/checkout@"):
            options = fields(props.get("with"))
            base = posixpath.normpath(scalar(options.get("path")) or ".")
            if "${{" in base or base.startswith(("../", "/")) or base == "..":
                # The destination may overlap any previously trusted checkout.
                checkouts = [(".", False)]
                continue
            trusted = (scalar(options.get("repository")) == "SylphxAI/.github"
                       and bool(SHA.fullmatch(scalar(options.get("ref"))))
                       and "if" not in props and "continue-on-error" not in props
                       and scalar(options.get("clean")) != "false"
                       and "${{" not in base and not base.startswith(("../", "/")) and base != "..")
            # A checkout also replaces provenance below its destination.
            checkouts = [(p, t) for p, t in checkouts
                         if base != "." and p != base and not p.startswith(base + "/")]
            checkouts.append((base, trusted))

    workflow_run = ("workflow_run" in fields(triggers)
                    or scalar(triggers) == "workflow_run"
                    or any(scalar(n) == "workflow_run" for n in sequence(triggers)))
    if workflow_run and (not routes or 'workflow_run' in io_events) and not requires_same_repository(scalar(job.get("if"))):
        if matrix_io or not guarded_io_route(route):
            fail(runner, "workflow_run io routing requires head_repository.full_name == github.repository")

    permissions = fields(job.get("permissions"))
    if scalar(permissions.get("contents")) != "read":
        fail(job.get("permissions") or node, "declare job-level minimal permissions with contents: read")
    for permission, value in permissions.items():
        level = scalar(value)
        if not (permission in {"contents", "actions", "pull-requests", "checks", "statuses"}
                and level in {"read", "none"}):
            fail(value, f"permission {permission}: {level} is outside minimal io permissions")

    # Workflow env/defaults are inherited, so scan them as well as the full job.
    nodes = [node, fields(document).get("env"), fields(document).get("defaults")]
    for scope in nodes:
        text = node_text(scope)
        if any(re.search(r"\bsecrets\b", expression, re.I)
               for expression in re.findall(r"\$\{\{(.*?)\}\}", text, re.S)):
            fail(scope, "repository secrets are forbidden on io jobs")


def enterprise_refs(text, *, composite=False):
    """Yield the workflow job (or composite), node and ref for each enterprise use."""
    document = fields(yaml.compose(text, Loader=WorkflowLoader))
    if composite:
        runs = fields(document.get("runs"))
        groups = [("", sequence(runs.get("steps")) if scalar(runs.get("using")) == "composite" else [])]
    else:
        groups = [(job, [node, *sequence(fields(node).get("steps"))])
                  for job, node in fields(document.get("jobs")).items()]
    for scope, nodes in groups:
        for node in nodes:
            action = fields(node).get("uses")
            target = scalar(action)
            ref = GITHUB_REF.fullmatch(target)
            if ref and ref["repo"].lower() in ENTERPRISE_SOURCES:
                yield scope, action, ref


def event_base(name, event):
    if name in {"pull_request", "pull_request_target"}:
        base = event.get("pull_request", {}).get("base", {}).get("sha", "")
    elif name == "merge_group":
        base = event.get("merge_group", {}).get("base_sha", "")
    elif name == "push":
        base = event.get("before", "")
    else:
        base = ""
    return base if isinstance(base, str) and FULL_SHA.fullmatch(base) and base != "0" * 40 else ""


def enterprise_pin_findings(root, workflows, actions, base):
    """Grandfather only existing occurrences in the same file and job."""
    base_checked = False
    for composite, files in ((False, workflows), (True, actions)):
        for file, text in files.items():
            path = file if composite else ".github/workflows/" + file
            invalid = []
            for scope, node, ref in enterprise_refs(text, composite=composite):
                # Money has its own closed OIDC contract (#732), never a legacy exemption.
                if ref["repo"].lower() == "sylphxai/.github" and ref["path"] in {
                    ".github/actions/money-access-verify", ".github/actions/money-catalogue-apply",
                }:
                    if ref["repo"] != "SylphxAI/.github" or not re.fullmatch(r"[0-9a-f]{40}", ref["ref"] or ""):
                        yield Finding(path, node.start_mark.line + 1,
                                      "shared Money actions require SylphxAI/.github and a lowercase 40-hex SHA", True)
                elif retired(ref["repo"], ref["path"]) or ref["ref"] != "main":
                    invalid.append((scope, node, ref))
            if not invalid:
                continue
            legacy = Counter()
            maintenance = Counter()
            if not base_checked:
                base = available_base(root, base)
                base_checked = True
            if base:
                old = git_output(root, "show", f"{base}:{path}")
                if old is not None:
                    try:
                        for scope, node, ref in enterprise_refs(old.decode("utf-8"), composite=composite):
                            if FULL_SHA.fullmatch(ref["ref"] or ""):
                                legacy[scope, scalar(node)] += 1
                                if retired(ref["repo"], ref["path"]):
                                    maintenance[scope, ref["path"]] += 1
                    except (UnicodeError, yaml.YAMLError):
                        pass  # An unreadable baseline cannot grant an exception.
            for scope, node, ref in invalid:
                key = scope, scalar(node)
                if retired(ref["repo"], ref["path"]):
                    # Consume one old occurrence even when advancing it. A new
                    # or duplicated pin cannot borrow the same baseline twice.
                    api = scope, ref["path"]
                    if maintenance[api] and (legacy[key] or ref["ref"] == LAST_PROVIDER_SHA):
                        maintenance[api] -= 1
                        if legacy[key]:
                            legacy[key] -= 1
                    else:
                        yield Finding(path, node.start_mark.line + 1,
                                      "first-party API retired; migrate or maintain an existing immutable pin at "
                                      + LAST_PROVIDER_SHA, True)
                    continue
                if legacy[key]:
                    legacy[key] -= 1
                    continue
                problem = "first-party enterprise .github refs must use @main"
                if FULL_SHA.fullmatch(ref["ref"] or ""):
                    problem += ", not a 40-hex SHA pin"
                yield Finding(path, node.start_mark.line + 1, problem, True)


def _composite_actions(root):
    folder = root / ".github/actions"
    actions = {}
    if folder.is_dir():
        for path in sorted(folder.rglob("action.y*ml")):
            if path.is_file() and path.name in ("action.yml", "action.yaml"):
                actions[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    return actions


def exempt(repository, today):
    source = pathlib.Path(__file__).resolve().parents[3]
    scope = json.loads((source / 'policy/merge-lane-scope.json').read_text())
    if repository in scope['excluded_repositories']:
        return {'class': 'paused-or-stopped', 'owner': 'CEO', 'review': 'portfolio lifecycle decision',
                **scope['excluded_repositories'][repository]}
    policy = load_policy(source / 'policy/optimistic-merge.json')
    entry, _ = exemption_for(policy, repository, today)
    # Existing audit-only no-build/frozen entries do not silently waive the
    # runner rule. Only an explicit, expiring R8 policy does.
    return entry if entry and (entry['class'] in ('hands-off', 'frozen-legacy') or
        entry['class'] == 'static-runner-policy' and 'R8' in waived_rows(policy, entry)) else None


def scan_dir(root, rules="all"):
    if rules not in VALID_RULES:
        raise ValueError(f"unknown workflow-lint rules: {rules}")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    entry = exempt(repository, datetime.datetime.now(datetime.timezone.utc).date()) if repository else None
    if entry and entry['class'] in ('hands-off', 'frozen-legacy', 'paused-or-stopped'):
        return []
    folder = root / ".github/workflows"
    findings = []
    workflows = {}
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.suffix in (".yml", ".yaml"):
                text = path.read_text(encoding="utf-8")
                workflows[path.name] = text
    actions = _composite_actions(root)
    artifact_ci = artifact_ci_workflows(workflows)
    if rules == "artifact-retention":
        found = [Finding('.github/workflows/' + name, line, problem, True)
                 for name, text in workflows.items()
                 for line, problem in artifact_retention_workflow_problems(text, ci_caller=name in artifact_ci)]
        found.extend(Finding(rel, line, problem, True)
                     for rel, text in actions.items()
                     for line, problem in artifact_retention_action_problems(text))
        return found
    private = None
    event = {}
    try:
        event = json.loads(pathlib.Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        private = event.get("repository", {}).get("private")
    except (KeyError, OSError, ValueError):
        pass
    name = os.environ.get("GITHUB_EVENT_NAME", "")
    baseline = event_base(name, event)
    if name == "workflow_dispatch":
        # A shallow checkout still records the first parent in the commit header.
        commit = git_output(root, "cat-file", "commit", "HEAD")
        parent = re.search(rb"^parent ([a-f0-9]{40})$", (commit or b"").split(b"\n\n", 1)[0], re.M)
        baseline = parent[1].decode("ascii") if parent else ""
    findings.extend(enterprise_pin_findings(root, workflows, actions, baseline))
    org = repository.split("/")[0] if repository else None
    evaluations = runner_evaluations(workflows, private=private, org=org)
    for name, text in workflows.items():
        findings.extend(scan_workflow('.github/workflows/' + name, text, evaluations,
                                      artifact_ci_caller=name in artifact_ci, repository=repository))
    for rel, text in actions.items():
        findings.extend(Finding(rel, line, problem, True)
                        for line, problem in artifact_retention_action_problems(text))
    findings.extend(Finding(DECLARATION, 1, problem, True) for problem in check_declaration(root, workflows))
    findings.extend(scan_sylphx_toml_direct_trunk(root))
    if entry:
        return findings
    for finding in merge_lane_findings(workflows, evaluations=evaluations,
                                       check_all_events=True, canonical=True):
        findings.append(Finding(".github/workflows/" + finding.file, finding.line,
            f"job {finding.job}: {finding.problem}",
            _is_blocking_runner_finding(finding.problem)))
    return findings


def exit_code(findings, mode):
    if mode not in ("enforce", "report-only"):
        raise ValueError(f"unknown contract mode: {mode}")
    return int(any(f.blocking for f in findings) or (bool(findings) and mode == "enforce"))


def main():
    mode = os.environ.get("CONTRACT_MODE", "enforce")
    rules = os.environ.get("WORKFLOW_LINT_RULES", "all")
    if rules not in VALID_RULES:
        raise ValueError(f"unknown workflow-lint rules: {rules}")
    exit_code([], mode)
    state = delivered(dict(os.environ))
    if state is True:
        print("workflow-contract: delivered customer repository; skipped")
        return 0
    if rules == "all" and os.environ.get("GITHUB_REPOSITORY"):
        agent_native.enforce(os.environ["GITHUB_REPOSITORY"], os.environ.get("GITHUB_STEP_SUMMARY", ""))
    if state is None and os.environ.get("GITHUB_ACTIONS") == "true":
        # An unreadable property is not proof of an artifact-policy exemption.
        print("::warning::workflow-contract: delivered property unreadable; skipping other contract rules")
        rules = "artifact-retention"
    findings = scan_dir(pathlib.Path.cwd(), rules=rules)
    for finding in findings:
        level = "error" if finding.blocking or mode == "enforce" else "warning"
        print(f"::{level} file={finding.file},line={finding.line}::{finding.problem}")
    print(f"workflow-contract: {len(findings)} violation(s), mode={mode}, rules={rules}")
    return exit_code(findings, mode)


if __name__ == "__main__":
    sys.exit(main())
