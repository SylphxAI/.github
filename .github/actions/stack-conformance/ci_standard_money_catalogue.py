"""Strict YAML 1.2 validator for [ci] money_catalogue_workflows.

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

_REQUIRED_POLICY_KEYS = (
    "allowed_triggers",
    "allowed_branches",
    "allowed_top_permissions",
    "allowed_oidc_actions",
    "apply_script_pattern",
    "access_name_pattern",
)
_FORBIDDEN_OIDC_JOB_KEYS = ("defaults", "container", "services", "strategy")
_FORBIDDEN_OIDC_STEP_KEYS = ("working-directory", "shell")
_FORBIDDEN_ENV_KEYS = frozenset({
    "PATH", "BASH_ENV", "ENV", "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT",
    "PYTHONPATH", "PYTHONSTARTUP", "NODE_OPTIONS", "BUN_OPTIONS", "IFS",
    "SHELL", "CDPATH", "GIT_EXEC_PATH", "GIT_SSH_COMMAND", "PERL5OPT",
    "RUBYOPT", "GITHUB_ENV", "GITHUB_PATH",
})
_BAD_RUN_MUTATION_RE = re.compile(
    r"(?:\bACCESS_NAME\s*=|\b(?:export|declare|typeset|local|readonly|env)\b[^\n]*\bACCESS_NAME\b"
    r"|\bGITHUB_ENV\b|\bGITHUB_PATH\b|\bBASH_ENV\b|\beval\b)"
)
_APPLY_TOKEN_RE = re.compile(r"(?:^|[/\s'\"])scripts/money-catalogue-apply\.sh(?=$|[\s'\"])|money-catalogue-apply\.sh")
_SHELL_META_RE = re.compile(r"[;&|`<>]|\$\(")
_BAD_CONCURRENCY_GROUP_RE = re.compile(r"\bgithub\.(?:run_id|run_attempt|job)\b")
_PRINT_ONLY_CMDS = frozenset({"echo", "printf", ":"})
_ALLOWED_CHECKOUT_WITH = frozenset({"persist-credentials", "fetch-depth", "sparse-checkout", "sparse-checkout-cone-mode", "submodules", "clean"})


class _StrictYaml12Loader(_IP._StrictSafeLoader):
    """Strict SafeLoader restricted to YAML 1.2 core booleans (true/false only)."""


_StrictYaml12Loader.yaml_implicit_resolvers = {
    ch: [(tag, pat) for tag, pat in rules if tag != "tag:yaml.org,2002:bool"]
    for ch, rules in _IP._StrictSafeLoader.yaml_implicit_resolvers.items()
}
_StrictYaml12Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf")
)


def _split_top_and(expr: object) -> list[str]:
    """Split a GHA expression on top-level `&&`; fail closed on `||` or nested `${{`/`}}`."""
    if not isinstance(expr, str):
        return []
    s = expr.strip()
    if s.startswith("${{") and s.endswith("}}"):
        s = s[3:-2].strip()
    if not s or "${{" in s or "}}" in s:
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


def _check_concurrency(conc: object, label: str, path: str) -> list[dict]:
    if not isinstance(conc, dict):
        return [_row(path, f"{label} concurrency must be a mapping with non-empty group and cancel-in-progress: false.")]
    hits: list[dict] = []
    grp = conc.get("group")
    if not isinstance(grp, str) or not grp.strip():
        hits.append(_row(path, f"{label} concurrency must declare a non-empty string 'group'."))
    elif _BAD_CONCURRENCY_GROUP_RE.search(grp):
        hits.append(_row(path, f"{label} concurrency.group must not include github.run_id/run_attempt/job ({grp!r})."))
    if "cancel-in-progress" in conc and conc["cancel-in-progress"] is not False:
        hits.append(_row(path, f"{label} concurrency must set cancel-in-progress: false (or omit it), got {conc['cancel-in-progress']!r}."))
    return hits


def _check_env_map(env: object, label: str, path: str, *, forbid_access_name: bool) -> list[dict]:
    if env is None:
        return []
    if not isinstance(env, dict):
        return [_row(path, f"{label} env must be a mapping.")]
    hits: list[dict] = []
    for k in env:
        if not isinstance(k, str):
            hits.append(_row(path, f"{label} env key {k!r} must be a string."))
            continue
        ku = k.upper()
        if ku in _FORBIDDEN_ENV_KEYS:
            hits.append(_row(path, f"{label} env key '{k}' is forbidden in money_catalogue_workflows OIDC jobs."))
        elif ku == "ACCESS_NAME" and (forbid_access_name or k != "ACCESS_NAME"):
            hits.append(_row(path, f"{label} must not override env.{k} in money_catalogue_workflows OIDC jobs."))
    return hits


def _contains_apply_ref(run_cmd: str) -> bool:
    for raw_line in run_cmd.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or not _APPLY_TOKEN_RE.search(line):
            continue
        if _SHELL_META_RE.search(line):
            return True
        first = line.split(None, 1)[0].strip("'\"")
        if first not in _PRINT_ONLY_CMDS:
            return True
    return False


def _policy_or_error(policy: dict, path: str) -> tuple[dict | None, list[dict]]:
    pol = policy.get("money_catalogue_policy")
    if not isinstance(pol, dict) or not pol:
        return None, [_row(path, "Policy is missing required 'money_catalogue_policy' configuration (fail closed).")]
    for key in _REQUIRED_POLICY_KEYS:
        if not pol.get(key):
            return None, [_row(path, f"Policy money_catalogue_policy is missing required '{key}' (fail closed).")]
    return pol, []


def validate_money_catalogue_names(ci_cfg: dict, policy: dict) -> tuple[list[str], list[dict]]:
    pol = policy.get("money_catalogue_policy")
    if not isinstance(pol, dict) or not pol:
        if "money_catalogue_workflows" in ci_cfg:
            return [], [_row("sylphx.toml", "Policy is missing required 'money_catalogue_policy' configuration (fail closed).")]
        return [], []
    key = pol.get("manifest_key", "money_catalogue_workflows")
    raw = ci_cfg.get(key)
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [_row("sylphx.toml", f"[ci] {key} must be a list of workflow filenames.")]
    raw_pats = pol.get("allowed_name_patterns")
    if not isinstance(raw_pats, list) or not raw_pats:
        return [], [_row("sylphx.toml", "Policy money_catalogue_policy is missing 'allowed_name_patterns' (fail closed).")]
    pats = [re.compile(p) for p in raw_pats]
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
    pol, pol_errs = _policy_or_error(policy, path)
    if pol is None:
        return pol_errs
    allowed_trigs = set(pol["allowed_triggers"])
    allowed_branches = set(pol["allowed_branches"])
    allowed_refs = {f"refs/heads/{b}" for b in allowed_branches}
    allowed_perms = dict(pol["allowed_top_permissions"])
    allowed_actions = "|".join(re.escape(a) for a in pol["allowed_oidc_actions"])
    action_re = re.compile(rf"^(?:{allowed_actions})@[0-9a-f]{{40}}$")
    apply_exec_re = re.compile(pol["apply_script_pattern"])
    access_re = re.compile(pol["access_name_pattern"])

    try:
        doc = yaml.load(text, Loader=_StrictYaml12Loader)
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
    elif not _is_allowed_perm_subset(doc["permissions"], allowed_perms):
        hits.append(_row(path, f"{path} top-level permissions must be a subset of {allowed_perms} or read/none (got {doc['permissions']!r})."))
        top_perms = {}
    else:
        top_perms = doc["permissions"]

    on_map, trig_errs = _IP._extract_triggers(doc, path)
    hits.extend(trig_errs)
    for ev in sorted(on_map):
        if ev not in allowed_trigs:
            hits.append(_row(path, f"{path} trigger '{ev}' is forbidden in money_catalogue_workflows (allowed: {', '.join(sorted(allowed_trigs))})."))
    if "push" in on_map and not _valid_push(on_map["push"], allowed_branches):
        hits.append(_row(path, f"{path} 'push' trigger must restrict branches to {sorted(allowed_branches)} (no bare/wildcard push)."))
    has_pr = "pull_request" in on_map
    if "concurrency" in doc:
        hits.extend(_check_concurrency(doc["concurrency"], path, path))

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
        if (coe := job.get("continue-on-error")) is not None and coe is not False:
            hits.append(_row(path, f"Job '{jid}' must not set continue-on-error ({coe!r})."))
        if "-merge" in json.dumps(job.get("runs-on", ""), default=str).lower():
            hits.append(_row(path, f"Job '{jid}' uses retired '-merge' alias; use canonical sylphx-linux-large."))
        if "concurrency" in job:
            hits.extend(_check_concurrency(job["concurrency"], f"Job '{jid}'", path))

        if "permissions" not in job:
            eff_perms = top_perms
        elif not _is_allowed_perm_subset(job["permissions"], allowed_perms):
            hits.append(_row(path, f"Job '{jid}' permissions must be a subset of {allowed_perms} or read/none (got {job['permissions']!r})."))
            eff_perms = {}
        else:
            eff_perms = job["permissions"]
        has_oidc = eff_perms.get("id-token") == "write"
        terms = _split_top_and(job.get("if"))
        job_falsy = "if" in job and _IP._is_literal_falsy(job["if"])
        if has_oidc:
            for bad_jk in _FORBIDDEN_OIDC_JOB_KEYS:
                if bad_jk in job:
                    hits.append(_row(path, f"OIDC job '{jid}' must not declare '{bad_jk}' in money_catalogue_workflows."))
            hits.extend(_check_env_map(job.get("env"), f"OIDC job '{jid}'", path, forbid_access_name=False))
            if not job_falsy:
                if not _is_ref_guard(terms, allowed_refs):
                    hits.append(_row(path, f"OIDC job '{jid}' must guard if: with github.ref == 'refs/heads/main'|'master' at top-level && (no mixed ${{{{ }}}} or top-level ||)."))
                if has_pr and not (_excludes_pr(terms) or _is_dispatch_guard(terms)):
                    hits.append(_row(path, f"OIDC job '{jid}' must include github.event_name != 'pull_request' or == 'workflow_dispatch' when pull_request trigger is enabled."))

        steps = job.get("steps")
        if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
            hits.append(_row(path, f"Job '{jid}' must declare a non-empty list of step mappings."))
            continue
        has_apply_step = has_active_apply = False
        run_step_idxs: list[int] = []
        apply_step_idxs: set[int] = set()
        for idx, step in enumerate(steps, 1):
            if (scoe := step.get("continue-on-error")) is not None and scoe is not False:
                hits.append(_row(path, f"Job '{jid}' step #{idx} must not set continue-on-error ({scoe!r})."))
            if has_oidc:
                for bad_sk in _FORBIDDEN_OIDC_STEP_KEYS:
                    if bad_sk in step:
                        hits.append(_row(path, f"OIDC job '{jid}' step #{idx} must not declare '{bad_sk}'."))
                hits.extend(_check_env_map(step.get("env"), f"OIDC job '{jid}' step #{idx}", path, forbid_access_name=True))
                if "uses" in step and "run" in step:
                    hits.append(_row(path, f"OIDC job '{jid}' step #{idx} must not mix 'uses' and 'run'."))
                if "uses" in step and (not isinstance(step["uses"], str) or not action_re.fullmatch(step["uses"])):
                    hits.append(_row(path, f"OIDC job '{jid}' step #{idx} uses disallowed or unpinned action {step['uses']!r}."))
                elif isinstance(step.get("uses"), str) and step["uses"].startswith("actions/checkout@") and isinstance(step.get("with"), dict):
                    if bad_w := sorted(set(step["with"]) - _ALLOWED_CHECKOUT_WITH):
                        hits.append(_row(path, f"OIDC job '{jid}' step #{idx} actions/checkout forbids with key(s): {', '.join(bad_w)}."))
            run_cmd = step.get("run")
            if isinstance(run_cmd, str):
                run_step_idxs.append(idx)
                if has_oidc and _BAD_RUN_MUTATION_RE.search(run_cmd):
                    hits.append(_row(path, f"OIDC job '{jid}' step #{idx} must not mutate ACCESS_NAME, GITHUB_ENV, GITHUB_PATH, BASH_ENV, or call eval."))
                if _contains_apply_ref(run_cmd):
                    has_apply_step = True
                    apply_step_idxs.add(idx)
                    if not apply_exec_re.fullmatch(run_cmd.strip()):
                        hits.append(_row(path, f"Job '{jid}' apply step #{idx} must invoke scripts/money-catalogue-apply.sh directly with no shell chaining or wrappers."))
                    elif "if" in step and (_IP._is_literal_falsy(step["if"]) or ("${{" in str(step["if"]) and not _split_top_and(step["if"]))):
                        hits.append(_row(path, f"Job '{jid}' apply step #{idx} has falsy or invalid if: guard ({step['if']!r})."))
                    else:
                        has_active_apply = True
        if has_apply_step:
            if has_oidc and (extra_runs := [i for i in run_step_idxs if i not in apply_step_idxs]):
                hits.append(_row(path, f"Money catalogue apply job '{jid}' must not include extra run: step(s) {extra_runs}."))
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
