"""Strict positive-allowlist validator for optional class `deep_verify` (`deep-verify.yml`).

Ensures caller repositories declaring `[ci] classes = ["deep_verify"]` delegate
non-blocking deep verification strictly to `SylphxAI/.github/.github/workflows/async-deep-verify.yml` (`@main` or a full 40-hex commit SHA)
(and optionally `SylphxAI/.github/.github/actions/exam-room-guard@main`) with
read-only permissions and zero arbitrary inline shell commands.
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


_IP = _load("ci_std_ip_for_dv", "ci_standard_image_publish.py")
_MC = _load("ci_std_mc_for_dv", "ci_standard_money_catalogue.py")

_row = _IP._row

ASYNC_DEEP_VERIFY_USES = "SylphxAI/.github/.github/workflows/async-deep-verify.yml@main"
ASYNC_DEEP_VERIFY_REF_RE = re.compile(
    r"^SylphxAI/\.github/\.github/workflows/async-deep-verify\.yml@(?:main|[0-9a-f]{40})$"
)
EXAM_ROOM_USES = "SylphxAI/.github/.github/actions/exam-room-guard@main"
EXAM_ROOM_REF_RE = re.compile(
    r"^SylphxAI/\.github/\.github/actions/exam-room-guard@(?:main|[0-9a-f]{40})$"
)
CHECKOUT_PIN_RE = re.compile(r"^actions/checkout@[0-9a-f]{40}$")
ALLOWED_TOP_KEYS = frozenset({"name", "on", "permissions", "concurrency", "jobs"})
ALLOWED_TRIGGERS = frozenset({"push", "schedule", "workflow_dispatch"})
ALLOWED_CALL_JOB_KEYS = frozenset({"name", "if", "uses", "with", "permissions", "secrets"})
ALLOWED_CALL_SECRETS = frozenset({"PRIVATE_CARGO_TOKEN", "SYLPHX_BUILDER_PRIVATE_KEY"})
ALLOWED_GUARD_JOB_KEYS = frozenset({"name", "if", "runs-on", "timeout-minutes", "permissions", "steps"})
ALLOWED_STEP_KEYS = frozenset({"name", "if", "uses", "with"})
ALLOWED_PERMS_DICTS = ({"contents": "read"}, {})


def _check_call_secrets(secrets: object, job_id: str, path: str) -> list[dict]:
    if not isinstance(secrets, dict) or not secrets:
        return [_row(path, f"Job '{job_id}' secrets must be a non-empty mapping of allowlisted secret names (never 'inherit').")]
    hits: list[dict] = []
    for key, value in sorted(secrets.items(), key=lambda kv: str(kv[0])):
        if key not in ALLOWED_CALL_SECRETS:
            hits.append(_row(path, f"Job '{job_id}' secret '{key}' is disallowed (allowed: {', '.join(sorted(ALLOWED_CALL_SECRETS))})."))
        elif value != f"${{{{ secrets.{key} }}}}":
            hits.append(_row(path, f"Job '{job_id}' secret '{key}' must strictly forward ${{{{ secrets.{key} }}}}."))
    return hits


def _check_perms(perms: object, label: str, path: str) -> list[dict]:
    if perms not in ALLOWED_PERMS_DICTS:
        return [_row(path, f"{label} permissions must be strictly {{}} or {{'contents': 'read'}} (got {perms!r}).")]
    return []


def _check_guard_job(job_id: str, job: dict, path: str) -> list[dict]:
    hits: list[dict] = []
    if extra := sorted(set(job) - ALLOWED_GUARD_JOB_KEYS, key=str):
        hits.append(_row(path, f"Job '{job_id}' has disallowed key(s): {', '.join(extra)}."))
    if "permissions" in job:
        hits.extend(_check_perms(job["permissions"], f"Job '{job_id}'", path))
    steps = job.get("steps")
    if not isinstance(steps, list) or not steps:
        return hits + [_row(path, f"Job '{job_id}' must declare non-empty steps invoking {EXAM_ROOM_USES}.")]
    saw_guard = False
    for idx, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            hits.append(_row(path, f"Job '{job_id}' step #{idx} must be a YAML mapping."))
            continue
        if extra := sorted(set(step) - ALLOWED_STEP_KEYS, key=str):
            hits.append(_row(path, f"Job '{job_id}' step #{idx} has disallowed key(s): {', '.join(extra)}."))
        uses = step.get("uses")
        if not isinstance(uses, str):
            hits.append(_row(path, f"Job '{job_id}' step #{idx} must use a pinned actions/checkout or {EXAM_ROOM_USES}."))
        elif EXAM_ROOM_REF_RE.fullmatch(uses):
            saw_guard = True
        elif CHECKOUT_PIN_RE.fullmatch(uses):
            with_map = step.get("with")
            if not isinstance(with_map, dict) or with_map.get("persist-credentials") is not False:
                hits.append(_row(path, f"Job '{job_id}' checkout step #{idx} must set with.persist-credentials: false."))
        else:
            hits.append(_row(path, f"Job '{job_id}' step #{idx} uses disallowed action {uses!r}."))
    if not saw_guard:
        hits.append(_row(path, f"Job '{job_id}' must invoke {EXAM_ROOM_USES}."))
    return hits


def check_deep_verify_workflow(path: str, text: str) -> list[dict]:
    try:
        doc = yaml.load(text, Loader=_MC._StrictYaml12Loader)
    except yaml.YAMLError as exc:
        return [_row(path, f"Invalid or disallowed YAML in {path}: {exc}")]
    if not isinstance(doc, dict):
        return [_row(path, f"{path} must be a YAML mapping.")]

    hits: list[dict] = []
    if extra_top := sorted(set(doc) - ALLOWED_TOP_KEYS, key=str):
        hits.append(_row(path, f"{path} has disallowed top-level key(s): {', '.join(map(str, extra_top))}."))
    if "permissions" not in doc:
        hits.append(_row(path, f"{path} must explicitly declare top-level permissions: {{contents: read}} or {{}}."))
    else:
        hits.extend(_check_perms(doc["permissions"], path, path))
    on_map, trig_errs = _IP._extract_triggers(doc, path)
    hits.extend(trig_errs)
    if not on_map:
        hits.append(_row(path, f"{path} must declare push, schedule, and/or workflow_dispatch trigger."))
    for ev in sorted(on_map, key=str):
        if ev not in ALLOWED_TRIGGERS:
            hits.append(_row(path, f"{path} trigger '{ev}' is forbidden in deep-verify.yml (allowed: {', '.join(sorted(ALLOWED_TRIGGERS))})."))

    conc = doc.get("concurrency")
    pr_only_cancel = "${{ github.event_name == 'pull_request' }}"
    allowed_cancel = (pr_only_cancel,) if "push" in on_map else (True, pr_only_cancel)
    if not isinstance(conc, dict) or conc.get("cancel-in-progress") not in allowed_cancel:
        if "push" in on_map:
            hits.append(_row(path, f"{path} with 'push' trigger must set concurrency.cancel-in-progress: {pr_only_cancel} (never true on trunk push)."))
        else:
            hits.append(_row(path, f"{path} must declare top-level concurrency with cancel-in-progress: true or {pr_only_cancel}."))

    raw_jobs = doc.get("jobs")
    if not isinstance(raw_jobs, dict) or not raw_jobs:
        return hits + [_row(path, f"{path} must declare a non-empty jobs mapping.")]

    saw_async = False
    for job_id, job in raw_jobs.items():
        if not isinstance(job, dict):
            hits.append(_row(path, f"Job '{job_id}' must be a YAML mapping."))
            continue
        if "uses" in job:
            if extra := sorted(set(job) - ALLOWED_CALL_JOB_KEYS, key=str):
                hits.append(_row(path, f"Job '{job_id}' has disallowed key(s): {', '.join(extra)}."))
            if "permissions" in job:
                hits.extend(_check_perms(job["permissions"], f"Job '{job_id}'", path))
            if "secrets" in job:
                hits.extend(_check_call_secrets(job["secrets"], str(job_id), path))
            if not isinstance(job.get("uses"), str) or not ASYNC_DEEP_VERIFY_REF_RE.fullmatch(job["uses"]):
                hits.append(_row(path, f"Job '{job_id}' must delegate strictly to {ASYNC_DEEP_VERIFY_USES} (or a full 40-hex commit SHA), got {job.get('uses')!r}."))
            else:
                saw_async = True
        else:
            hits.extend(_check_guard_job(str(job_id), job, path))
    if not saw_async:
        hits.append(_row(path, f"{path} must include at least one job calling {ASYNC_DEEP_VERIFY_USES}."))
    return hits
