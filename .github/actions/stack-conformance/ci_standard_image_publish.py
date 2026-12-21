"""Strict YAML loader and validator for [ci] image_publish_workflows.

Plane 1 mechanical validation: zero arbitrary run: steps, zero YAML anchors,
aliases, merge keys, or duplicate keys, and strict allowlists on triggers,
permissions, job keys, and protected-ref guards.
"""
from __future__ import annotations

import json
import re
import yaml

RULE_WORKFLOW = "ci-standard-no-adhoc-workflow"
_ATTEST_USES_RE = re.compile(r"actions/attest@[0-9a-f]{40}")
_ALLOWED_TOP_KEYS_NO_WRITE = frozenset({"env", "defaults"})
_ALLOWED_TOP_PERM_VALS = frozenset({"read", "none"})
_ALLOWED_LANE_JOB_KEYS = frozenset({"name", "if", "needs", "uses", "permissions", "with", "secrets", "timeout-minutes"})
_ALLOWED_LANE_PERMS = {"contents": "read", "actions": "read", "packages": "read", "id-token": "write"}
_ALLOWED_ATTEST_JOB_KEYS = frozenset({"name", "needs", "runs-on", "permissions", "steps", "timeout-minutes"})
_ALLOWED_ATTEST_LANE_JOB_KEYS = frozenset({"name", "if", "needs", "uses", "permissions", "with", "timeout-minutes"})
_ALLOWED_ATTEST_PERMS = {"attestations": "write", "id-token": "write", "contents": "read"}
_ALLOWED_ATTEST_STEP_KEYS = frozenset({"name", "id", "uses", "with", "timeout-minutes"})
_GUARD_CLAUSE_RE = re.compile(
    r"(?:github\.ref\s*==\s*'refs/heads/main'"
    r"|github\.ref_protected"
    r"|github\.event\.repository\.private"
    r"|github\.event_name\s*==\s*'(?:push|workflow_dispatch|release)'"
    r"|github\.repository_id\s*==\s*'[0-9]+')"
)


def _row(path: str, reason: str, line: int = 1) -> dict:
    return {"path": path, "line": line, "rule": RULE_WORKFLOW, "reason": reason}


class _StrictSafeLoader(yaml.SafeLoader):
    """Rejects duplicate mapping keys, anchors, aliases, and merge keys."""

    def compose_node(self, parent, index):
        if isinstance(self.peek_event(), yaml.AliasEvent):
            mark = self.peek_event().start_mark
            raise yaml.YAMLError(f"YAML aliases are forbidden (line {mark.line + 1}).")
        node = super().compose_node(parent, index)
        if getattr(self, "_last_anchor", None):
            raise yaml.YAMLError("YAML anchors are forbidden.")
        return node

    def compose_document(self):
        self.anchors = {}
        return super().compose_document()

    def compose_mapping_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden.")
        return super().compose_mapping_node(anchor)

    def compose_sequence_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden.")
        return super().compose_sequence_node(anchor)

    def compose_scalar_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden.")
        return super().compose_scalar_node(anchor)

    def construct_mapping(self, node, deep=False):
        mapping: dict = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise yaml.YAMLError(f"YAML merge key '<<' is forbidden (line {key_node.start_mark.line + 1}).")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, (str, int, float, bool, type(None))):
                raise yaml.YAMLError(f"Unhashable YAML key at line {key_node.start_mark.line + 1}.")
            if key in mapping:
                raise yaml.YAMLError(f"Duplicate YAML mapping key {key!r} (line {key_node.start_mark.line + 1}).")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _valid_protected_ref_guard(expr: object) -> bool:
    if not isinstance(expr, str):
        return False
    norm = " ".join(expr.strip().split())
    if norm.startswith("${{") and norm.endswith("}}"):
        norm = norm[3:-2].strip()
    if not norm or "||" in norm or "!" in norm:
        return False
    parts = [p.strip() for p in norm.split("&&")]
    return bool(parts) and all(_GUARD_CLAUSE_RE.fullmatch(p) for p in parts)


def _needs_set(job: dict) -> set[str]:
    needs = job.get("needs")
    if isinstance(needs, str):
        return {needs}
    if isinstance(needs, list) and all(isinstance(n, str) for n in needs):
        return set(needs)
    return set()


def _depends_on(jobs: dict[str, dict], job_id: str, target: str) -> bool:
    seen, stack = set(), list(_needs_set(jobs.get(job_id, {})))
    while stack:
        cur = stack.pop()
        if cur == target:
            return True
        if cur in seen or cur not in jobs:
            continue
        seen.add(cur)
        stack.extend(_needs_set(jobs[cur]))
    return False


def _extract_triggers(doc: dict, path: str) -> tuple[dict[str, object], list[dict]]:
    if "on" in doc and True in doc:
        return {}, [_row(path, f"{path} must not declare both quoted \"on\" and bare on: keys.")]
    if "on" in doc:
        trig = doc["on"]
    elif True in doc:
        trig = doc[True]
    else:
        return {}, [_row(path, f"{path} must declare an 'on:' trigger block.")]
    if isinstance(trig, dict):
        bad = [k for k in trig if not isinstance(k, str)]
        if bad:
            return {}, [_row(path, f"{path} trigger keys must be strings (found: {bad!r}).")]
        return trig, []
    if isinstance(trig, list):
        if not trig or not all(isinstance(e, str) for e in trig):
            return {}, [_row(path, f"{path} trigger list must contain non-empty strings.")]
        return {e: None for e in trig}, []
    if isinstance(trig, str) and trig.strip():
        return {trig: None}, []
    return {}, [_row(path, f"{path} has invalid 'on:' trigger declaration.")]


def validate_image_publish_names(ci_cfg: dict, policy: dict) -> tuple[list[str], list[dict]]:
    img_pol = policy.get("image_publish_policy", {})
    img_key = img_pol.get("manifest_key", "image_publish_workflows")
    raw_imgs = ci_cfg.get(img_key)
    if raw_imgs is None:
        return [], []
    if not isinstance(raw_imgs, list):
        return [], [_row("sylphx.toml", f"[ci] {img_key} must be a list of workflow filenames.")]
    name_pats = [re.compile(pat) for pat in img_pol.get("allowed_name_patterns", [])]
    valid: list[str] = []
    seen: set[str] = set()
    errors: list[dict] = []
    for item in raw_imgs:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            errors.append(_row("sylphx.toml", f"[ci] {img_key} entry {item!r} must be a non-empty trimmed filename."))
            continue
        if "/" in item or "\\" in item or ".." in item or not any(p.fullmatch(item) for p in name_pats):
            errors.append(_row("sylphx.toml", f"Image publish workflow {item!r} violates allowed filename patterns (*-image.yml, vcs-bench-tools.yml, docker-publish.yml)."))
            continue
        if item in seen:
            errors.append(_row("sylphx.toml", f"Duplicate entry '{item}' in [ci] {img_key}."))
            continue
        seen.add(item)
        valid.append(item)
    return valid, errors


def check_image_publish_workflow(path: str, text: str, policy: dict) -> list[dict]:
    img_pol = policy.get("image_publish_policy", {})
    lane_re = re.compile(img_pol.get("lane_ref_pattern", r"SylphxAI/\.github/\.github/workflows/image-lane\.yml@(?:main|[0-9a-f]{40})"))
    attest_lane_re = re.compile(img_pol.get("attest_lane_ref_pattern", r"SylphxAI/\.github/\.github/workflows/image-attest-lane\.yml@(?:main|[0-9a-f]{40})"))
    allowed_trigs = set(img_pol.get("allowed_triggers", ["push", "workflow_dispatch", "release"]))
    try:
        doc = yaml.load(text, Loader=_StrictSafeLoader)
    except yaml.YAMLError as exc:
        return [_row(path, f"Invalid or disallowed YAML in {path}: {exc}")]
    if not isinstance(doc, dict):
        return [_row(path, f"{path} must be a YAML mapping.")]
    hits: list[dict] = []
    for bad_top in sorted(_ALLOWED_TOP_KEYS_NO_WRITE & set(doc)):
        hits.append(_row(path, f"{path} top-level '{bad_top}' is forbidden in image_publish_workflows."))
    top_perms = doc.get("permissions")
    if top_perms is not None:
        if not isinstance(top_perms, dict) or any(not isinstance(k, str) or v not in _ALLOWED_TOP_PERM_VALS for k, v in top_perms.items()):
            hits.append(_row(path, f"{path} top-level permissions must be a read/none mapping (no write-all or write scopes)."))
    on_map, trig_errs = _extract_triggers(doc, path)
    hits.extend(trig_errs)
    for ev in sorted(on_map):
        if ev not in allowed_trigs:
            hits.append(_row(path, f"{path} trigger '{ev}' is forbidden in image_publish_workflows (allowed: {', '.join(sorted(allowed_trigs))})."))
    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, dict) or not raw_jobs:
        return hits + [_row(path, f"{path} must declare a non-empty top-level 'jobs' mapping.")]
    jobs: dict[str, dict] = {}
    for jid, job in raw_jobs.items():
        if not isinstance(jid, str) or not isinstance(job, dict):
            hits.append(_row(path, f"Job {jid!r} must be a YAML mapping."))
        else:
            jobs[jid] = job
    lane_jobs: set[str] = set()
    other_jobs: dict[str, dict] = {}
    for jid, job in jobs.items():
        if (coe := job.get("continue-on-error")) is not None and str(coe).strip().lower() != "false":
            hits.append(_row(path, f"Job '{jid}' must not set continue-on-error ({coe!r})."))
        if "-merge" in json.dumps(job.get("runs-on", "")).lower():
            hits.append(_row(path, f"Job '{jid}' uses retired '-merge' alias; use canonical sylphx-linux-large."))
        uses = job.get("uses")
        if isinstance(uses, str) and lane_re.fullmatch(uses):
            lane_jobs.add(jid)
            if extra_keys := sorted(set(job) - _ALLOWED_LANE_JOB_KEYS):
                hits.append(_row(path, f"Image-lane job '{jid}' has disallowed key(s): {', '.join(extra_keys)}."))
            if "if" in job and not _valid_protected_ref_guard(job["if"]):
                hits.append(_row(path, f"Image-lane job '{jid}' has disallowed if: expression; only strict protected-main guard predicates are allowed."))
            perms = job.get("permissions")
            if perms is not None and (not isinstance(perms, dict) or any(_ALLOWED_LANE_PERMS.get(k) != v for k, v in perms.items())):
                hits.append(_row(path, f"Image-lane job '{jid}' permissions exceed the image-lane allowlist."))
        else:
            other_jobs[jid] = job
    if not lane_jobs:
        hits.append(_row(path, f"{path} must invoke SylphxAI/.github/.github/workflows/image-lane.yml@main (or pinned 40-hex SHA)."))
    for jid, job in other_jobs.items():
        uses = job.get("uses")
        perms = job.get("permissions")
        if isinstance(uses, str) and attest_lane_re.fullmatch(uses):
            extra_keys = sorted(set(job) - _ALLOWED_ATTEST_LANE_JOB_KEYS)
            if extra_keys:
                hits.append(_row(path, f"Attestation lane job '{jid}' has disallowed key(s): {', '.join(extra_keys)}."))
            if "if" in job and not _valid_protected_ref_guard(job["if"]):
                hits.append(_row(path, f"Attestation lane job '{jid}' has disallowed if: expression; only strict protected-main guard predicates are allowed."))
            if (not isinstance(perms, dict) or perms.get("attestations") != "write"
                    or any(_ALLOWED_ATTEST_PERMS.get(k) != v for k, v in perms.items())):
                hits.append(_row(path, f"Attestation lane job '{jid}' permissions must be a subset of {_ALLOWED_ATTEST_PERMS} containing attestations: write."))
        else:
            extra_keys = sorted(set(job) - _ALLOWED_ATTEST_JOB_KEYS)
            if extra_keys:
                hits.append(_row(path, f"Attestation job '{jid}' has disallowed key(s): {', '.join(extra_keys)}."))
            if (not isinstance(perms, dict) or perms.get("attestations") != "write"
                    or any(_ALLOWED_ATTEST_PERMS.get(k) != v for k, v in perms.items())):
                hits.append(_row(path, f"Attestation job '{jid}' permissions must be a subset of {_ALLOWED_ATTEST_PERMS} containing attestations: write."))
            steps = job.get("steps")
            if (not isinstance(steps, list) or not steps
                    or not all(isinstance(s, dict) and set(s) <= _ALLOWED_ATTEST_STEP_KEYS
                               and isinstance(s.get("uses"), str) and _ATTEST_USES_RE.fullmatch(s["uses"])
                               for s in steps)):
                hits.append(_row(path, f"Attestation job '{jid}' steps must consist exclusively of actions/attest@<40-hex> steps (no run: or arbitrary actions)."))
        if not any(_depends_on(jobs, jid, lj) for lj in lane_jobs):
            hits.append(_row(path, f"Attestation job '{jid}' must depend on an image-lane.yml caller job."))
    return hits


def validate_broker_publish_names(ci_cfg: dict, policy: dict) -> tuple[list[str], list[dict]]:
    pol = policy.get("broker_publish_policy", {})
    key = pol.get("manifest_key", "broker_publish_workflows")
    raw = ci_cfg.get(key)
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [_row("sylphx.toml", f"[ci] {key} must be a list of workflow filenames.")]
    pats = [re.compile(p) for p in pol.get("allowed_name_patterns", [])]
    valid: list[str] = []
    seen: set[str] = set()
    errors: list[dict] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            errors.append(_row("sylphx.toml", f"[ci] {key} entry {item!r} must be a non-empty trimmed filename."))
            continue
        if "/" in item or "\\" in item or ".." in item or not any(p.fullmatch(item) for p in pats):
            errors.append(_row("sylphx.toml", f"Broker publish workflow {item!r} violates allowed filename patterns (publish-sdks.yml)."))
            continue
        if item in seen:
            errors.append(_row("sylphx.toml", f"Duplicate entry '{item}' in [ci] {key}."))
            continue
        seen.add(item)
        valid.append(item)
    return valid, errors


_SETUP_NODE_RE = re.compile(r"actions/setup-node@[0-9a-f]{40}")
_LITERAL_FALSY = frozenset({"", "false", "0", "''", '""', "null", "!true", "! true"})


def _is_literal_falsy(val: object) -> bool:
    if val is None or val is False or val == 0:
        return True
    if not isinstance(val, str):
        return False
    norm = " ".join(val.strip().split())
    if norm.startswith("${{") and norm.endswith("}}"):
        norm = norm[3:-2].strip()
    return norm.lower() in _LITERAL_FALSY


def _is_allowed_perm_map(perms: object, allow: dict[str, str]) -> bool:
    return isinstance(perms, dict) and all(
        isinstance(k, str) and isinstance(v, str) and allow.get(k) == v
        for k, v in perms.items()
    )


def check_broker_publish_workflow(path: str, text: str, policy: dict) -> list[dict]:
    pol = policy.get("broker_publish_policy", {})
    broker_ref = pol.get("required_broker_action", "SylphxAI/.github/.github/actions/broker-write-token@main")
    allowed_trigs = set(pol.get("allowed_triggers", ["workflow_dispatch"]))
    broker_perms = pol.get("allowed_broker_job_permissions", {"contents": "read", "actions": "read", "id-token": "write"})
    npm_perms = pol.get("allowed_npm_package_job_permissions", {"contents": "read", "actions": "read", "packages": "write"})
    try:
        doc = yaml.load(text, Loader=_StrictSafeLoader)
    except yaml.YAMLError as exc:
        return [_row(path, f"Invalid or disallowed YAML in {path}: {exc}")]
    if not isinstance(doc, dict):
        return [_row(path, f"{path} must be a YAML mapping.")]
    hits: list[dict] = []
    for bad_top in sorted(_ALLOWED_TOP_KEYS_NO_WRITE & set(doc)):
        hits.append(_row(path, f"{path} top-level '{bad_top}' is forbidden in broker_publish_workflows."))
    if "permissions" not in doc:
        hits.append(_row(path, f"{path} must explicitly declare top-level 'permissions' (read/none mapping or {{}})."))
    else:
        top_perms = doc["permissions"]
        if not isinstance(top_perms, dict) or any(not isinstance(k, str) or v not in _ALLOWED_TOP_PERM_VALS for k, v in top_perms.items()):
            hits.append(_row(path, f"{path} top-level permissions must be a read/none mapping (no write-all, null, or write scopes)."))
    on_map, trig_errs = _extract_triggers(doc, path)
    hits.extend(trig_errs)
    for ev in sorted(on_map):
        if ev not in allowed_trigs:
            hits.append(_row(path, f"{path} trigger '{ev}' is forbidden in broker_publish_workflows (allowed: {', '.join(sorted(allowed_trigs))})."))
    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, dict) or not raw_jobs:
        return hits + [_row(path, f"{path} must declare a non-empty top-level 'jobs' mapping.")]
    saw_broker = False
    for jid, job in raw_jobs.items():
        if not isinstance(jid, str) or not isinstance(job, dict):
            hits.append(_row(path, f"Job {jid!r} must be a YAML mapping."))
            continue
        if "uses" in job or "secrets" in job:
            hits.append(_row(path, f"Job '{jid}' must not use reusable 'uses:' or 'secrets:' in broker_publish_workflows."))
        if (coe := job.get("continue-on-error")) is not None and str(coe).strip().lower() != "false":
            hits.append(_row(path, f"Job '{jid}' must not set continue-on-error ({coe!r})."))
        if "-merge" in json.dumps(job.get("runs-on", "")).lower():
            hits.append(_row(path, f"Job '{jid}' uses retired '-merge' alias; use canonical sylphx-linux-large."))
        steps = job.get("steps")
        if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
            hits.append(_row(path, f"Job '{jid}' must declare a non-empty list of step mappings."))
            continue
        has_broker_step = False
        has_active_broker = False
        for idx, step in enumerate(steps, 1):
            if (scoe := step.get("continue-on-error")) is not None and str(scoe).strip().lower() != "false":
                hits.append(_row(path, f"Job '{jid}' step #{idx} must not set continue-on-error ({scoe!r})."))
            if step.get("uses") == broker_ref:
                has_broker_step = True
                if "if" in step and _is_literal_falsy(step["if"]):
                    hits.append(_row(path, f"Job '{jid}' broker step #{idx} has falsy if: guard ({step['if']!r})."))
                else:
                    has_active_broker = True
        if has_broker_step and "if" in job and _is_literal_falsy(job["if"]):
            hits.append(_row(path, f"Broker job '{jid}' has falsy if: guard ({job['if']!r})."))
        elif has_active_broker:
            saw_broker = True
        has_gh_npm = any(
            isinstance(s.get("uses"), str) and _SETUP_NODE_RE.fullmatch(s["uses"])
            and isinstance(s.get("with"), dict) and s["with"].get("registry-url") == "https://npm.pkg.github.com"
            for s in steps
        )
        if "permissions" in job:
            jperms = job["permissions"]
            if has_broker_step:
                ok_perms = _is_allowed_perm_map(jperms, broker_perms)
                desc = f"broker job allowlist {broker_perms}"
            elif has_gh_npm:
                ok_perms = _is_allowed_perm_map(jperms, npm_perms)
                desc = f"GitHub Packages npm allowlist {npm_perms}"
            else:
                ok_perms = isinstance(jperms, dict) and all(isinstance(k, str) and v in _ALLOWED_TOP_PERM_VALS for k, v in jperms.items())
                desc = "read/none mapping"
            if not ok_perms:
                hits.append(_row(path, f"Job '{jid}' permissions must be a strict {desc} (got {jperms!r})."))
    if not saw_broker:
        hits.append(_row(path, f"{path} must invoke {broker_ref} in at least one active job step."))
    return hits


def validate_crates_publish_names(ci_cfg: dict, policy: dict) -> tuple[list[str], list[dict]]:
    pol = policy.get("crates_publish_policy", {})
    key = pol.get("manifest_key", "crates_publish_workflows")
    raw = ci_cfg.get(key)
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [_row("sylphx.toml", f"[ci] {key} must be a list of workflow filenames.")]
    pats = [re.compile(p) for p in pol.get("allowed_name_patterns", [])]
    valid: list[str] = []
    seen: set[str] = set()
    errors: list[dict] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            errors.append(_row("sylphx.toml", f"[ci] {key} entry {item!r} must be a non-empty trimmed filename."))
            continue
        if "/" in item or "\\" in item or ".." in item or not any(p.fullmatch(item) for p in pats):
            errors.append(_row("sylphx.toml", f"Crates publish workflow {item!r} violates allowed filename patterns (publish.yml)."))
            continue
        if item in seen:
            errors.append(_row("sylphx.toml", f"Duplicate entry '{item}' in [ci] {key}."))
            continue
        seen.add(item)
        valid.append(item)
    return valid, errors


def _has_exact_environment(job: dict, req_env: str) -> bool:
    env = job.get("environment")
    if isinstance(env, str):
        return env == req_env
    return isinstance(env, dict) and set(env) == {"name"} and env.get("name") == req_env


def _valid_crates_push(push_cfg: object) -> bool:
    if not isinstance(push_cfg, dict) or not (set(push_cfg) <= {"branches", "tags", "paths", "paths-ignore"}):
        return False
    branches, tags = push_cfg.get("branches"), push_cfg.get("tags")
    if branches is None and tags is None:
        return False
    ok_b = branches is None or (isinstance(branches, list) and bool(branches) and all(isinstance(b, str) and b == "main" for b in branches))
    ok_t = tags is None or (
        isinstance(tags, list) and bool(tags)
        and all(isinstance(t, str) and re.fullmatch(r"v[A-Za-z0-9._*-]+", t) is not None and "**" not in t for t in tags)
    )
    return ok_b and ok_t


def check_crates_publish_workflow(path: str, text: str, policy: dict) -> list[dict]:
    pol = policy.get("crates_publish_policy", {})
    auth_re = re.compile(pol.get("auth_action_pattern", r"rust-lang/crates-io-auth-action@[0-9a-f]{40}"))
    req_env = str(pol.get("required_environment", "crates-io"))
    allowed_trigs = set(pol.get("allowed_triggers", ["push", "workflow_dispatch"]))
    crates_perms = pol.get("allowed_crates_job_permissions", {"contents": "read", "id-token": "write"})
    try:
        doc = yaml.load(text, Loader=_StrictSafeLoader)
    except yaml.YAMLError as exc:
        return [_row(path, f"Invalid or disallowed YAML in {path}: {exc}")]
    if not isinstance(doc, dict):
        return [_row(path, f"{path} must be a YAML mapping.")]
    hits: list[dict] = []
    for bad_top in sorted(_ALLOWED_TOP_KEYS_NO_WRITE & set(doc)):
        hits.append(_row(path, f"{path} top-level '{bad_top}' is forbidden in crates_publish_workflows."))
    if "permissions" not in doc:
        hits.append(_row(path, f"{path} must explicitly declare top-level 'permissions' (read/none mapping or {{}})."))
    else:
        top_perms = doc["permissions"]
        if not isinstance(top_perms, dict) or any(not isinstance(k, str) or not isinstance(v, str) or v not in _ALLOWED_TOP_PERM_VALS for k, v in top_perms.items()):
            hits.append(_row(path, f"{path} top-level permissions must be a read/none mapping (no write-all, null, or write scopes)."))
    on_map, trig_errs = _extract_triggers(doc, path)
    hits.extend(trig_errs)
    for ev in sorted(on_map):
        if ev not in allowed_trigs:
            hits.append(_row(path, f"{path} trigger '{ev}' is forbidden in crates_publish_workflows (allowed: {', '.join(sorted(allowed_trigs))})."))
    if "push" in on_map and not _valid_crates_push(on_map["push"]):
        hits.append(_row(path, f"{path} 'push' trigger must restrict branches to [main] and/or tags to v* (no wildcard/bare push)."))
    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, dict) or not raw_jobs:
        return hits + [_row(path, f"{path} must declare a non-empty top-level 'jobs' mapping.")]
    saw_auth = False
    for jid, job in raw_jobs.items():
        if not isinstance(jid, str) or not isinstance(job, dict):
            hits.append(_row(path, f"Job {jid!r} must be a YAML mapping."))
            continue
        if "uses" in job or "secrets" in job:
            hits.append(_row(path, f"Job '{jid}' must not use reusable 'uses:' or 'secrets:' in crates_publish_workflows."))
        if (coe := job.get("continue-on-error")) is not None and str(coe).strip().lower() != "false":
            hits.append(_row(path, f"Job '{jid}' must not set continue-on-error ({coe!r})."))
        if "-merge" in json.dumps(job.get("runs-on", ""), default=str).lower():
            hits.append(_row(path, f"Job '{jid}' uses retired '-merge' alias; use canonical sylphx-linux-large."))
        steps = job.get("steps")
        if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
            hits.append(_row(path, f"Job '{jid}' must declare a non-empty list of step mappings."))
            continue
        has_auth_step = has_active_auth = False
        for idx, step in enumerate(steps, 1):
            if (scoe := step.get("continue-on-error")) is not None and str(scoe).strip().lower() != "false":
                hits.append(_row(path, f"Job '{jid}' step #{idx} must not set continue-on-error ({scoe!r})."))
            uses = step.get("uses")
            if isinstance(uses, str) and auth_re.fullmatch(uses):
                has_auth_step = True
                if "if" in step and _is_literal_falsy(step["if"]):
                    hits.append(_row(path, f"Job '{jid}' crates auth step #{idx} has falsy if: guard ({step['if']!r})."))
                else:
                    has_active_auth = True
        env_ok = _has_exact_environment(job, req_env)
        if has_auth_step and not env_ok:
            hits.append(_row(path, f"Crates publish job '{jid}' must bind environment: '{req_env}'."))
        if has_auth_step and "if" in job and _is_literal_falsy(job["if"]):
            hits.append(_row(path, f"Crates publish job '{jid}' has falsy if: guard ({job['if']!r})."))
        elif has_active_auth and env_ok:
            saw_auth = True
        if "permissions" in job:
            jperms = job["permissions"]
            if has_active_auth and env_ok and not ("if" in job and _is_literal_falsy(job["if"])):
                ok_perms = (
                    isinstance(jperms, dict)
                    and all(isinstance(k, str) and isinstance(v, str) and (crates_perms.get(k) == v or (k == "contents" and v == "read")) for k, v in jperms.items())
                    and (jperms.get("contents") != "write" or jperms.get("id-token") == "write")
                )
                desc = f"crates publish job allowlist {crates_perms} (or contents: read; contents: write requires id-token: write)"
            else:
                ok_perms = isinstance(jperms, dict) and all(
                    isinstance(k, str) and isinstance(v, str) and v in _ALLOWED_TOP_PERM_VALS
                    for k, v in jperms.items()
                )
                desc = "read/none mapping"
            if not ok_perms:
                hits.append(_row(path, f"Job '{jid}' permissions must be a strict {desc} (got {jperms!r})."))
    if not saw_auth:
        hits.append(_row(path, f"{path} must invoke pinned rust-lang/crates-io-auth-action@<40-hex> in an active environment: '{req_env}' job."))
    return hits
