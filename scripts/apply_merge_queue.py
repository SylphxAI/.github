#!/usr/bin/env python3
"""Converge the merge queue and review rules of every repository ruleset on policy/merge-queue.json.

GitHub does not accept a `merge_queue` rule in an organization or enterprise
ruleset (REST: only the repository rule schema carries it; docs: "Require merge
queue ... is not available for rulesets created at the organization level"), so
the queue is configured once per repository. This file's policy is the one
source, and this tool is how it reaches every repository.

Policy: docs/merge-queue-settings.md. Dry-run is the default; nothing is written
without --apply.

  scripts/apply_merge_queue.py                     # dry-run diff of every repository
  scripts/apply_merge_queue.py --dry-run --json    # the same, machine-readable
  scripts/apply_merge_queue.py --repo SylphxAI/.github
  scripts/apply_merge_queue.py --repo SylphxAI/.github --only-check pr-metadata
  scripts/apply_merge_queue.py --apply --backup-dir DIR [--repo ORG/NAME ...]
  scripts/apply_merge_queue.py --rollback DIR      # put the saved merge_queue parameters back
  scripts/apply_merge_queue.py --check             # exit 1 when any ruleset drifts
  scripts/apply_merge_queue.py --audit-bypasses [--enterprise SLUG ...] [--org ORG ...]

What it manages: merge_queue parameters, the pull_request approving review
count and extra-approval flag, empty required_status_checks rule removal, and
the App bindings of explicitly scoped policy required_checks.
`require_extra_approval_for_unattributed_changes` adds one approving review when
a pull request carries commits GitHub cannot attribute to a user (every desk
App's), so it would hold every bot pull request for an approval `ci-ok` already
made; the policy converges it to false. Empty `required_status_checks: []` rules
inside a ruleset carrying another rule enforce nothing and are pruned. Non-empty
required checks are additive: unrelated checks and every other ruleset field are
preserved except for administrator break-glass convergence. `--audit-bypasses` reads REST ruleset details and fails closed when
`bypass_actors` is missing/redacted or not the approved administrator list.
Inherited organization or enterprise rulesets are reported and never written.
The repository baseline can also update default-only approval parameters;
serialize writes by these two tools (each PUT replaces the ruleset body).
The strict flag is converged to false on rulesets carrying a merge queue;
non-queue rulesets retain their strict flag. The fast gate is reported fleet-wide, but checks are changed
only on the declared repository/ruleset ID/name targets. Before adding a gate,
follow the first-check bootstrap in docs/merge-queue-settings.md. Rollback restores queue parameters only; required-check
recovery uses the saved before object and a supported ruleset update.

Reads are one GraphQL query per 100 repositories of an organization, then one
custom-property read per selected, non-excluded repository, and one ruleset-
detail read per selected, non-excluded repository ruleset (its bypass list and extra-approval flag are
not in the GraphQL schema).
Delivered repositories and unreadable delivery properties are excluded before
planning, so they cost no detail read and no write. Writes are paced one second
apart, are read back, and stop at the first HTTP 403.
--apply refuses an existing backup; --rollback restores only queue parameters.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY = ROOT / "policy" / "merge-queue.json"
HANDS_OFF_POLICY = ROOT / "policy" / "optimistic-merge.json"
REVIEW_KEY = "required_approving_review_count"
EXTRA_APPROVAL_KEY = "require_extra_approval_for_unattributed_changes"
STRICT_KEY = "strict_required_status_checks_policy"

# REST (snake_case) <-> GraphQL (camelCase) names of the merge queue parameters.
PARAMS = {
    "merge_method": "mergeMethod",
    "grouping_strategy": "groupingStrategy",
    "max_entries_to_build": "maxEntriesToBuild",
    "min_entries_to_merge": "minEntriesToMerge",
    "max_entries_to_merge": "maxEntriesToMerge",
    "min_entries_to_merge_wait_minutes": "minEntriesToMergeWaitMinutes",
    "check_response_timeout_minutes": "checkResponseTimeoutMinutes",
}
ENUMS = {"merge_method": {"MERGE", "SQUASH", "REBASE"}, "grouping_strategy": {"ALLGREEN", "HEADGREEN"}}
PUT_KEYS = ("name", "target", "enforcement", "bypass_actors", "conditions", "rules")
WRITE_PAUSE_SECONDS = 1.0
ORG_ADMIN = {"actor_id": 1, "actor_type": "OrganizationAdmin", "bypass_mode": "always"}
REPO_ADMIN = {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}


def desired_bypasses(policy: dict, source: str) -> list[dict]:
    return [actor for actor in policy["bypass_actors"]
            if actor["actor_type"] == "OrganizationAdmin" or source == "Repository"]


def actor_key(actor: object) -> tuple | None:
    if not isinstance(actor, dict) or actor.get("bypass_mode") != "always":
        return None
    kind, aid = actor.get("actor_type"), actor.get("actor_id")
    # GitHub ignores OrganizationAdmin actor_id on input and returns null on GET.
    if kind == "OrganizationAdmin" and (aid is None or type(aid) is int and aid == 1):
        return (kind, 1)
    if kind == "RepositoryRole" and type(aid) is int and aid == 5:
        return (kind, 5)
    return None


def bypass_problem(actors: list, desired: list[dict]) -> str:
    keys = [actor_key(actor) for actor in actors]
    expected = {actor_key(actor) for actor in desired}
    if set(keys) - expected or len(keys) != len(set(keys)):
        return "unauthorized or duplicate bypass actor"
    if expected - set(keys):
        return "required administrator break-glass actor missing"
    return ""



class Forbidden(RuntimeError):
    """GitHub answered 403: stop, never retry."""


# --- policy ---------------------------------------------------------------------------


def load_policy(path: Path) -> dict:
    policy = json.loads(Path(path).read_text())
    settings = policy.get("settings")
    if not isinstance(settings, dict) or set(settings) != set(PARAMS):
        raise ValueError(f"settings must carry exactly {sorted(PARAMS)}")
    check_settings(settings, "settings")
    if policy.get("bypass_actors") != [ORG_ADMIN, REPO_ADMIN] or any(
            type(actor["actor_id"]) is not int for actor in policy["bypass_actors"]):
        raise ValueError("bypass_actors must declare exactly OrganizationAdmin and repository Admin (always)")
    if not policy.get("orgs"):
        raise ValueError("orgs is empty")
    gate = policy.get("fast_gate", {})
    if not gate.get("context") or not isinstance(gate.get("integration_id"), int):
        raise ValueError("fast_gate needs a context and an integer integration_id")
    count = policy.get("review", {}).get(REVIEW_KEY)
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ValueError(f"review.{REVIEW_KEY} must be a non-negative integer")
    extra = policy.get("review", {}).get(EXTRA_APPROVAL_KEY)
    if not isinstance(extra, bool):
        raise ValueError(f"review.{EXTRA_APPROVAL_KEY} must be a boolean")
    for key, fields in (("exclude", ("repo", "reason")), ("overrides", ("repo", "ruleset", "settings", "reason")),
                        ("fast_gate_overrides", ("repo", "ruleset", "context", "reason"))):
        for entry in policy.get(key, []):
            missing = [f for f in fields if not entry.get(f)]
            if missing:
                raise ValueError(f"{key} entry {entry.get('repo')!r} lacks {missing}")
    for entry in policy.get("overrides", []):
        check_settings(settings | entry["settings"], f"override {entry['repo']}")
    if policy.get("queue_required_status_checks", {}).get(STRICT_KEY) is not False:
        raise ValueError(f"queue_required_status_checks.{STRICT_KEY} must be false")
    targets = set()
    required = policy.get("required_checks", [])
    if not isinstance(required, list):
        raise ValueError("required_checks must be an array")
    for entry in required:
        if not isinstance(entry, dict) or any(not entry.get(field) for field in
                ("repo", "ruleset", "ruleset_id", "checks", "reason")):
            raise ValueError("required_checks entries need repo, ruleset, ruleset_id, checks and reason")
        if not isinstance(entry["checks"], list) or any(not isinstance(check, dict) for check in entry["checks"]):
            raise ValueError("required_checks.checks must be an array of check objects")
        rid = entry["ruleset_id"]
        if not isinstance(rid, int) or isinstance(rid, bool) or rid <= 0:
            raise ValueError("required_checks.ruleset_id must be a positive integer")
        target = (entry["repo"], rid)
        if target in targets:
            raise ValueError(f"duplicate required_checks target {target}")
        targets.add(target)
        contexts = set()
        for check in entry["checks"]:
            context = check.get("context")
            integration = check.get("integration_id")
            if not isinstance(context, str) or not context.strip() or context != context.strip():
                raise ValueError("required check context must be a non-empty trimmed string")
            if not isinstance(integration, int) or isinstance(integration, bool) or integration <= 0:
                raise ValueError("required check integration_id must be a positive integer")
            if context in contexts:
                raise ValueError(f"duplicate required check context {context}")
            contexts.add(context)
    for key in ("exclude", "overrides", "fast_gate_overrides", "required_checks"):
        for entry in policy.get(key, []):
            aliases = entry.get("repo_aliases", [])
            if (not isinstance(aliases, list) or any(not isinstance(alias, str) or
                    len(alias.split("/")) != 2 or not all(alias.split("/")) for alias in aliases)
                    or len(set(aliases)) != len(aliases) or entry["repo"] in aliases):
                raise ValueError("repo_aliases must be distinct owner/name identities")
    return policy


def check_settings(values: dict, where: str) -> None:
    for key, value in values.items():
        if key not in PARAMS:
            raise ValueError(f"{where}: unknown setting {key}")
        if key in ENUMS:
            if value not in ENUMS[key]:
                raise ValueError(f"{where}.{key} must be one of {sorted(ENUMS[key])}")
        elif not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{where}.{key} must be a non-negative integer")
    if not 1 <= values["min_entries_to_merge"] <= values["max_entries_to_merge"] <= values["max_entries_to_build"] <= 10:
        raise ValueError(f"{where}: require 1 <= minimum merge <= maximum merge <= build concurrency <= 10")
    if not 1 <= values["check_response_timeout_minutes"] <= 120:
        raise ValueError(f"{where}: check response timeout must be 1–120 minutes")



def hands_off_repos(path: Path = HANDS_OFF_POLICY) -> set[str]:
    """Repositories the optimistic-merge policy marks hands-off: never read or written."""
    if not Path(path).exists():
        return set()
    out: set[str] = set()
    for entry in json.loads(Path(path).read_text()).get("exemptions", []):
        if entry.get("class") == "hands-off":
            out.update(entry.get("repos", []))
    return out


def excluded(policy: dict, hands_off: set[str]) -> dict[str, str]:
    out = {r: "hands-off in policy/optimistic-merge.json" for r in hands_off}
    out.update({name: e["reason"] for e in policy.get("exclude", []) for name in repository_names(e)})
    return out


def repository_names(entry: dict) -> set[str]:
    """Explicit pre/post-rename names; never infer identity from a suffix."""
    return {entry["repo"], *entry.get("repo_aliases", [])}


def desired_settings(policy: dict, repo: str, ruleset: str) -> dict:
    out = dict(policy["settings"])
    for entry in policy.get("overrides", []):
        if repo in repository_names(entry) and entry["ruleset"] == ruleset:
            out.update(entry["settings"])
    return out


def expected_gate(policy: dict, repo: str, ruleset: str) -> str:
    for entry in policy.get("fast_gate_overrides", []):
        if repo in repository_names(entry) and entry["ruleset"] == ruleset:
            return entry["context"]
    return policy["fast_gate"]["context"]


def desired_checks(policy: dict, repo: str, rid: int, name: str, context: str | None = None) -> list[dict]:
    for entry in policy.get("required_checks", []):
        if repo in repository_names(entry) and entry["ruleset_id"] == rid:
            if entry["ruleset"] != name:
                raise ValueError(f"{repo} ruleset {rid} name differs from policy")
            return [check for check in entry["checks"] if context is None or check["context"] == context]
    return []


def merge_checks(current: list[dict], desired: list[dict]) -> list[dict]:
    bindings = {check["context"]: check for check in desired}
    out = []
    present = set()
    for check in current:
        context = check["context"]
        if context in bindings and context in present:
            continue
        out.append({**check, **bindings.get(context, {})})
        present.add(context)
    out.extend(dict(check) for check in desired if check["context"] not in present)
    return out


# --- GitHub (the `gh` CLI; the desk login) --------------------------------------------


class Gh:
    def graphql(self, query: str) -> dict:
        result = subprocess.run(["gh", "api", "graphql", "-f", "query=" + query], capture_output=True, text=True, timeout=180)
        if result.returncode != 0:
            raise _failure("graphql", result)
        data = json.loads(result.stdout)
        if data.get("errors"):
            raise RuntimeError("graphql: " + "; ".join(str(e.get("message")) for e in data["errors"][:3]))
        return data["data"]

    def rest(self, path: str, method: str = "GET", body: dict | None = None) -> dict:
        cmd = ["gh", "api", "-X", method, path] + (["--input", "-"] if body is not None else [])
        result = subprocess.run(cmd, input=json.dumps(body) if body is not None else None, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            raise _failure(f"{method} {path}", result)
        return json.loads(result.stdout)


def _failure(what: str, result: subprocess.CompletedProcess) -> Exception:
    text = (result.stderr or result.stdout or "").strip().splitlines()
    first = text[0] if text else "no output"
    if "403" in first or "HTTP 403" in (result.stderr or ""):
        return Forbidden(f"{what}: {first}")
    return RuntimeError(f"{what}: {first}")


QUERY = (
    'query{organization(login:"%s"){repositories(first:100,isArchived:false%s){pageInfo{hasNextPage endCursor} nodes{'
    "name isFork defaultBranchRef{name} rulesets(first:30,includeParents:false){nodes{databaseId name enforcement "
    "target source{__typename} "
    "conditions{refName{include exclude}} rules(first:40){nodes{type parameters{"
    "... on MergeQueueParameters{mergeMethod groupingStrategy maxEntriesToBuild minEntriesToMerge maxEntriesToMerge "
    "minEntriesToMergeWaitMinutes checkResponseTimeoutMinutes} "
    "... on RequiredStatusChecksParameters{strictRequiredStatusChecksPolicy requiredStatusChecks{context integrationId}} "
    "... on PullRequestParameters{requiredApprovingReviewCount}"
    "}}}}}}}}}"
)


def read_org(gh, org: str) -> list[dict]:
    """Every repository ruleset that carries a merge_queue or a pull_request rule, one entry each: the live state.

    `live` is None when the ruleset has no queue; `review` is None when it has no pull_request rule.
    `id` is None when the ruleset belongs to another source than Repository, so it is not written."""
    out: list[dict] = []
    after = ""
    while True:
        data = gh.graphql(QUERY % (org, f',after:"{after}"' if after else ""))["organization"]["repositories"]
        for node in data["nodes"]:
            for rs in node["rulesets"]["nodes"]:
                rules = rs["rules"]["nodes"]
                queue = next((r for r in rules if r["type"] == "MERGE_QUEUE"), None)
                review = next((r for r in rules if r["type"] == "PULL_REQUEST"), None)
                checks = next((r for r in rules if r["type"] == "REQUIRED_STATUS_CHECKS"), None)
                if queue is None and review is None and checks is None:
                    continue
                cparams = (checks or {}).get("parameters") or {}
                # An inherited ruleset (`source` not `Repository`) is not a repository one: REST has no path
                # to write it (`repos/{repo}/rulesets/{id}` writes repository rulesets only), so it is
                # reported, never written.
                repo_ruleset = (rs.get("source") or {}).get("__typename") == "Repository"
                out.append({
                    "repo": f"{org}/{node['name']}",
                    "id": rs["databaseId"] if repo_ruleset else None,
                    "ruleset": rs["name"],
                    "enforcement": rs["enforcement"],
                    "refs": (rs.get("conditions") or {}).get("refName", {}).get("include", []),
                    "live": {k: queue["parameters"][g] for k, g in PARAMS.items()} if queue else None,
                    "review": (review.get("parameters") or {}).get("requiredApprovingReviewCount", 0) if review else None,
                    # require_extra_approval_for_unattributed_changes is not in the GraphQL schema, so it is
                    # filled from the REST ruleset detail (enrich_ruleset_details) before planning.
                    "extra_approval": None,
                    "required": [c["context"] for c in cparams.get("requiredStatusChecks", [])] if checks else None,
                    "required_checks": [{"context": c["context"], "integration_id": c.get("integrationId")}
                                        for c in cparams.get("requiredStatusChecks", [])] if checks else None,
                    "strict": cparams.get("strictRequiredStatusChecksPolicy") if checks else None,
                })
        if not data["pageInfo"]["hasNextPage"]:
            return out
        after = data["pageInfo"]["endCursor"]


# --- plan -----------------------------------------------------------------------------


def extra_approval(ruleset: dict) -> bool | None:
    rule = next((r for r in ruleset["rules"] if r["type"] == "pull_request"), None)
    return bool((rule.get("parameters") or {}).get(EXTRA_APPROVAL_KEY, False)) if rule else None


def enrich_ruleset_details(gh, fleet: list[dict], skip: dict[str, str], only: set[str]) -> None:
    """Read the extra-approval flag and bypass list missing from GraphQL."""
    for item in fleet:
        if item["id"] is None:
            continue
        if item["repo"] in skip or (only and item["repo"] not in only):
            continue
        try:
            detail = gh.rest(f"repos/{item['repo']}/rulesets/{item['id']}")
            item["extra_approval"] = extra_approval(detail)
            item["bypass_actors"] = detail.get("bypass_actors")
        except Forbidden:
            raise
        except (RuntimeError, ValueError, OSError) as exc:
            # a ruleset detail we cannot read is a repository we cannot verify: fail closed, never write
            skip[item["repo"]] = f"ruleset detail unreadable: {exc}"


def plan(fleet: list[dict], policy: dict, skip: dict[str, str], only: set[str] | None = None,
         check_context: str | None = None) -> list[dict]:
    rows = []
    for item in sorted(fleet, key=lambda i: (i["repo"], i["ruleset"])):
        if only and item["repo"] not in only:
            continue
        row = {k: item[k] for k in ("repo", "id", "ruleset", "enforcement", "refs")}
        if item["repo"] in skip:
            row.update(status="EXCLUDED", reason=skip[item["repo"]], changes={})
            rows.append(row)
            continue
        if item["id"] is None:
            # An inherited (organization or enterprise) ruleset has no repository path to write, so it is
            # reported and never converged here.
            row.update(status="INHERITED", reason="organization or enterprise ruleset: read-only here", changes={})
            rows.append(row)
            continue
        if check_context is not None:
            checks = desired_checks(policy, item["repo"], item["id"], item["ruleset"], check_context)
            if not checks:
                continue
            current = item.get("required_checks") or []
            wanted = merge_checks(current, checks)
            changes = {"required_status_checks": [current, wanted]} if current != wanted else {}
            row.update(status="DRIFT" if changes else "OK", changes=changes, notes=[])
            rows.append(row)
            continue
        changes = {}
        if item["live"] is not None:
            want = desired_settings(policy, item["repo"], item["ruleset"])
            changes = {k: [item["live"][k], want[k]] for k in PARAMS if item["live"][k] != want[k]}
        if "bypass_actors" in item:
            actors = item["bypass_actors"]
            desired = desired_bypasses(policy, "Repository")
            if not isinstance(actors, list):
                row.update(status="UNREADABLE", reason="bypass_actors missing, redacted or invalid", changes={})
                rows.append(row)
                continue
            if bypass_problem(actors, desired):
                changes["bypass_actors"] = [actors, desired]
        count = policy["review"][REVIEW_KEY]
        if item["review"] is not None and item["review"] != count:
            changes[REVIEW_KEY] = [item["review"], count]
        extra = policy["review"][EXTRA_APPROVAL_KEY]
        if item.get("extra_approval") is not None and item["extra_approval"] != extra:
            changes[EXTRA_APPROVAL_KEY] = [item["extra_approval"], extra]
        checks = desired_checks(policy, item["repo"], item["id"], item["ruleset"])
        current = item.get("required_checks") or []
        wanted = merge_checks(current, checks)
        prune_empty_checks = item["live"] is not None and item["required"] == [] and not checks
        if prune_empty_checks:
            changes["empty_required_status_checks"] = [[], None]
        elif checks and wanted != current:
            changes["required_status_checks"] = [current, wanted]
        if item["live"] is not None and item["required"] is not None and not prune_empty_checks:
            strict = policy["queue_required_status_checks"][STRICT_KEY]
            if item["strict"] is not strict:
                changes[STRICT_KEY] = [item["strict"], strict]
        if item["live"] is None:
            row.update(status="DRIFT" if changes else "OK", changes=changes, notes=[])
            rows.append(row)
            continue
        gate = expected_gate(policy, item["repo"], item["ruleset"])
        notes = []
        if item["required"] is None:
            notes.append(f"no required_status_checks rule: fast gate {gate} is not required")
        elif gate not in item["required"]:
            notes.append(f"fast gate {gate} is not a required check (required: {', '.join(item['required']) or 'none'})")
        elif len(item["required"]) > 1:
            notes.append("also required: " + ", ".join(c for c in item["required"] if c != gate))
        row.update(status="DRIFT" if changes else "OK", changes=changes, notes=notes)
        rows.append(row)
    found = {(item["repo"], item["id"]) for item in fleet}
    for target in policy.get("required_checks", []):
        if check_context is not None and not any(check["context"] == check_context for check in target["checks"]):
            continue
        names = repository_names(target)
        if names & skip.keys() or (only and not names & only):
            continue
        if not any((name, target["ruleset_id"]) in found for name in names):
            rows.append({"repo": target["repo"], "id": target["ruleset_id"],
                         "ruleset": target["ruleset"], "enforcement": None, "refs": [],
                         "status": "MISSING", "changes": {},
                         "notes": ["declared required-check ruleset was not found; no apply is allowed"]})
    return rows


def render(rows: list[dict], skipped_orgs: list[str] | None = None) -> str:
    lines = []
    for r in rows:
        head = f"{r['status']:<8} {r['repo']} / {r['ruleset']} (#{r['id']}, {','.join(r['refs'])})"
        lines.append(head)
        if r["status"] == "EXCLUDED":
            lines.append(f"           excluded: {r['reason']}")
        elif r["status"] == "UNREADABLE":
            lines.append(f"           unreadable: {r['reason']}")
        elif r["status"] == "INHERITED":
            lines.append(f"           not managed: {r['reason']}")
        for key, (old, new) in r["changes"].items():
            lines.append(f"           {key}: {old} -> {new}")
        for note in r.get("notes", []):
            lines.append(f"           note: {note}")
    count = lambda s: sum(1 for r in rows if r["status"] == s)
    lines.append(f"rulesets {len(rows)}: drift {count('DRIFT')}, missing {count('MISSING')}, ok {count('OK')}, "
                 f"excluded {count('EXCLUDED')}, inherited {count('INHERITED')}, unreadable {count('UNREADABLE')}")
    return "\n".join(lines)


# --- write ----------------------------------------------------------------------------


def put_body(ruleset: dict) -> dict:
    if not isinstance(ruleset.get("bypass_actors"), list):
        raise ValueError("refusing ruleset PUT: bypass_actors missing, redacted or invalid")
    return {k: ruleset[k] for k in PUT_KEYS if k in ruleset}


def with_queue(ruleset: dict, settings: dict) -> dict:
    body = put_body(ruleset)
    body["rules"] = [{**rule, "parameters": {**rule.get("parameters", {}), **settings}}
                     if rule["type"] == "merge_queue" else rule for rule in body["rules"]]
    return body


def with_checks_only(ruleset: dict, checks: list[dict]) -> dict:
    """Change only the selected binding in one existing required-check rule."""
    body = put_body(ruleset)
    existing = [rule for rule in body["rules"] if rule["type"] == "required_status_checks"]
    if len(existing) != 1 or not checks:
        raise ValueError("check-only adoption requires one existing required-check rule and a declared check")
    body["rules"] = [{**rule, "parameters": {**rule["parameters"], "required_status_checks":
        merge_checks(rule["parameters"]["required_status_checks"], checks)}}
        if rule["type"] == "required_status_checks" else rule for rule in body["rules"]]
    return body


def with_rules(ruleset: dict, settings: dict, review_count: int, extra_approval: bool, checks: list[dict],
               strict: bool | None = None) -> dict:
    body = put_body(ruleset)
    rules = []
    has_checks = False
    for rule in body["rules"]:
        if rule["type"] == "merge_queue":
            rule = {**rule, "parameters": {**rule["parameters"], **settings}}
        elif rule["type"] == "pull_request":
            rule = {**rule, "parameters": {**rule.get("parameters", {}), REVIEW_KEY: review_count,
                                           EXTRA_APPROVAL_KEY: extra_approval}}
        elif rule["type"] == "required_status_checks":
            has_checks = True
            params = rule.get("parameters") or {}
            merged = merge_checks(params.get("required_status_checks", []), checks)
            if not merged and any(other["type"] != "required_status_checks" for other in body["rules"]):
                continue
            if strict is not None:
                params = {**params, STRICT_KEY: strict}
            rule = {**rule, "parameters": {**params, "required_status_checks": merged}}
        rules.append(rule)
    if checks and not has_checks:
        rules.append({"type": "required_status_checks", "parameters": {
            STRICT_KEY: strict if strict is not None else True,
            "do_not_enforce_on_create": False,
            "required_status_checks": [dict(check) for check in checks]}})
    body["rules"] = rules
    return body


def queue_params(ruleset: dict) -> dict | None:
    rule = next((r for r in ruleset["rules"] if r["type"] == "merge_queue"), None)
    return {k: rule["parameters"][k] for k in PARAMS} if rule else None


def review_count(ruleset: dict) -> int | None:
    rule = next((r for r in ruleset["rules"] if r["type"] == "pull_request"), None)
    return (rule.get("parameters") or {}).get(REVIEW_KEY, 0) if rule else None


def managed(ruleset: dict) -> tuple:
    """Queue parameters, review count, extra-approval flag, and exact required-check App bindings and strict flag."""
    rule = next((r for r in ruleset["rules"] if r["type"] == "required_status_checks"), None)
    checks = (rule.get("parameters") or {}).get("required_status_checks", []) if rule else None
    bindings = None if checks is None else tuple(sorted(
        ((check["context"], check.get("integration_id") or None) for check in checks),
        key=lambda pair: (pair[0], pair[1] or 0)))
    strict = (rule.get("parameters") or {}).get(STRICT_KEY) if rule else None
    return queue_params(ruleset), review_count(ruleset), extra_approval(ruleset), bindings, strict


def backup_path(backup_dir: Path, row: dict) -> Path:
    return backup_dir / f"{row['repo'].replace('/', '__')}__{row['id']}.json"


def apply(gh, rows: list[dict], policy: dict, backup_dir: Path, pause: float | None = None,
          check_context: str | None = None) -> list[dict]:
    """Write every DRIFT row; the pre-change ruleset is saved first and the write is read back."""
    drifted = [r for r in rows if r["status"] == "DRIFT"]
    taken = [backup_path(backup_dir, r).name for r in drifted if backup_path(backup_dir, r).exists()]
    if taken:
        # The first backup is the true "before"; a second apply must not replace it with a half-changed ruleset.
        raise ValueError(f"{backup_dir} already holds a backup for {', '.join(taken)}: use a new --backup-dir")

    missing = [row for row in rows if row["status"] in ("MISSING", "UNREADABLE")]
    if missing:
        return [{"repo": row["repo"], "id": row["id"], "ruleset": row["ruleset"],
                 "result": "FAILED: missing or unreadable ruleset; no writes performed"}
                for row in missing]
    backup_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for row in drifted:
        path = f"repos/{row['repo']}/rulesets/{row['id']}"
        outcome = {"repo": row["repo"], "id": row["id"], "ruleset": row["ruleset"]}
        try:
            before = gh.rest(path)
            settings = desired_settings(policy, row["repo"], row["ruleset"])
            count = policy["review"][REVIEW_KEY]
            extra = policy["review"][EXTRA_APPROVAL_KEY]
            checks = desired_checks(policy, row["repo"], row["id"], before["name"], check_context)
            strict = policy["queue_required_status_checks"][STRICT_KEY] if queue_params(before) is not None else None
            body = (with_checks_only(before, checks) if check_context is not None else
                    with_rules(before, settings, count, extra, checks, strict))
            # Narrow adoption verifies all fields, not just the usual managed subset.
            projection = put_body if check_context is not None else managed
            desired = desired_bypasses(policy, "Repository")
            if check_context is None and bypass_problem(body["bypass_actors"], desired):
                body["bypass_actors"] = desired
            want = projection(body)

            def matches(detail):
                actors = detail.get("bypass_actors")
                return (isinstance(actors, list) and projection(detail) == want
                        and (check_context is not None or not bypass_problem(actors, desired)))
            # A backup marks a possible PUT attempt, not a rejected plan. Complete
            # local validation first so a no-write refusal leaves the directory reusable.
            backup_path(backup_dir, row).write_text(json.dumps(before, indent=2) + "\n")
            after = gh.rest(path, "PUT", body)
            if not matches(after):
                after = gh.rest(path)
            if not matches(after):
                outcome["result"] = "FAILED: read back differs"
            else:
                outcome["result"] = "APPLIED"
        except Forbidden as exc:
            outcome["result"] = f"STOPPED: {exc}"
            results.append(outcome)
            break
        except Exception as exc:  # one repository's failure does not hide the others
            outcome["result"] = f"FAILED: {exc}"
        results.append(outcome)
        time.sleep(WRITE_PAUSE_SECONDS if pause is None else pause)
    return results


def rollback(gh, backup_dir: Path, pause: float | None = None) -> list[dict]:
    results = []
    for file in sorted(Path(backup_dir).glob("*.json")):
        saved = json.loads(file.read_text())
        repo = file.name.rsplit("__", 1)[0].replace("__", "/")
        path = f"repos/{repo}/rulesets/{saved['id']}"
        outcome = {"repo": repo, "id": saved["id"], "ruleset": saved["name"]}
        try:
            # Only the queue parameters go back, onto the ruleset as it is now: any other edit made since --apply stays.
            current = gh.rest(path)
            if queue_params(saved) is not None and not any(r["type"] == "merge_queue" for r in current["rules"]):
                raise RuntimeError("the ruleset no longer has a merge_queue rule")
            body = with_queue(current, queue_params(saved)) if queue_params(saved) is not None else put_body(current)
            after = gh.rest(path, "PUT", body)
            ok = managed(after) == managed(body) and after.get("bypass_actors") == current["bypass_actors"]
            outcome["result"] = "RESTORED" if ok else "FAILED: read back differs"
        except Forbidden as exc:
            outcome["result"] = f"STOPPED: {exc}"
            results.append(outcome)
            break
        except Exception as exc:
            outcome["result"] = f"FAILED: {exc}"
        results.append(outcome)
        time.sleep(WRITE_PAUSE_SECONDS if pause is None else pause)
    return results


# --- bypass audit ---------------------------------------------------------------------


def audit_bypass_actors(scope: str, ruleset: dict, desired: list[dict]) -> dict:
    """Audit one REST ruleset detail for bypass_actors; fail closed when unreadable."""
    row = {
        "scope": scope,
        "id": ruleset.get("id"),
        "ruleset": ruleset.get("name"),
        "source_type": ruleset.get("source_type"),
        "enforcement": ruleset.get("enforcement"),
    }
    if "bypass_actors" not in ruleset or ruleset["bypass_actors"] is None:
        row.update(status="UNREADABLE", bypass_actors=None,
                   reason="bypass_actors missing or redacted; token lacks ruleset-editor visibility")
        return row
    actors = ruleset["bypass_actors"]
    if not isinstance(actors, list):
        row.update(status="UNREADABLE", bypass_actors=None,
                   reason=f"unexpected bypass_actors type: {type(actors).__name__}")
        return row
    problem = bypass_problem(actors, desired)
    row.update(status="VIOLATION" if problem else "OK", bypass_actors=actors, reason=problem)
    return row


def audit_bypasses(gh, fleet: list[dict], skip: dict[str, str], only: set[str], policy: dict,
                   enterprises: list[str] | None = None, orgs: list[str] | None = None) -> list[dict]:
    """Read repository, organization and enterprise details without writing."""
    rows: list[dict] = []

    def inspect_detail(scope: str, path: str, rid: int | None, name: str | None, source_type: str | None) -> None:
        try:
            detail = gh.rest(path)
        except Forbidden:
            raise
        except (RuntimeError, ValueError, OSError) as exc:
            rows.append({
                "scope": scope, "id": rid, "ruleset": name, "source_type": source_type,
                "enforcement": None, "status": "UNREADABLE", "bypass_actors": None,
                "reason": f"ruleset detail unreadable: {exc}",
            })
            return
        rows.append(audit_bypass_actors(scope, detail, desired_bypasses(policy, source_type)))

    for ent in enterprises or []:
        listing = gh.rest(f"enterprises/{ent}/rulesets")
        for rs in listing:
            if rs.get("source_type") not in (None, "Enterprise"):
                continue
            inspect_detail(f"enterprise:{ent}", f"enterprises/{ent}/rulesets/{rs['id']}",
                           rs.get("id"), rs.get("name"), rs.get("source_type") or "Enterprise")

    for org in orgs or []:
        listing = gh.rest(f"orgs/{org}/rulesets")
        for rs in listing:
            if rs.get("source_type") != "Organization":
                continue
            inspect_detail(f"org:{org}", f"orgs/{org}/rulesets/{rs['id']}",
                           rs.get("id"), rs.get("name"), "Organization")

    for item in sorted(fleet, key=lambda i: (i["repo"], i["ruleset"])):
        if item["id"] is None or item["repo"] in skip or (only and item["repo"] not in only):
            continue
        inspect_detail(item["repo"], f"repos/{item['repo']}/rulesets/{item['id']}",
                       item["id"], item["ruleset"], "Repository")

    return rows


def _format_bypass_actor(actor: object) -> str:
    if not isinstance(actor, dict):
        return repr(actor)
    aid = actor.get("actor_id")
    suffix = "" if aid is None else f" {aid}"
    return f"{actor.get('actor_type')}{suffix} ({actor.get('bypass_mode') or 'always'})"


def render_bypass_audit(rows: list[dict]) -> str:
    lines = []
    for r in rows:
        lines.append(f"{r['status']:<10} {r['scope']} / {r['ruleset']} (#{r['id']})")
        if r["status"] == "VIOLATION":
            actors = ", ".join(_format_bypass_actor(a) for a in (r.get("bypass_actors") or []))
            lines.append(f"             {r['reason']}; bypass_actors: {actors or '[]'}")
        elif r["status"] == "UNREADABLE":
            lines.append(f"             unreadable: {r['reason']}")
    count = lambda s: sum(1 for r in rows if r["status"] == s)
    lines.append(f"audited {len(rows)}: ok {count('OK')}, violation {count('VIOLATION')}, unreadable {count('UNREADABLE')}")
    return "\n".join(lines)


# --- main -----------------------------------------------------------------------------


def main(argv: list[str] | None = None, gh=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--policy", default=str(DEFAULT_POLICY))
    ap.add_argument("--repo", action="append", default=[], help="limit to ORG/NAME (repeatable)")
    ap.add_argument("--only-check", help="adopt only this declared check; requires exactly one --repo; preserves all other fields")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the diff, write nothing (the default)")
    mode.add_argument("--apply", action="store_true", help="write the drifted rulesets")
    mode.add_argument("--rollback", metavar="DIR", help="put the merge_queue parameters saved in DIR by --apply back")
    mode.add_argument("--audit-bypasses", action="store_true",
                      help="audit exact administrator break-glass actors via REST")
    ap.add_argument("--enterprise", action="append", default=[], help="enterprise slug to include in --audit-bypasses (repeatable)")
    ap.add_argument("--org", action="append", default=[], help="limit repository discovery and include organization scope in bypass audit (repeatable)")
    ap.add_argument("--backup-dir", help="where --apply saves each ruleset before writing it (required with --apply)")
    ap.add_argument("--check", action="store_true", help="exit 1 when any ruleset drifts")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.only_check is not None and (len(args.repo) != 1 or args.rollback or args.audit_bypasses):
        ap.error("--only-check requires exactly one --repo and cannot be used with --rollback or --audit-bypasses")
    gh = gh or Gh()
    try:
        if args.rollback:
            results = rollback(gh, Path(args.rollback))
            print(json.dumps(results, indent=2) if args.json else "\n".join(f"{r['result']:<9} {r['repo']} / {r['ruleset']} (#{r['id']})" for r in results))
            return 1 if any(not r["result"].startswith("RESTORED") for r in results) or not results else 0
        policy = load_policy(Path(args.policy))
        if args.only_check is not None and not any(args.repo[0] in repository_names(entry) and
                any(check["context"] == args.only_check for check in entry["checks"])
                for entry in policy.get("required_checks", [])):
            raise ValueError("--only-check must name a declared check for the selected repository")
        skip = excluded(policy, hands_off_repos())
        fleet = [item for org in (args.org or policy["orgs"]) for item in read_org(gh, org)]
        only = set(args.repo)
        for repo in sorted({item["repo"] for item in fleet}):
            if repo in skip or (only and repo not in only):
                continue
            try:
                properties = gh.rest(f"repos/{repo}/properties/values")
                if any(p.get("property_name") == "sylphx_delivery" and p.get("value") == "delivered"
                       for p in properties):
                    skip[repo] = "sylphx_delivery=delivered"
            except Forbidden:
                raise
            except (RuntimeError, ValueError, OSError) as exc:
                skip[repo] = f"delivery properties unreadable: {exc}"
        if args.audit_bypasses:
            audit_rows = audit_bypasses(gh, fleet, skip, only, policy, args.enterprise, args.org)
            print(json.dumps(audit_rows, indent=2) if args.json else render_bypass_audit(audit_rows))
            return 1 if not audit_rows or any(r["status"] != "OK" for r in audit_rows) else 0
        if args.only_check is None:
            enrich_ruleset_details(gh, fleet, skip, only)
        if args.org:
            policy = {**policy, "required_checks": [entry for entry in policy.get("required_checks", [])
                      if any(repo.split("/", 1)[0] in args.org for repo in repository_names(entry))]}
        rows = plan(fleet, policy, skip, only or None, args.only_check)
        if args.apply:
            if not args.backup_dir:
                ap.error("--apply needs --backup-dir")
            results = apply(gh, rows, policy, Path(args.backup_dir), check_context=args.only_check)
            print(json.dumps({"plan": rows, "results": results}, indent=2) if args.json else render(rows) + "\n" + "\n".join(
                f"{r['result']:<9} {r['repo']} / {r['ruleset']} (#{r['id']})" for r in results))
            return 1 if any(not r["result"].startswith("APPLIED") for r in results) else 0
        print(json.dumps(rows, indent=2) if args.json else render(rows))
        return 1 if args.check and any(r["status"] in ("DRIFT", "MISSING", "UNREADABLE") for r in rows) else 0
    except Forbidden as exc:
        print(f"stopped at the first 403: {exc}", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
