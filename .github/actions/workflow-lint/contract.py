#!/usr/bin/env python3
"""Bound jobs, forbid manual gates and keep required failures visible.

Actionlint owns syntax and reference resolution. PyYAML's base nodes preserve
source locations and accept both block and flow YAML without implicit booleans.
Reusable-workflow call jobs cannot declare timeout-minutes in GitHub's schema;
the executable jobs in the called workflow are checked instead.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import posixpath
import re
import shlex
import sys
from typing import NamedTuple

import yaml

from perf_gate import delivered
from expected_checks import DECLARATION, check_declaration

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "scripts"))
from merge_lane import WorkflowLoader, contexts, events, merge_lane_findings, runnable, runner_evaluations
from audit_optimistic_merge import load_policy, exemption_for, waived_rows
from workflow_ref_policy import valid_ref
from pr_concurrency import problems as pr_concurrency_problems
from artifact_retention import (
    action_problems as artifact_retention_action_problems,
    ci_workflows as artifact_ci_workflows,
    is_failure_only_diagnostic,
    workflow_problems as artifact_retention_workflow_problems,
)

VALID_RULES = ("all", "pr-concurrency", "artifact-retention")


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


GATING_EVENTS = {"pull_request", "merge_group"}
ADVISORY = re.compile(r"^#\s*optimistic-merge:\s*advisory\b(.*)$", re.I | re.M)


def aggregate_action(action):
    """Only the shared action, including its checked-out local spelling."""
    for name in ("ci-ok", "ci-ok-polling"):
        path = f".github/actions/{name}"
        if action == "./" + path or action.startswith("SylphxAI/.github/" + path + "@"):
            return name
    return ""


def gate_coverage(workflows):
    """Every independently triggered job needs a completion boundary or a reason.

    A local reusable call is covered as a job in its caller's needs graph. Its
    standalone PR/merge-group run, if any, still needs its own boundary: a call
    in another workflow cannot await that independent run.
    """
    documents = {file: yaml.compose(text, Loader=yaml.BaseLoader) for file, text in workflows.items()}
    decoded = {file: yaml.load(text, Loader=WorkflowLoader) or {} for file, text in workflows.items()}
    findings, active, gates, advisory = [], {}, {}, {}
    explicit_queue_gates = []
    for file, document in documents.items():
        jobs = fields(fields(document).get("jobs"))
        # A column-zero header comment cannot be confused with text in a run body.
        header = workflows[file][:fields(document).get("jobs", document).start_mark.index] if document else ""
        declaration = ADVISORY.search(header)
        reason = declaration.group(1).strip(" \t:-—") if declaration else ""
        advisory[file] = bool(reason)
        if declaration and not reason:
            findings.append(Finding(file, header[:declaration.start()].count("\n") + 1,
                "advisory declaration must include a reason", True))
        for event in sorted(events(decoded[file]) & GATING_EVENTS):
            context = {"github.event_name": {event}, "github.event.repository.private": {True, False}}
            running = {name for name, job in (decoded[file].get("jobs") or {}).items()
                       if any(runnable(job, c) for c in contexts(job, context))}
            active[file, event] = running
            for name in sorted(running):
                job = fields(jobs[name])
                steps = [fields(step) for step in sequence(job.get("steps"))]
                aggregates = [step for step, value in zip(steps, decoded[file]["jobs"][name].get("steps", []))
                              if aggregate_action(scalar(step.get("uses"))) and runnable(value, context)]
                pollers = [step for step in aggregates
                           if aggregate_action(scalar(step.get("uses"))) == "ci-ok-polling"]
                explicit = name == "ci-ok" or scalar(job.get("name")) == "ci-ok"
                if explicit or aggregates:
                    gate = (file, name, pollers)
                    gates.setdefault(event, []).append(gate)
                    if event == "merge_group" and explicit:
                        explicit_queue_gates.append(gate)
    # A secondary verdict is not a queue gate merely because it uses the same
    # action. The queue can tear down the group once ci-ok succeeds, so jobs
    # that finish after it cannot establish their own coverage.
    if explicit_queue_gates:
        gates["merge_group"] = explicit_queue_gates
    for (file, event), running in active.items():
        jobs = fields(fields(documents[file]).get("jobs"))
        covered = set()
        for gate_file, root, pollers in gates.get(event, []):
            if pollers:
                # Polling observes all nonignored GitHub Actions checks, including
                # path-filtered jobs outside an explicit required list.
                for poller in pollers:
                    inputs = fields(poller.get("with"))
                    ignored = scalar(inputs.get("ignore"))
                    self_name = scalar(inputs.get("job-name")) or "ci-ok"
                    for name in running:
                        check = scalar(fields(jobs[name]).get("name")) or name
                        # Check names may include matrix suffixes or interpolated
                        # values. Prove they cannot match an ignored name rather
                        # than guessing an unexpanded name will be observed.
                        parts = re.split(r"(\$\{\{.*?\}\})", check)
                        pattern = "".join(".*" if part.startswith("${{") else re.escape(part) for part in parts)
                        if "strategy" in fields(jobs[name]):
                            pattern += r"(?: \(.*\))?"
                        excluded = {n.strip() for n in ignored.split(",")} | {self_name}
                        if "${{" not in ignored + self_name and not any(re.fullmatch(pattern, n) for n in excluded):
                            covered.add(name)
            if file != gate_file:
                continue
            pending, visited = [root], set()
            while pending:
                name = pending.pop()
                if name in visited or name not in jobs:
                    continue
                visited.add(name)
                covered.add(name)
                pending.extend(dependencies(jobs[name]))
        for name in sorted(running - covered):
            if not advisory[file]:
                findings.append(Finding(file, jobs[name].start_mark.line + 1,
                    f"job {name}: {event} job is outside ci-ok's required closure; "
                    "add it to the gate or declare # optimistic-merge: advisory <reason>", True))
    return findings


def scan_workflow(file, text, evaluations=None, *, artifact_ci_caller=False):
    document = yaml.compose(text, Loader=WorkflowLoader)
    jobs = fields(fields(document).get("jobs"))
    required = required_jobs(jobs)
    findings = []
    if evaluations is None:
        evaluations = runner_evaluations({file: text})
        for finding in merge_lane_findings({}, evaluations=evaluations, check_all_events=True):
            findings.append(Finding(file, finding.line,
                f"job {finding.job}: {finding.problem}", True))

    def add(node, problem, *, blocking=False):
        findings.append(Finding(file, node.start_mark.line + 1, problem, blocking))

    for name, node in jobs.items():
        job = fields(node)
        routes = [e for e in evaluations if e.job == name and
                  e.file == file.removeprefix('.github/workflows/')]
        scan_io_job(document, name, node, add, routes)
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
            fail(action, "remote uses must be pinned to a 40-hex SHA (enterprise .github may use @main)")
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
    # Rule-scoped adoption does not execute unrelated rule families. In
    # particular, runner evaluation and ci-ok closure are not prerequisites for
    # adopting PR supersession or bounded artifact retention on a repository
    # with an existing CI graph.
    if rules == "pr-concurrency":
        return [Finding('.github/workflows/' + name, line, problem, True)
                for name, text in workflows.items()
                for line, problem in pr_concurrency_problems(text, workflows=workflows)]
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
    try:
        event = json.loads(pathlib.Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        private = event.get("repository", {}).get("private")
    except (KeyError, OSError, ValueError):
        pass
    notes = []
    evaluations = runner_evaluations(workflows, private=private)
    for name, text in workflows.items():
        findings.extend(scan_workflow('.github/workflows/' + name, text, evaluations,
                                      artifact_ci_caller=name in artifact_ci))
        findings.extend(Finding('.github/workflows/' + name, line, problem, True)
                        for line, problem in pr_concurrency_problems(text, workflows=workflows))
    for rel, text in actions.items():
        findings.extend(Finding(rel, line, problem, True)
                        for line, problem in artifact_retention_action_problems(text))
    findings.extend(gate_coverage({'.github/workflows/' + name: text for name, text in workflows.items()}))
    findings.extend(Finding(DECLARATION, 1, problem, True) for problem in check_declaration(root, workflows))
    if entry:
        return findings
    for finding in merge_lane_findings(workflows, private=private,
            org=repository.split("/")[0] if repository else None, notes=notes,
            evaluations=evaluations, check_all_events=True):
        findings.append(Finding(".github/workflows/" + finding.file, finding.line,
            f"job {finding.job}: {finding.problem}", True))
    for note in notes:
        print(f"::notice file=.github/workflows/{note.file},line={note.line}::job {note.job}: {note.problem}")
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
    if state is None and os.environ.get("GITHUB_ACTIONS") == "true":
        # An unreadable property is not proof of an artifact-policy exemption.
        print("::warning::workflow-contract: delivered property unreadable; skipping other contract rules")
        if rules == "pr-concurrency":
            return 0
        rules = "artifact-retention"
    findings = scan_dir(pathlib.Path.cwd(), rules=rules)
    for finding in findings:
        level = "error" if finding.blocking or mode == "enforce" else "warning"
        print(f"::{level} file={finding.file},line={finding.line}::{finding.problem}")
    print(f"workflow-contract: {len(findings)} violation(s), mode={mode}, rules={rules}")
    return exit_code(findings, mode)


if __name__ == "__main__":
    sys.exit(main())
