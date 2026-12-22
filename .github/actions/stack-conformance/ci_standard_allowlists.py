"""Single-source-of-truth registry for opt-in 5-Gate workflow allowlists.

Centralizes loader wiring, name validation, pairwise cross-declaration rejection,
and workflow prefetch/validation so `ci_standard.py` stays well under 500 LOC.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

_HERE = Path(__file__).resolve().parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_IP = _load("ci_std_ip_reg", "ci_standard_image_publish.py")
_MC = _load("ci_std_mc_reg", "ci_standard_money_catalogue.py")
_RC = _load("ci_std_rc_reg", "ci_standard_rust_check.py")
_IX = _load("ci_std_ix_reg", "ci_standard_indexnow.py")

RULE_WORKFLOW = "ci-standard-no-adhoc-workflow"
WORKFLOW_DIR = ".github/workflows/"

# (policy_key, manifest_key, label, validator_fn, checker_fn)
ALLOWLIST_SPECS = (
    ("image_publish_policy", "image_publish_workflows", "image publish", _IP.validate_image_publish_names, _IP.check_image_publish_workflow),
    ("broker_publish_policy", "broker_publish_workflows", "broker publish", _IP.validate_broker_publish_names, _IP.check_broker_publish_workflow),
    ("crates_publish_policy", "crates_publish_workflows", "crates publish", _IP.validate_crates_publish_names, _IP.check_crates_publish_workflow),
    ("money_catalogue_policy", "money_catalogue_workflows", "money catalogue", _MC.validate_money_catalogue_names, _MC.check_money_catalogue_workflow),
    ("rust_check_policy", "rust_check_workflows", "rust check", _RC.validate_rust_check_names, _RC.check_rust_check_workflow),
    ("indexnow_policy", "indexnow_workflows", "indexnow", _IX.validate_indexnow_names, _IX.check_indexnow_workflow),
)


def _row(path: str, rule: str, reason: str, line: int = 1) -> dict:
    return {"path": path, "line": line, "rule": rule, "reason": reason}


def resolve_mode_and_allowlist(repository: str, ci_cfg: dict, policy: dict, mode_override: str | None) -> tuple[str, set[str], bool, list[str], list[str], list[str], list[dict]]:
    rollout = policy.get("rollout", {})
    repo_low = repository.strip().lower()
    org_control = {r.lower() for r in rollout.get("org_control_repos", [])}
    enforced = {r.lower() for r in rollout.get("enforced_repos", [])}
    staged = {k.lower(): v for k, v in rollout.get("staged_repos", {}).items()}
    core_formal = {r.lower() for r in rollout.get("core_formal_required_repos", [])}
    classes_map = policy.get("optional_class_workflows", {})
    errors: list[dict] = []

    if repo_low in org_control:
        mode = "org_control" if not mode_override or mode_override == "auto" else mode_override
        return mode, set(policy.get("org_control_workflows", [])), False, [], [], [], errors

    declared_classes = set(staged.get(repo_low, {}).get("classes", []))
    cfg_classes = ci_cfg.get("classes")
    if isinstance(cfg_classes, list):
        for raw_cls in cfg_classes:
            cls = str(raw_cls).strip()
            if cls == "org_control" or cls not in classes_map:
                errors.append(_row("sylphx.toml", RULE_WORKFLOW, f"Workflow class '{cls}' is forbidden for non-org-control repositories."))
            else:
                declared_classes.add(cls)
    allowed = set(policy.get("approved_workflows", []))
    for cls in declared_classes:
        allowed.update(classes_map.get(cls, []))

    formal_required = repo_low in core_formal or bool(staged.get(repo_low, {}).get("formal_required"))
    if mode_override and mode_override != "auto":
        mode = mode_override
    elif repo_low in enforced or str(ci_cfg.get("standard", "")).strip() == "5-gate":
        mode = "enforce"
    elif repo_low in staged:
        mode = "staged"
    else:
        mode = "unlisted"

    validated: dict[str, list[str]] = {}
    for _, mkey, _, validator, _ in ALLOWLIST_SPECS:
        names, errs = validator(ci_cfg, policy)
        validated[mkey] = names
        errors.extend(errs)
    for idx, (_, mkey_a, _, _, _) in enumerate(ALLOWLIST_SPECS):
        raw_a = ci_cfg.get(mkey_a)
        if not isinstance(raw_a, list):
            continue
        set_a = {x.strip() for x in raw_a if isinstance(x, str) and x.strip()}
        if not set_a:
            continue
        for _, mkey_b, _, _, _ in ALLOWLIST_SPECS[idx + 1:]:
            if isinstance(raw_b := ci_cfg.get(mkey_b), list):
                for dup in sorted(set_a & {x.strip() for x in raw_b if isinstance(x, str)}, key=str):
                    errors.append(_row("sylphx.toml", RULE_WORKFLOW, f"Workflow '{dup}' cannot be cross-declared in {mkey_a} and {mkey_b}."))
    if mode in {"enforce", "staged"}:
        for names in validated.values():
            allowed.update(names)
    return (
        mode,
        allowed,
        formal_required,
        validated["image_publish_workflows"],
        validated["broker_publish_workflows"],
        validated["crates_publish_workflows"],
        errors,
    )


def check_declared_workflows(head, current, ci_cfg: dict, policy: dict, mode: str) -> list[dict]:
    if mode not in {"enforce", "staged"}:
        return []
    hits: list[dict] = []
    for _, _, label, validator, checker in ALLOWLIST_SPECS:
        names = validator(ci_cfg, policy)[0]
        if not names:
            continue
        wf_paths = [f"{WORKFLOW_DIR}{item}" for item in names]
        head._prefetch([p for p in wf_paths if p in current])
        for wp in wf_paths:
            if wp not in current:
                hits.append(_row(wp, RULE_WORKFLOW, f"Declared {label} workflow '{wp}' does not exist."))
            else:
                hits.extend(checker(wp, head.read(wp, encoding_errors="replace") or "", policy))
    return hits


def check_manual_classes(head, current, ci_cfg, policy, repository):
    """Require both explicit consumer opt-in and a central, repo-bound content pin."""
    import hashlib
    import yaml

    hits = []
    classes = ci_cfg.get("classes", [])
    for cls in ("art-generation", "store-delivery"):
        names = policy["optional_class_workflows"][cls]
        pins = policy["manual_workflow_pins"][cls]
        declared = isinstance(classes, list) and cls in classes
        if declared and repository.lower() != pins["repository"].lower():
            hits.append(_row("sylphx.toml", RULE_WORKFLOW, f"{cls} not approved for this repository."))
        paths = {WORKFLOW_DIR + name: name for name in names if WORKFLOW_DIR + name in current}
        if declared and not paths:
            hits.append(_row("sylphx.toml", RULE_WORKFLOW, f"No {cls} workflow found."))
        head._prefetch(list(paths))
        for path, name in paths.items():
            if not declared:
                hits.append(_row(path, RULE_WORKFLOW, f"Missing explicit {cls} class."))
                continue
            text = head.read(path, encoding_errors="replace") or ""
            try:
                doc = yaml.load(text, Loader=_IP._StrictSafeLoader)
                valid = _manual_shape(doc, name, cls)
            except (yaml.YAMLError, ValueError, RecursionError):
                valid = False
            if not valid:
                hits.append(_row(path, RULE_WORKFLOW, f"Invalid {cls} dispatch, permissions, steps or environment."))
            elif hashlib.sha256(text.encode()).hexdigest() != pins["sha256"].get(name):
                hits.append(_row(path, RULE_WORKFLOW, f"Unreviewed {cls} workflow content."))
    return hits


def _manual_shape(doc, name, cls):
    read = {"contents": "read"}
    if not isinstance(doc, dict) or doc.get("permissions") != read:
        return False
    events = doc.get(True)  # unquoted YAML 1.1 'on'
    if "on" in doc or not isinstance(events, dict) or set(events) != {"workflow_dispatch"}:
        return False
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or len(jobs) != 1:
        return False
    job = next(iter(jobs.values()))
    if not isinstance(job, dict) or "uses" in job or "continue-on-error" in job:
        return False
    if job.get("runs-on") != "sylphx-linux-standard":
        return False
    permissions = read
    if cls == "store-delivery":
        play = name == "play-track.yml"
        if job.get("environment") != ("google-play" if play else "app-store-connect"):
            return False
        if job.get("if") != "github.ref == 'refs/heads/main' && github.ref_protected":
            return False
        if play:
            permissions = {**read, "id-token": "write"}
    elif "environment" in job:
        return False
    if job.get("permissions", read) != permissions:
        return False
    steps = job.get("steps")
    return isinstance(steps, list) and bool(steps) and all(
        isinstance(step, dict) and "continue-on-error" not in step for step in steps
    )
