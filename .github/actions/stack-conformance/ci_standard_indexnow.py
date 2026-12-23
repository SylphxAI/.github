"""Strict positive-allowlist YAML 1.2 validator for [ci] indexnow_workflows.

Validates `.github/workflows/indexnow.yml` delegating strictly to the shared
reusable `SylphxAI/.github/.github/workflows/indexnow.yml@main` (or pinned 40-hex SHA).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import yaml

_HERE = Path(__file__).resolve().parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_IP = _load("ci_std_ip_for_ix", "ci_standard_image_publish.py")
_MC = _load("ci_std_mc_for_ix", "ci_standard_money_catalogue.py")

_row = _IP._row

_REQUIRED_POLICY_KEYS = (
    "allowed_name_patterns",
    "uses_pattern",
    "allowed_triggers",
    "allowed_branches",
    "allowed_top_keys",
    "allowed_top_permissions",
    "allowed_job_keys",
    "allowed_job_permissions",
)
_STATIC_NAME_RE = re.compile(r"^[A-Za-z0-9._:/ -]+$")
_STATIC_GROUP_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
_ALLOWED_SHA_INPUT_KEYS = frozenset({"description", "required", "type"})


def _policy_or_error(policy: dict, path: str) -> tuple[dict | None, list[dict]]:
    pol = policy.get("indexnow_policy")
    if not isinstance(pol, dict) or not pol:
        return None, [_row(path, "Policy is missing required 'indexnow_policy' configuration (fail closed).")]
    for key in _REQUIRED_POLICY_KEYS:
        if not pol.get(key):
            return None, [_row(path, f"Policy indexnow_policy is missing required '{key}' (fail closed).")]
    return pol, []


def validate_indexnow_names(ci_cfg: dict, policy: dict) -> tuple[list[str], list[dict]]:
    pol = policy.get("indexnow_policy")
    if not isinstance(pol, dict) or not pol:
        if "indexnow_workflows" in ci_cfg:
            return [], [_row("sylphx.toml", "Policy is missing required 'indexnow_policy' configuration (fail closed).")]
        return [], []
    key = pol.get("manifest_key", "indexnow_workflows")
    raw = ci_cfg.get(key)
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [_row("sylphx.toml", f"[ci] {key} must be a list of workflow filenames.")]
    raw_pats = pol.get("allowed_name_patterns")
    if not isinstance(raw_pats, list) or not raw_pats:
        return [], [_row("sylphx.toml", "Policy indexnow_policy is missing 'allowed_name_patterns' (fail closed).")]
    pats = [re.compile(p) for p in raw_pats]
    valid, seen, errors = [], set(), []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            errors.append(_row("sylphx.toml", f"[ci] {key} entry {item!r} must be a non-empty trimmed filename."))
        elif "/" in item or "\\" in item or ".." in item or not any(p.fullmatch(item) for p in pats):
            errors.append(_row("sylphx.toml", f"IndexNow workflow {item!r} violates allowed filename pattern (indexnow.yml)."))
        elif item in seen:
            errors.append(_row("sylphx.toml", f"Duplicate entry '{item}' in [ci] {key}."))
        else:
            seen.add(item)
            valid.append(item)
    return valid, errors


def _expected_sha_with(has_check_run: bool, has_dispatch: bool) -> str:
    if has_check_run and has_dispatch:
        return "${{ github.event.check_run.head_sha || inputs.sha }}"
    if has_check_run:
        return "${{ github.event.check_run.head_sha }}"
    return "${{ inputs.sha }}"


def _check_concurrency(conc: object, path: str) -> list[dict]:
    if not isinstance(conc, dict) or set(conc) != {"group", "cancel-in-progress"}:
        return [_row(path, f"{path} concurrency must be a mapping with strictly 'group' and 'cancel-in-progress: false'.")]
    hits: list[dict] = []
    grp = conc["group"]
    if not isinstance(grp, str) or not _STATIC_GROUP_RE.fullmatch(grp):
        hits.append(_row(path, f"{path} concurrency.group must be a static literal matching {_STATIC_GROUP_RE.pattern!r} (got {grp!r})."))
    if conc["cancel-in-progress"] is not False:
        hits.append(_row(path, f"{path} concurrency must set cancel-in-progress: false (got {conc['cancel-in-progress']!r})."))
    return hits


# Job-level locking is only effective if unrelated checks fail the caller's
# condition before GitHub schedules the reusable workflow.
def _production_filter(terms, dispatch):
    if dispatch:
        terms = [_MC._norm_term(term) for term in terms]
        prefix = "(github.event_name == 'workflow_dispatch' || ("
        branches = [term[len(prefix):-2] for term in terms if term.startswith(prefix) and term.endswith("))")]
        if len(branches) != 1:
            return False
        terms = _MC._split_top_and(branches[0])
    return (
        "github.event_name == 'check_run'" in terms
        and "github.event.check_run.conclusion == 'success'" in terms
        and ("github.event.check_run.app.id == 1299545" in terms
             or "github.event.check_run.app.slug == 'sylphx-ai'" in terms)
        and (("startsWith(github.event.check_run.name, 'sylphx/deploy (')" in terms
              and "contains(github.event.check_run.name, '/Production · ')" in terms)
             or any(re.fullmatch(r"startsWith\(github\.event\.check_run\.name, 'sylphx/deploy \([a-z0-9-]+/Production · '\)", t)
                    for t in terms))
    )


def check_indexnow_workflow(path: str, text: str, policy: dict) -> list[dict]:
    pol, pol_errs = _policy_or_error(policy, path)
    if pol is None:
        return pol_errs
    allowed_top = set(pol["allowed_top_keys"])
    allowed_top_perms = dict(pol["allowed_top_permissions"])
    allowed_trigs = set(pol["allowed_triggers"])
    allowed_refs = {f"refs/heads/{b}" for b in pol["allowed_branches"]}
    allowed_job_keys = set(pol["allowed_job_keys"])
    allowed_job_perms = dict(pol["allowed_job_permissions"])
    uses_re = re.compile(pol["uses_pattern"])

    try:
        doc = yaml.load(text, Loader=_MC._StrictYaml12Loader)
    except yaml.YAMLError as exc:
        return [_row(path, f"Invalid or disallowed YAML in {path}: {exc}")]
    if not isinstance(doc, dict):
        return [_row(path, f"{path} must be a YAML mapping.")]

    hits: list[dict] = []
    if extra_top := sorted(set(doc) - allowed_top, key=str):
        hits.append(_row(path, f"{path} has disallowed top-level key(s): {', '.join(map(str, extra_top))}."))
    if "name" in doc:
        nm = doc["name"]
        if not isinstance(nm, str) or not _STATIC_NAME_RE.fullmatch(nm):
            hits.append(_row(path, f"{path} top-level 'name' must be a static literal (got {nm!r})."))
    if doc.get("permissions") != allowed_top_perms:
        hits.append(_row(path, f"{path} top-level permissions must be strictly {allowed_top_perms} (got {doc.get('permissions')!r})."))
    on_map, trig_errs = _IP._extract_triggers(doc, path)
    hits.extend(trig_errs)
    if not on_map:
        hits.append(_row(path, f"{path} must declare check_run and/or workflow_dispatch trigger."))
    for ev in sorted(on_map, key=str):
        if ev not in allowed_trigs:
            hits.append(_row(path, f"{path} trigger '{ev}' is forbidden in indexnow_workflows (allowed: {', '.join(sorted(allowed_trigs, key=str))})."))
    has_cr = "check_run" in on_map
    has_wd = "workflow_dispatch" in on_map
    if has_cr:
        cr = on_map["check_run"]
        if not isinstance(cr, dict) or set(cr) != {"types"} or cr["types"] != ["completed"]:
            hits.append(_row(path, f"{path} check_run trigger must specify strictly types: [completed]."))
    if has_wd:
        wd = on_map["workflow_dispatch"]
        inputs = wd.get("inputs") if isinstance(wd, dict) and set(wd) == {"inputs"} else None
        sha_spec = inputs.get("sha") if isinstance(inputs, dict) and set(inputs) == {"sha"} else None
        if (
            not isinstance(sha_spec, dict)
            or (set(sha_spec) - _ALLOWED_SHA_INPUT_KEYS)
            or sha_spec.get("type") != "string"
            or sha_spec.get("required") is not True
            or ("description" in sha_spec and not isinstance(sha_spec["description"], str))
        ):
            hits.append(_row(path, f"{path} workflow_dispatch must declare strictly required string input 'sha'."))

    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, dict) or set(raw_jobs) != {"submit"} or not isinstance(raw_jobs.get("submit"), dict):
        return hits + [_row(path, f"{path} must declare strictly one job named 'submit'.")]
    job = raw_jobs["submit"]
    hits.extend(_check_concurrency(job.get("concurrency"), path))
    if extra_jk := sorted(set(job) - allowed_job_keys, key=str):
        hits.append(_row(path, f"Job 'submit' has disallowed key(s): {', '.join(map(str, extra_jk))}."))
    if "name" in job and (not isinstance(job["name"], str) or not _STATIC_NAME_RE.fullmatch(job["name"])):
        hits.append(_row(path, f"Job 'submit' name must be a static literal (got {job['name']!r})."))
    if job.get("permissions") != allowed_job_perms:
        hits.append(_row(path, f"Job 'submit' permissions must be strictly {allowed_job_perms} (got {job.get('permissions')!r})."))
    uses = job.get("uses")
    if not isinstance(uses, str) or not uses_re.fullmatch(uses):
        hits.append(_row(path, f"Job 'submit' must delegate strictly to SylphxAI/.github/.github/workflows/indexnow.yml@main (or 40-hex SHA), got {uses!r}."))
    job_if = job.get("if")
    terms = _MC._split_top_and(job_if)
    if job_if is False or not _MC._is_ref_guard(terms, allowed_refs):
        hits.append(_row(path, f"Job 'submit' must guard if: with github.ref == 'refs/heads/main'|'master' at top-level && (no mixed ${{{{ }}}} or top-level ||)."))
    if has_cr and not _production_filter(terms, has_wd):
        hits.append(_row(path, "Job 'submit' must filter successful Sylphx Production checks before locking."))
    want_with = {"sha": _expected_sha_with(has_cr, has_wd)}
    if job.get("with") != want_with:
        hits.append(_row(path, f"Job 'submit' with must be strictly {want_with!r} (got {job.get('with')!r})."))
    return hits
