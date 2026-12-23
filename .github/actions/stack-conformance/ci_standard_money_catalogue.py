"""Strict allowlist YAML 1.2 validator for [ci] money_catalogue_workflows.

Preserves OIDC workflow-path pins registered in kernel/access/tenant-manifest.toml
(`money-catalogue.yml`) using pure positive allowlists on OIDC jobs, steps, env,
actions/with, run commands, static concurrency groups, and YAML 1.2 booleans.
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

_access_spec = importlib.util.spec_from_file_location("ci_std_access", _IP_PATH.with_name("ci_standard_money_access.py"))
_ACCESS = importlib.util.module_from_spec(_access_spec)
_access_spec.loader.exec_module(_ACCESS)

RULE_WORKFLOW = _IP.RULE_WORKFLOW
_row = _IP._row

_REQUIRED_POLICY_KEYS = (
    "allowed_triggers",
    "allowed_branches",
    "allowed_top_permissions",
    "allowed_oidc_actions",
    "allowed_job_env_keys",
    "apply_script_pattern",
    "verify_script_pattern",
    "access_name_pattern",
)
_ALLOWED_OIDC_JOB_KEYS = frozenset({
    "name", "if", "needs", "permissions", "runs-on", "timeout-minutes", "concurrency", "env", "steps",
})
_ALLOWED_OIDC_STEP_KEYS = frozenset({
    "name", "id", "uses", "with", "run", "timeout-minutes", "continue-on-error",
})
_STATIC_GROUP_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")


class _StrictYaml12Loader(_IP._StrictSafeLoader):
    """Strict SafeLoader restricted to YAML 1.2 lowercase true/false booleans only."""

    def construct_yaml_bool(self, node):
        if not isinstance(node, yaml.ScalarNode) or node.style is not None or node.value not in ("true", "false"):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"YAML 1.2 booleans must be unquoted lowercase 'true' or 'false' (got {getattr(node, 'value', node.tag)!r}).",
                node.start_mark,
            )
        return node.value == "true"


_StrictYaml12Loader.yaml_implicit_resolvers = {
    ch: [(tag, pat) for tag, pat in rules if tag != "tag:yaml.org,2002:bool"]
    for ch, rules in _IP._StrictSafeLoader.yaml_implicit_resolvers.items()
}
_StrictYaml12Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf")
)
_StrictYaml12Loader.add_constructor("tag:yaml.org,2002:bool", _StrictYaml12Loader.construct_yaml_bool)


def _split_top_and(expr: object) -> list[str]:
    """Split a GHA expression on top-level `&&`; fail closed on `||`, bad nesting, or outer/nested `${{`/`}}`."""
    if not isinstance(expr, str) or not expr:
        return []
    if "${{" in expr or "}}" in expr:
        if not (expr.startswith("${{") and expr.endswith("}}")):
            return []
        s = expr[3:-2].strip()
    else:
        s = expr.strip()
    if not s or "${{" in s or "}}" in s:
        return []
    terms: list[str] = []
    stack: list[str] = []
    start = 0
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
            stack.append(")")
        elif ch == "[":
            stack.append("]")
        elif ch in (")", "]"):
            if not stack or stack.pop() != ch:
                return []
        elif not stack and s[i:i + 2] == "||":
            return []
        elif not stack and s[i:i + 2] == "&&":
            part = s[start:i].strip()
            if not part:
                return []
            terms.append(part)
            i += 2
            start = i
            continue
        i += 1
    if in_sq or stack:
        return []
    tail = s[start:].strip()
    return [*terms, tail] if tail else []


def _norm_term(term: str) -> str:
    return " ".join(term.strip().split())


def _is_ref_guard(terms: list[str], allowed_refs: set[str]) -> bool:
    return any(
        (m := re.fullmatch(r"github\.ref\s*==\s*'([^']+)'", _norm_term(t))) and m.group(1) in allowed_refs
        for t in terms
    )


def _is_dispatch_guard(terms: list[str]) -> bool:
    return any(re.fullmatch(r"github\.event_name\s*==\s*'workflow_dispatch'", _norm_term(t)) for t in terms)


def _excludes_pr(terms: list[str]) -> bool:
    return any(re.fullmatch(r"github\.event_name\s*!=\s*'pull_request'", _norm_term(t)) for t in terms)


def _is_allowed_perm_subset(perms: object, allowed_exact: dict[str, str]) -> bool:
    return isinstance(perms, dict) and all(
        isinstance(k, str) and isinstance(v, str) and (v in _IP._ALLOWED_TOP_PERM_VALS or allowed_exact.get(k) == v)
        for k, v in perms.items()
    )


def _valid_push(push_cfg: object, allowed_branches: set[str]) -> bool:
    if not isinstance(push_cfg, dict) or not (set(push_cfg) <= {"branches", "paths", "paths-ignore"}):
        return False
    branches = push_cfg.get("branches")
    return isinstance(branches, list) and bool(branches) and all(isinstance(b, str) and b in allowed_branches for b in branches)


# Keep one workflow-wide lock across preview and production. GitHub replaces
# pending runs even when cancel-in-progress is false; isolate PRs and reads.
_READ_SUFFIX = "${{ (github.event_name == 'pull_request' || (github.event_name == 'workflow_dispatch' && inputs.verify_only == true)) && '-read' || '' }}"


def _check_concurrency(conc: object, label: str, path: str, *, split=False) -> list[dict]:
    if not isinstance(conc, dict) or set(conc) != {"group", "cancel-in-progress"}:
        return [_row(path, f"{label} concurrency must be a mapping with strictly 'group' and 'cancel-in-progress: false'.")]
    hits: list[dict] = []
    grp = conc["group"]
    if split:
        if not isinstance(grp, str) or not grp.endswith(_READ_SUFFIX):
            hits.append(_row(path, f"{label} concurrency.group must isolate reads with suffix {_READ_SUFFIX}."))
        else:
            grp = grp[:-len(_READ_SUFFIX)]
    if not isinstance(grp, str) or not _STATIC_GROUP_RE.fullmatch(grp):
        hits.append(_row(path, f"{label} concurrency.group must be a static literal matching {_STATIC_GROUP_RE.pattern!r} (got {grp!r})."))
    if conc["cancel-in-progress"] is not False:
        hits.append(_row(path, f"{label} concurrency must set cancel-in-progress: false (got {conc['cancel-in-progress']!r})."))
    return hits


def _policy_or_error(policy: dict, path: str) -> tuple[dict | None, list[dict]]:
    pol = policy.get("money_catalogue_policy")
    if not isinstance(pol, dict) or not pol:
        return None, [_row(path, "Policy is missing required 'money_catalogue_policy' configuration (fail closed).")]
    for key in _REQUIRED_POLICY_KEYS:
        if not pol.get(key):
            return None, [_row(path, f"Policy money_catalogue_policy is missing required '{key}' (fail closed).")]
    if not isinstance(pol["allowed_oidc_actions"], dict) or not isinstance(pol["allowed_job_env_keys"], list):
        return None, [_row(path, "Policy money_catalogue_policy must define allowed_oidc_actions map and allowed_job_env_keys list.")]
    return pol, []


def validate_money_catalogue_names(ci_cfg: dict, policy: dict) -> tuple[list[str], list[dict]]:
    return _validate_names(ci_cfg, policy, "money_catalogue", "money-catalogue.yml")


def validate_refusal_names(ci_cfg, policy):
    return _validate_names(ci_cfg, policy, "money_access_refusal", "money-access-refusal.yml")


def _validate_names(ci_cfg, policy, kind, filename):
    key = kind + "_workflows"
    if key not in ci_cfg:
        return [], []
    pol = policy.get(kind + "_policy")
    if not isinstance(pol, dict) or pol.get("manifest_key") != key:
        return [], [_row("sylphx.toml", f"Policy is missing required '{kind}_policy' configuration (fail closed).")]
    raw = ci_cfg.get(key)
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [_row("sylphx.toml", f"[ci] {key} must be a list of workflow filenames.")]
    raw_pats = pol.get("allowed_name_patterns")
    if not isinstance(raw_pats, list) or not raw_pats:
        return [], [_row("sylphx.toml", f"Policy {kind}_policy is missing 'allowed_name_patterns' (fail closed).")]
    pats = [re.compile(p) for p in raw_pats]
    valid, seen, errors = [], set(), []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            errors.append(_row("sylphx.toml", f"[ci] {key} entry {item!r} must be a non-empty trimmed filename."))
        elif "/" in item or "\\" in item or ".." in item or not any(p.fullmatch(item) for p in pats):
            errors.append(_row("sylphx.toml", f"Money workflow {item!r} violates allowed filename pattern ({filename})."))
        elif item in seen:
            errors.append(_row("sylphx.toml", f"Duplicate entry '{item}' in [ci] {key}."))
        else:
            seen.add(item)
            valid.append(item)
    return valid, errors


def _check_oidc_action_step(step: dict, jid: str, idx: int, path: str, actions: dict[str, list[str]]) -> list[dict]:
    uses = step.get("uses")
    m = re.fullmatch(r"([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)@[0-9a-f]{40}", uses) if isinstance(uses, str) else None
    if not m or m.group(1) not in actions:
        return [_row(path, f"OIDC job '{jid}' step #{idx} uses disallowed or unpinned action {uses!r}.")]
    act, allowed_with = m.group(1), set(actions[m.group(1)])
    w = step.get("with")
    if "with" in step and not isinstance(w, dict):
        return [_row(path, f"OIDC job '{jid}' step #{idx} 'with' must be a mapping.")]
    hits = []
    if isinstance(w, dict) and (bad_w := sorted(set(w) - allowed_with)):
        hits.append(_row(path, f"OIDC job '{jid}' step #{idx} action '{act}' forbids with key(s): {', '.join(bad_w)}."))
    if act == "actions/checkout" and (not isinstance(w, dict) or w.get("persist-credentials") is not False):
        hits.append(_row(path, f"OIDC job '{jid}' step #{idx} actions/checkout requires explicit with.persist-credentials: false."))
    return hits


def check_refusal_workflow(path, text, policy, *, bindings=None, repository=""):
    try:
        doc = yaml.load(text, Loader=_StrictYaml12Loader)
    except yaml.YAMLError as exc:
        return [_row(path, f"Invalid or disallowed YAML: {exc}")]
    if (not isinstance(doc, dict) or set(doc) - {"name", "on", "permissions", "jobs"}
            or doc.get("on") not in ("workflow_dispatch", {"workflow_dispatch": None}, {"workflow_dispatch": {}})):
        return [_row(path, "Money Access refusals require workflow_dispatch only and no workflow overrides.")]
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or set(jobs) != {"verify"} or not isinstance(jobs["verify"], dict):
        return [_row(path, "Expected only a verify job.")]
    job = jobs["verify"]
    top = doc.get("permissions")
    perms = job.get("permissions", top)
    allowed = {"contents": "read", "id-token": "write"}
    if top not in ({}, {"contents": "read"}, {"id-token": "write"}, allowed) or perms not in ({"id-token": "write"}, allowed):
        return [_row(path, "Verify requires only id-token: write and optional contents: read.")]
    terms = {_norm_term(t) for t in _split_top_and(job.get("if"))}
    _, ref = _ACCESS.profile(repository)
    guard = f"github.ref == '{ref}'"
    if guard not in terms or terms - {guard, "github.event_name == 'workflow_dispatch'", "github.event.repository.visibility == 'public'"}:
        return [_row(path, f"Verify must guard github.ref == '{ref}'.")]
    pair = _ACCESS.bindings(job, True, repository)
    if not pair:
        return [_row(path, "Expected pinned verify only, EXPECT_REFUSAL=true and reciprocal preview/production bindings.")]
    if bindings is not None:
        bindings.add(pair)
    return []


def check_money_catalogue_workflow(path: str, text: str, policy: dict, *, bindings=None, repository="") -> list[dict]:
    pol, pol_errs = _policy_or_error(policy, path)
    if pol is None:
        return pol_errs
    allowed_trigs = set(pol["allowed_triggers"])
    allowed_branches = set(pol["allowed_branches"])
    allowed_refs = {f"refs/heads/{b}" for b in allowed_branches}
    allowed_perms = dict(pol["allowed_top_permissions"])
    allowed_actions = {k: list(v) for k, v in pol["allowed_oidc_actions"].items()}
    allowed_env = set(pol["allowed_job_env_keys"])
    apply_re = re.compile(pol["apply_script_pattern"])
    verify_re = re.compile(pol["verify_script_pattern"])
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
    _, ref = _ACCESS.profile(repository)
    dispatch = on_map.get("workflow_dispatch")
    inputs = dispatch.get("inputs") if isinstance(dispatch, dict) else None
    if isinstance(inputs, dict) and any(str(key).casefold() == "verify_only" and key != "verify_only" for key in inputs):
        hits.append(_row(path, "Use only canonical verify_only input spelling."))
    verify_only = isinstance(inputs, dict) and "verify_only" in inputs
    if verify_only:
        spec = inputs["verify_only"]
        if not isinstance(spec, dict) or spec.get("type") != "boolean" or spec.get("default") is not True:
            hits.append(_row(path, "verify_only must be boolean with default: true."))
    split = has_pr or verify_only
    if "concurrency" not in doc:
        hits.append(_row(path, f"{path} must declare top-level 'concurrency' with static group and cancel-in-progress: false."))
    else:
        hits.extend(_check_concurrency(doc["concurrency"], path, path, split=split))

    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, dict) or not raw_jobs:
        return hits + [_row(path, f"{path} must declare a non-empty top-level 'jobs' mapping.")]

    pairs, applies, split_jobs = set(), {}, {}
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
        if split and "concurrency" in job:
            hits.append(_row(path, "Do not share job locks across Money read and apply lanes."))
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
        job_if = job.get("if")
        terms = _split_top_and(job_if)
        if has_oidc:
            if "strategy" in job:
                if verify_only and "inputs.verify_only == true" not in terms:
                    hits.append(_row(path, "Verify requires inputs.verify_only == true."))
                pair = _ACCESS.bindings(job, False, repository)
                if not pair or not _is_dispatch_guard(terms) or not _is_ref_guard(terms, {ref}):
                    hits.append(_row(path, f"disallowed key(s): strategy outside Money verify matrix, bindings or dispatch/protected ref guard in '{jid}'."))
                else:
                    pairs.add(pair)
                continue
            if extra_jk := sorted(set(job) - _ALLOWED_OIDC_JOB_KEYS):
                hits.append(_row(path, f"OIDC job '{jid}' has disallowed key(s): {', '.join(extra_jk)}."))
            env = job.get("env")
            if env is not None:
                if not isinstance(env, dict):
                    hits.append(_row(path, f"OIDC job '{jid}' env must be a mapping."))
                else:
                    if bad_ek := sorted(k for k in env if not isinstance(k, str) or k not in allowed_env):
                        hits.append(_row(path, f"OIDC job '{jid}' env key(s) outside allowlist: {bad_ek!r}."))
                    if "ACCESS_NAME" in env and (not isinstance(env["ACCESS_NAME"], str) or not access_re.fullmatch(env["ACCESS_NAME"])):
                        hits.append(_row(path, f"OIDC job '{jid}' env.ACCESS_NAME must match '*-money-catalogue-(staging|preview|production)'."))
            if job_if is False or not _is_ref_guard(terms, allowed_refs):
                hits.append(_row(path, f"OIDC job '{jid}' must guard if: with github.ref == 'refs/heads/main'|'master' at top-level && (no mixed ${{{{ }}}} or top-level ||)."))
            if has_pr and not (_excludes_pr(terms) or _is_dispatch_guard(terms)):
                hits.append(_row(path, f"OIDC job '{jid}' must include github.event_name != 'pull_request' or == 'workflow_dispatch' when pull_request trigger is enabled."))

        steps = job.get("steps")
        if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
            hits.append(_row(path, f"Job '{jid}' must declare a non-empty list of step mappings."))
            continue
        has_apply = has_verify = False
        for idx, step in enumerate(steps, 1):
            if (scoe := step.get("continue-on-error")) is not None and scoe is not False:
                hits.append(_row(path, f"Job '{jid}' step #{idx} must not set continue-on-error ({scoe!r})."))
            shared = _ACCESS.action(step)
            target = str(step.get("uses", "")) + "@"
            if not has_oidc and any(name + "@" in target for name in (_ACCESS.APPLY, _ACCESS.VERIFY)):
                if not shared or set(step) - {"name", "uses", "with"} or step.get("with") != {"test-only": "true"}:
                    hits.append(_row(path, f"Job '{jid}' requires pinned offline Money calls with test-only: 'true'."))
            if has_oidc:
                if extra_sk := sorted(set(step) - _ALLOWED_OIDC_STEP_KEYS):
                    hits.append(_row(path, f"OIDC job '{jid}' step #{idx} has disallowed key(s): {', '.join(extra_sk)}."))
                if "uses" in step and "run" in step:
                    hits.append(_row(path, f"OIDC job '{jid}' step #{idx} must not mix 'uses' and 'run'."))
                elif "uses" in step:
                    if shared:
                        if "with" in step:
                            hits.append(_row(path, f"Protected Money action in '{jid}' must not override inputs."))
                        has_apply |= shared == _ACCESS.APPLY
                        has_verify |= shared == _ACCESS.VERIFY
                    else:
                        hits.extend(_check_oidc_action_step(step, jid, idx, path, allowed_actions))
                elif "run" in step:
                    cmd = step["run"].strip() if isinstance(step["run"], str) else ""
                    if apply_re.fullmatch(cmd):
                        has_apply = True
                    elif verify_re.fullmatch(cmd):
                        has_verify = True
                    else:
                        hits.append(_row(path, f"OIDC job '{jid}' step #{idx} run command is outside allowlist ({cmd!r})."))
            elif isinstance(step.get("run"), str) and apply_re.fullmatch(step["run"].strip()):
                hits.append(_row(path, f"Money catalogue apply job '{jid}' must hold id-token: write permissions."))
        if has_oidc and has_verify and repository.lower() == "sylphxai/repomap":
            hits.append(_row(path, "Repomap verification requires the exact two-scope shared matrix."))
        if has_oidc and has_verify and repository.lower() == "sylphxai/pixzy":
            if not verify_only or not _is_ref_guard(terms, {ref}):
                hits.append(_row(path, "Pixzy verification requires verify_only on master."))
            split_jobs[jid] = job
        if has_oidc and has_verify and verify_only:
            if not _is_dispatch_guard(terms) or "inputs.verify_only == true" not in terms:
                hits.append(_row(path, "Verify requires dispatch and inputs.verify_only == true."))
        if has_oidc and has_apply:
            if verify_only and "inputs.verify_only != true" not in terms:
                hits.append(_row(path, "Apply requires inputs.verify_only != true."))
            if has_verify:
                hits.append(_row(path, f"Money catalogue apply job '{jid}' must not mix apply and verify run commands."))
            env = job.get("env")
            if not isinstance(env, dict) or not isinstance(env.get("ACCESS_NAME"), str) or not access_re.fullmatch(env["ACCESS_NAME"]):
                hits.append(_row(path, f"Money catalogue apply job '{jid}' must set env.ACCESS_NAME matching '*-money-catalogue-(staging|preview|production)'."))
            elif job_if is not False and _is_ref_guard(terms, allowed_refs):
                saw_apply = True
                applies[jid] = env["ACCESS_NAME"]

    if split_jobs:
        if (pairs or set(split_jobs) != {"verify-preview", "verify-production"}
                or not (pair := _ACCESS.split_bindings(split_jobs, repository))):
            hits.append(_row(path, "Expected reciprocal preview and production verification jobs."))
        else:
            pairs.add(pair)
    if verify_only and not pairs:
        hits.append(_row(path, "verify_only requires paired verification jobs."))
    if pairs:
        if any(not _is_ref_guard(_split_top_and(raw_jobs[jid].get("if")), {ref}) for jid in applies):
            hits.append(_row(path, "Apply and verification refs must match."))
        prefix = next(iter(pairs))[0]
        expected = {stage: f"{prefix}-money-catalogue-{stage}" for stage in ("preview", "production")}
        if len(pairs) != 1 or applies != expected:
            hits.append(_row(path, "Money apply jobs must match preview/production verification bindings."))
        if bindings is not None:
            bindings.update(pairs)

    if not saw_apply:
        hits.append(_row(path, f"{path} must invoke scripts/money-catalogue-apply.sh in at least one active protected OIDC job."))
    return hits
