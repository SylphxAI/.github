"""Strict positive-allowlist YAML 1.2 validator for [ci] rust_check_workflows.

Validates `.github/workflows/sylphx-check.yml` (documented in docs/rust-check.md
and dispatched by `sylphx build check`) strictly delegating to
SylphxAI/.github/.github/workflows/rust-check.yml@main (or pinned 40-hex SHA).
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


_IP = _load("ci_std_ip_for_rc", "ci_standard_image_publish.py")
_MC = _load("ci_std_mc_for_rc", "ci_standard_money_catalogue.py")

_row = _IP._row

_REQUIRED_POLICY_KEYS = (
    "allowed_name_patterns",
    "uses_pattern",
    "allowed_triggers",
    "allowed_top_keys",
    "allowed_top_permissions",
    "allowed_job_keys",
    "allowed_job_permissions",
    "allowed_dispatch_inputs",
    "allowed_with_keys",
)
_ALLOWED_INPUT_KEYS = frozenset({"description", "required", "type", "default"})
_EXPECTED_INPUT_TYPES = {"ref": "string", "packages": "string", "tests": "boolean", "workspace": "string", "request": "string"}
_STATIC_NAME_RE = re.compile(r"^[A-Za-z0-9._:/ -]+$")
_RUN_NAME_RE = re.compile(r"^(?:sylphx-check \$\{\{ inputs\.request \}\}|[A-Za-z0-9._:/ -]+)$")


def _policy_or_error(policy: dict, path: str) -> tuple[dict | None, list[dict]]:
    pol = policy.get("rust_check_policy")
    if not isinstance(pol, dict) or not pol:
        return None, [_row(path, "Policy is missing required 'rust_check_policy' configuration (fail closed).")]
    for key in _REQUIRED_POLICY_KEYS:
        if not pol.get(key):
            return None, [_row(path, f"Policy rust_check_policy is missing required '{key}' (fail closed).")]
    return pol, []


def validate_rust_check_names(ci_cfg: dict, policy: dict) -> tuple[list[str], list[dict]]:
    pol = policy.get("rust_check_policy")
    if not isinstance(pol, dict) or not pol:
        if "rust_check_workflows" in ci_cfg:
            return [], [_row("sylphx.toml", "Policy is missing required 'rust_check_policy' configuration (fail closed).")]
        return [], []
    key = pol.get("manifest_key", "rust_check_workflows")
    raw = ci_cfg.get(key)
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [_row("sylphx.toml", f"[ci] {key} must be a list of workflow filenames.")]
    raw_pats = pol.get("allowed_name_patterns")
    if not isinstance(raw_pats, list) or not raw_pats:
        return [], [_row("sylphx.toml", "Policy rust_check_policy is missing 'allowed_name_patterns' (fail closed).")]
    pats = [re.compile(p) for p in raw_pats]
    valid, seen, errors = [], set(), []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            errors.append(_row("sylphx.toml", f"[ci] {key} entry {item!r} must be a non-empty trimmed filename."))
        elif "/" in item or "\\" in item or ".." in item or not any(p.fullmatch(item) for p in pats):
            errors.append(_row("sylphx.toml", f"Rust check workflow {item!r} violates allowed filename pattern (sylphx-check.yml)."))
        elif item in seen:
            errors.append(_row("sylphx.toml", f"Duplicate entry '{item}' in [ci] {key}."))
        else:
            seen.add(item)
            valid.append(item)
    return valid, errors


def check_rust_check_workflow(path: str, text: str, policy: dict) -> list[dict]:
    pol, pol_errs = _policy_or_error(policy, path)
    if pol is None:
        return pol_errs
    allowed_top = set(pol["allowed_top_keys"])
    allowed_top_perms = dict(pol["allowed_top_permissions"])
    allowed_trigs = set(pol["allowed_triggers"])
    allowed_inputs = set(pol["allowed_dispatch_inputs"])
    allowed_job_keys = set(pol["allowed_job_keys"])
    allowed_job_perms = dict(pol["allowed_job_permissions"])
    allowed_with = set(pol["allowed_with_keys"])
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
    if "run-name" in doc:
        rn = doc["run-name"]
        if not isinstance(rn, str) or not _RUN_NAME_RE.fullmatch(rn):
            hits.append(_row(path, f"{path} run-name must be static or 'sylphx-check ${{{{ inputs.request }}}}' (got {rn!r})."))
    if doc.get("permissions") != allowed_top_perms:
        hits.append(_row(path, f"{path} top-level permissions must be strictly {allowed_top_perms} (got {doc.get('permissions')!r})."))

    on_map, trig_errs = _IP._extract_triggers(doc, path)
    hits.extend(trig_errs)
    if "workflow_dispatch" not in on_map:
        hits.append(_row(path, f"{path} must declare 'workflow_dispatch' trigger."))
    for ev in sorted(on_map, key=str):
        if ev not in allowed_trigs:
            hits.append(_row(path, f"{path} trigger '{ev}' is forbidden in rust_check_workflows (allowed: {', '.join(sorted(allowed_trigs, key=str))})."))
    wd = on_map.get("workflow_dispatch")
    if wd is not None:
        if not isinstance(wd, dict) or set(wd) - {"inputs"}:
            hits.append(_row(path, f"{path} workflow_dispatch may only contain 'inputs'."))
        elif "inputs" in wd:
            inputs = wd["inputs"]
            if not isinstance(inputs, dict):
                hits.append(_row(path, f"{path} workflow_dispatch.inputs must be a mapping."))
            else:
                if bad_in := sorted(set(inputs) - allowed_inputs, key=str):
                    hits.append(_row(path, f"{path} workflow_dispatch.inputs forbids key(s): {', '.join(map(str, bad_in))}."))
                for in_name, spec in sorted(inputs.items(), key=lambda kv: str(kv[0])):
                    want_t = _EXPECTED_INPUT_TYPES.get(in_name)
                    if not isinstance(spec, dict) or (set(spec) - _ALLOWED_INPUT_KEYS) or (want_t and spec.get("type") != want_t):
                        hits.append(_row(path, f"{path} input '{in_name}' must be a mapping with allowed keys and type {want_t or 'string|boolean'}."))
                        continue
                    if "description" in spec and not isinstance(spec["description"], str):
                        hits.append(_row(path, f"{path} input '{in_name}' description must be a string."))
                    if "required" in spec and not isinstance(spec["required"], bool):
                        hits.append(_row(path, f"{path} input '{in_name}' required must be a YAML 1.2 boolean."))
                    if "default" in spec:
                        ok_def = isinstance(spec["default"], bool) if spec.get("type") == "boolean" else isinstance(spec["default"], str)
                        if not ok_def:
                            hits.append(_row(path, f"{path} input '{in_name}' default must match type {spec.get('type')!r}."))

    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, dict) or set(raw_jobs) != {"check"} or not isinstance(raw_jobs.get("check"), dict):
        return hits + [_row(path, f"{path} must declare strictly one job named 'check'.")]
    job = raw_jobs["check"]
    if extra_jk := sorted(set(job) - allowed_job_keys, key=str):
        hits.append(_row(path, f"Job 'check' has disallowed key(s): {', '.join(map(str, extra_jk))}."))
    if "name" in job:
        jn = job["name"]
        if not isinstance(jn, str) or not _STATIC_NAME_RE.fullmatch(jn):
            hits.append(_row(path, f"Job 'check' name must be a static literal (got {jn!r})."))
    jperms = job.get("permissions")
    if not isinstance(jperms, dict) or jperms.get("contents") != "read" or any(allowed_job_perms.get(k) != v for k, v in jperms.items()):
        hits.append(_row(path, f"Job 'check' permissions must contain contents: read and stay within {allowed_job_perms} (got {jperms!r})."))
    uses = job.get("uses")
    if not isinstance(uses, str) or not uses_re.fullmatch(uses):
        hits.append(_row(path, f"Job 'check' must delegate strictly to SylphxAI/.github/.github/workflows/rust-check.yml@main (or 40-hex SHA), got {uses!r}."))
    if "with" in job:
        w = job["with"]
        if not isinstance(w, dict):
            hits.append(_row(path, "Job 'check' 'with' must be a mapping."))
        else:
            if bad_w := sorted(set(w) - allowed_with, key=str):
                hits.append(_row(path, f"Job 'check' 'with' forbids key(s): {', '.join(map(str, bad_w))}."))
            for wk, wv in sorted(w.items(), key=lambda kv: str(kv[0])):
                want = f"${{{{ inputs.{wk} }}}}"
                if wk in allowed_with and wv != want:
                    hits.append(_row(path, f"Job 'check' with.{wk} must equal strictly {want!r} (got {wv!r})."))
    return hits
