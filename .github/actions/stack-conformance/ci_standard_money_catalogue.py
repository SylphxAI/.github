"""Strict YAML validator for [ci] money_catalogue_workflows.

Preserves OIDC workflow-path pins registered in kernel/access/tenant-manifest.toml
(`money-catalogue.yml`) without permitting arbitrary unguarded write workflows.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import yaml

_IP_PATH = Path(__file__).with_name("ci_standard_image_publish.py")
_ip_spec = importlib.util.spec_from_file_location("ci_std_ip_for_mc", _IP_PATH)
_IP = importlib.util.module_from_spec(_ip_spec)
_ip_spec.loader.exec_module(_IP)

RULE_WORKFLOW = _IP.RULE_WORKFLOW
_row = _IP._row


def _split_top_and(expr: object) -> list[str]:
    """Split a GHA expression on top-level `&&`; fail closed on top-level `||`."""
    if not isinstance(expr, str):
        return []
    s = expr.strip()
    if s.startswith("${{") and s.endswith("}}"):
        s = s[3:-2].strip()
    if not s:
        return []
    terms: list[str] = []
    start = depth = 0
    in_sq = False
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if in_sq:
            if ch == "'":
                if i + 1 < n and s[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
            i += 1
            continue
        if ch == "'":
            in_sq = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return []
        elif depth == 0 and s[i:i + 2] == "||":
            return []
        elif depth == 0 and s[i:i + 2] == "&&":
            part = s[start:i].strip()
            if not part:
                return []
            terms.append(part)
            i += 2
            start = i
            continue
        i += 1
    if in_sq or depth != 0:
        return []
    tail = s[start:].strip()
    return [*terms, tail] if tail else []


def _norm_term(term: str) -> str:
    return " ".join(term.strip().split())


def _is_ref_guard(terms: list[str], allowed_refs: set[str]) -> bool:
    for t in terms:
        m = re.fullmatch(r"github\.ref\s*==\s*'([^']+)'", _norm_term(t))
        if m and m.group(1) in allowed_refs:
            return True
    return False


def _is_dispatch_guard(terms: list[str]) -> bool:
    return any(re.fullmatch(r"github\.event_name\s*==\s*'workflow_dispatch'", _norm_term(t)) for t in terms)


def _excludes_pr(terms: list[str]) -> bool:
    return any(re.fullmatch(r"github\.event_name\s*!=\s*'pull_request'", _norm_term(t)) for t in terms)


def _is_allowed_perm_subset(perms: object, allowed_exact: dict[str, str]) -> bool:
    if not isinstance(perms, dict):
        return False
    for k, v in perms.items():
        if not isinstance(k, str) or not isinstance(v, str):
            return False
        if v in _IP._ALLOWED_TOP_PERM_VALS:
            continue
        if allowed_exact.get(k) != v:
            return False
    return True


def _valid_push(push_cfg: object, allowed_branches: set[str]) -> bool:
    if not isinstance(push_cfg, dict) or not (set(push_cfg) <= {"branches", "paths", "paths-ignore"}):
        return False
    branches = push_cfg.get("branches")
    return (
        isinstance(branches, list)
        and bool(branches)
        and all(isinstance(b, str) and b in allowed_branches for b in branches)
    )


def validate_money_catalogue_names(ci_cfg: dict, policy: dict) -> tuple[list[str], list[dict]]:
    pol = policy.get("money_catalogue_policy", {})
    key = pol.get("manifest_key", "money_catalogue_workflows")
    raw = ci_cfg.get(key)
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [_row("sylphx.toml", f"[ci] {key} must be a list of workflow filenames.")]
    pats = [re.compile(p) for p in pol.get("allowed_name_patterns", [r"^money-catalogue\.yml$"])]
    valid: list[str] = []
    seen: set[str] = set()
    errors: list[dict] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            errors.append(_row("sylphx.toml", f"[ci] {key} entry {item!r} must be a non-empty trimmed filename."))
            continue
        if "/" in item or "\\" in item or ".." in item or not any(p.fullmatch(item) for p in pats):
            errors.append(_row("sylphx.toml", f"Money catalogue workflow {item!r} violates allowed filename pattern (money-catalogue.yml)."))
            continue
        if item in seen:
            errors.append(_row("sylphx.toml", f"Duplicate entry '{item}' in [ci] {key}."))
            continue
        seen.add(item)
        valid.append(item)
    return valid, errors


def check_money_catalogue_workflow(path: str, text: str, policy: dict) -> list[dict]:
    pol = policy.get("money_catalogue_policy", {})
    allowed_trigs = set(pol.get("allowed_triggers", ["push", "pull_request", "workflow_dispatch"]))
    allowed_branches = set(pol.get("allowed_branches", ["main", "master"]))
    allowed_refs = {f"refs/heads/{b}" for b in allowed_branches}
    allowed_perms = dict(pol.get("allowed_top_permissions", {"contents": "read", "id-token": "write"}))
    apply_re = re.compile(pol.get("apply_script_pattern", r"(?:^|\s)(?:bash\s+)?scripts/money-catalogue-apply\.sh(?:\s|$)"))
    access_re = re.compile(pol.get("access_name_pattern", r"^[a-z0-9][a-z0-9-]*-money-catalogue-(?:staging|preview|production)$"))

    try:
        doc = yaml.load(text, Loader=_IP._StrictSafeLoader)
    except yaml.YAMLError as exc:
        return [_row(path, f"Invalid or disallowed YAML in {path}: {exc}")]
    if not isinstance(doc, dict):
        return [_row(path, f"{path} must be a YAML mapping.")]

    hits: list[dict] = []
    for bad_top in sorted(_IP._ALLOWED_TOP_KEYS_NO_WRITE & set(doc)):
        hits.append(_row(path, f"{path} top-level '{bad_top}' is forbidden in money_catalogue_workflows."))
    if "permissions" not in doc:
        hits.append(_row(path, f"{path} must explicitly declare top-level 'permissions'."))
        top_perms: dict[str, str] = {}
    else:
        raw_tp = doc["permissions"]
        if not _is_allowed_perm_subset(raw_tp, allowed_perms):
            hits.append(_row(path, f"{path} top-level permissions must be a subset of {allowed_perms} or read/none (got {raw_tp!r})."))
            top_perms = {}
        else:
            top_perms = raw_tp

    on_map, trig_errs = _IP._extract_triggers(doc, path)
    hits.extend(trig_errs)
    for ev in sorted(on_map):
        if ev not in allowed_trigs:
            hits.append(_row(path, f"{path} trigger '{ev}' is forbidden in money_catalogue_workflows (allowed: {', '.join(sorted(allowed_trigs))})."))
    if "push" in on_map and not _valid_push(on_map["push"], allowed_branches):
        hits.append(_row(path, f"{path} 'push' trigger must restrict branches to {sorted(allowed_branches)} (no bare/wildcard push)."))
    has_pr = "pull_request" in on_map

    if "concurrency" in doc:
        conc = doc["concurrency"]
        if not isinstance(conc, dict) or ("cancel-in-progress" in conc and conc["cancel-in-progress"] is not False):
            hits.append(_row(path, f"{path} concurrency must be a mapping with cancel-in-progress: false (or omitted)."))

    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, dict) or not raw_jobs:
        return hits + [_row(path, f"{path} must declare a non-empty top-level 'jobs' mapping.")]

    saw_apply = False
    for jid, job in raw_jobs.items():
        if not isinstance(jid, str) or not isinstance(job, dict):
            hits.append(_row(path, f"Job {jid!r} must be a YAML mapping."))
            continue
        if "uses" in job or "secrets" in job:
            hits.append(_row(path, f"Job '{jid}' must not use reusable 'uses:' or 'secrets:' in money_catalogue_workflows."))
        if (coe := job.get("continue-on-error")) is not None and str(coe).strip().lower() != "false":
            hits.append(_row(path, f"Job '{jid}' must not set continue-on-error ({coe!r})."))
        if "-merge" in json.dumps(job.get("runs-on", ""), default=str).lower():
            hits.append(_row(path, f"Job '{jid}' uses retired '-merge' alias; use canonical sylphx-linux-large."))
        eff_perms = top_perms
        if "permissions" in job:
            jperms = job["permissions"]
            if not _is_allowed_perm_subset(jperms, allowed_perms):
                hits.append(_row(path, f"Job '{jid}' permissions must be a subset of {allowed_perms} or read/none (got {jperms!r})."))
                eff_perms = {}
            else:
                eff_perms = jperms
        has_oidc = eff_perms.get("id-token") == "write"
        terms = _split_top_and(job.get("if"))
        job_falsy = "if" in job and _IP._is_literal_falsy(job["if"])
        if has_oidc and not job_falsy:
            if not (_is_ref_guard(terms, allowed_refs) or _is_dispatch_guard(terms)):
                hits.append(_row(path, f"OIDC job '{jid}' must guard if: with github.ref == 'refs/heads/main'|'master' (or workflow_dispatch) at top-level &&."))
            if has_pr and not (_excludes_pr(terms) or _is_dispatch_guard(terms)):
                hits.append(_row(path, f"OIDC job '{jid}' must include github.event_name != 'pull_request' or == 'workflow_dispatch' when pull_request trigger is enabled."))

        steps = job.get("steps")
        if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
            hits.append(_row(path, f"Job '{jid}' must declare a non-empty list of step mappings."))
            continue
        has_apply_step = has_active_apply = False
        for idx, step in enumerate(steps, 1):
            if (scoe := step.get("continue-on-error")) is not None and str(scoe).strip().lower() != "false":
                hits.append(_row(path, f"Job '{jid}' step #{idx} must not set continue-on-error ({scoe!r})."))
            run_cmd = step.get("run")
            if isinstance(run_cmd, str) and apply_re.search(run_cmd):
                has_apply_step = True
                if "if" in step and _IP._is_literal_falsy(step["if"]):
                    hits.append(_row(path, f"Job '{jid}' apply step #{idx} has falsy if: guard ({step['if']!r})."))
                else:
                    has_active_apply = True
        if has_apply_step:
            if job_falsy:
                hits.append(_row(path, f"Money catalogue apply job '{jid}' has falsy if: guard ({job['if']!r})."))
            if not has_oidc:
                hits.append(_row(path, f"Money catalogue apply job '{jid}' must hold id-token: write permissions."))
            if not _is_ref_guard(terms, allowed_refs):
                hits.append(_row(path, f"Money catalogue apply job '{jid}' must guard if: with github.ref == 'refs/heads/main'|'master' at top-level &&."))
            env = job.get("env")
            access_name = env.get("ACCESS_NAME") if isinstance(env, dict) else None
            if not isinstance(access_name, str) or not access_re.fullmatch(access_name):
                hits.append(_row(path, f"Money catalogue apply job '{jid}' must set env.ACCESS_NAME matching '*-money-catalogue-(staging|preview|production)'."))
            elif has_active_apply and has_oidc and not job_falsy:
                saw_apply = True

    if not saw_apply:
        hits.append(_row(path, f"{path} must invoke scripts/money-catalogue-apply.sh in at least one active protected OIDC job."))
    return hits
