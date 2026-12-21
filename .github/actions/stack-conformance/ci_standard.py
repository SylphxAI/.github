#!/usr/bin/env python3
"""Universal Company-Wide 5-Gate Proof-Grade CI Standard conformance checker.

Offline, Git-tree-backed enforcement of policy/ci-5-gate-standard.json.
Plane 1 mechanical rules only; semantic soundness (hollow mocks, circular
proofs, business logic) requires an independent zero-context LLM Red-Team
gate (Builder != Judge; PR stays --draft until PASS).
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timezone
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tomllib

def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_HERE = Path(__file__).parent
_SC = _load_mod("ci_standard_scanners", _HERE / "ci_standard_scanners.py")
_IP = _load_mod("ci_standard_image_publish", _HERE / "ci_standard_image_publish.py")
_MC = _load_mod("ci_standard_money_catalogue", _HERE / "ci_standard_money_catalogue.py")
_RC = _load_mod("ci_standard_rust_check", _HERE / "ci_standard_rust_check.py")
_CC = _load_mod("ci_std_concurrency", _HERE.parent / "workflow-lint/concurrency_group.py")

POLICY_PATH = Path(__file__).resolve().parents[3] / "policy/ci-5-gate-standard.json"
WORKFLOW_DIR = ".github/workflows/"
RULE_WORKFLOW = "ci-standard-no-adhoc-workflow"
RULE_STRUCTURE = "ci-standard-5-gate-structure"
RULE_FORMAL = "ci-standard-formal-proofs"
RULE_LEAN = _SC.RULE_LEAN
RULE_RLS_ROLE = _SC.RULE_RLS_ROLE
RULE_IGNORE = _SC.RULE_IGNORE
_SKIP_PARTS = frozenset({"docs", "doc", "fixtures", "__fixtures__", "__tests__", "testdata", "vendor", "third_party"})
_SELF_PATHS = (".github/actions/stack-conformance/", "tests/test_ci_standard.py", "tests/test_rust_ci_postgres.py", "policy/ci-5-gate-standard.json")
_ROLE_CODE_EXTS = frozenset({".sh", ".sql", ".rs", ".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".toml", ".yml", ".yaml"})

strip_lean_comments_and_strings = _SC.strip_lean_comments_and_strings


def load_policy(path: Path = POLICY_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def audit_lean_axioms(text: str, declared_theorems: set[str], allowed: frozenset[str] | None = None) -> list[str]:
    if allowed is None:
        allowed = frozenset(load_policy()["gates"]["formal-proofs"]["allowed_axioms"])
    return _SC.audit_lean_axioms(text, declared_theorems, allowed)


def _row(path: str, rule: str, reason: str, line: int = 1) -> dict:
    return {"path": path, "line": line, "rule": rule, "reason": reason}


def _skip_code(path: str) -> bool:
    if any(path.startswith(p) for p in _SELF_PATHS):
        return True
    return bool({p.lower() for p in PurePosixPath(path).parts[:-1]} & _SKIP_PARTS)


def _parse_ignore_registry(tree, paths, policy: dict, today: date) -> tuple[dict[tuple[str, str], dict], list[dict]]:
    reg_cfg = policy["ignore_registry"]
    reg_path, max_ttl = reg_cfg["path"], int(reg_cfg["max_ttl_days"])
    if reg_path not in paths:
        return {}, []
    raw = tree.read(reg_path, encoding_errors="replace") or ""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, [_row(reg_path, RULE_IGNORE, f"Invalid JSON in {reg_path}: {exc}")]
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return {}, [_row(reg_path, RULE_IGNORE, f"{reg_path} must define an 'entries' array.")]
    registry, errors = {}, []
    for idx, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            errors.append(_row(reg_path, RULE_IGNORE, f"Entry #{idx} must be an object.")); continue
        p, fn = str(entry.get("path", "")).strip(), str(entry.get("test", "")).strip()
        reason = str(entry.get("reason", "")).strip()
        rev, exp = str(entry.get("reviewed_at", "")).strip(), str(entry.get("expires_at", "")).strip()
        if not (p and fn and reason and rev and exp):
            errors.append(_row(reg_path, RULE_IGNORE, f"Entry #{idx} requires path, test, reason, reviewed_at, and expires_at.")); continue
        if fn == "*":
            errors.append(_row(reg_path, RULE_IGNORE, f"Entry '{p}::*' wildcard is forbidden; name each ignored test function explicitly.")); continue
        try:
            rev_d, exp_d = date.fromisoformat(rev), date.fromisoformat(exp)
        except ValueError:
            errors.append(_row(reg_path, RULE_IGNORE, f"Entry '{p}::{fn}' has invalid ISO date.")); continue
        if rev_d > today:
            errors.append(_row(reg_path, RULE_IGNORE, f"Entry '{p}::{fn}' reviewed_at {rev} is in the future.")); continue
        ttl = (exp_d - rev_d).days
        if ttl <= 0 or ttl > max_ttl:
            errors.append(_row(reg_path, RULE_IGNORE, f"Entry '{p}::{fn}' TTL {ttl}d outside 1..={max_ttl}d.")); continue
        if exp_d < today:
            errors.append(_row(reg_path, RULE_IGNORE, f"Entry '{p}::{fn}' expired on {exp}; run it in CI or delete it.")); continue
        registry[(p, fn)] = entry
    return registry, errors


def _read_sylphx_ci_config(tree, paths) -> tuple[dict, list[dict]]:
    if "sylphx.toml" not in paths:
        return {}, []
    text = tree.read("sylphx.toml", encoding_errors="replace") or ""
    try:
        data = tomllib.loads(text)
    except ValueError as exc:
        return {}, [_row("sylphx.toml", RULE_STRUCTURE, f"Invalid sylphx.toml (fail closed): {exc}")]
    ci = data.get("ci")
    return (ci if isinstance(ci, dict) else {}), []


def _added_line_numbers(old_text: str, new_text: str) -> set[int]:
    old_counts = Counter(old_text.splitlines())
    added: set[int] = set()
    for lineno, line in enumerate(new_text.splitlines(), 1):
        if old_counts[line] > 0:
            old_counts[line] -= 1
        else:
            added.add(lineno)
    return added


def _resolve_mode_and_allowlist(repository: str, ci_cfg: dict, policy: dict, mode_override: str | None) -> tuple[str, set[str], bool, list[str], list[str], list[str], list[dict]]:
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

    v_imgs, e1 = _IP.validate_image_publish_names(ci_cfg, policy)
    v_brk, e2 = _IP.validate_broker_publish_names(ci_cfg, policy)
    v_crt, e3 = _IP.validate_crates_publish_names(ci_cfg, policy)
    v_mc, e4 = _MC.validate_money_catalogue_names(ci_cfg, policy)
    v_rc, e5 = _RC.validate_rust_check_names(ci_cfg, policy)
    for lbl, cur_set, others in (
        ("money_catalogue_workflows", set(v_mc), ("image_publish_workflows", "broker_publish_workflows", "crates_publish_workflows", "rust_check_workflows")),
        ("rust_check_workflows", set(v_rc), ("image_publish_workflows", "broker_publish_workflows", "crates_publish_workflows", "money_catalogue_workflows")),
    ):
        for ok in (others if cur_set else ()):
            if isinstance(other := ci_cfg.get(ok), list):
                for dup in sorted(cur_set & {x.strip() for x in other if isinstance(x, str)}, key=str):
                    e4.append(_row("sylphx.toml", RULE_WORKFLOW, f"Workflow '{dup}' cannot be cross-declared in {lbl} and {ok}."))
    errors.extend([*e1, *e2, *e3, *e4, *e5])
    if mode in {"enforce", "staged"}:
        allowed.update([*v_imgs, *v_brk, *v_crt, *v_mc, *v_rc])
    return mode, allowed, formal_required, v_imgs, v_brk, v_crt, errors


def _workflow_entries(paths) -> list[str]:
    return sorted(p for p in paths if p.startswith(WORKFLOW_DIR) and "/" not in p[len(WORKFLOW_DIR):])


def _needs_set(job: dict) -> set[str]:
    needs = job.get("needs")
    return {needs} if isinstance(needs, str) else ({str(n) for n in needs} if isinstance(needs, list) else set())


def _depends_on(jobs: dict, job_id: str, target: str) -> bool:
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


def _on_events(doc: dict) -> dict:
    trig = doc.get("on", doc.get(True))
    if isinstance(trig, dict):
        return trig
    if isinstance(trig, list):
        return {str(e): None for e in trig}
    return {str(trig): None} if trig else {}


def _check_ci_yml_structure(text: str, policy: dict) -> list[dict]:
    import yaml
    path = ".github/workflows/ci.yml"
    try:
        node = yaml.compose(text, Loader=yaml.BaseLoader)
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [_row(path, RULE_STRUCTURE, f"Invalid YAML in {path}: {exc}")]
    if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), dict):
        return [_row(path, RULE_STRUCTURE, f"{path} must declare a top-level 'jobs' mapping.")]
    hits: list[dict] = []
    # Reuse workflow-lint's concurrency_group rule.
    if isinstance(node, yaml.MappingNode):
        top = {k.value: v for k, v in node.value}
        _CC.scan_concurrency_group(top.get("concurrency"), "workflow", lambda n, msg, blocking=True: hits.append(_row(path, RULE_STRUCTURE, msg, n.start_mark.line + 1)))
    on_map = _on_events(doc)
    for req_ev in ("pull_request", "merge_group", "push"):
        if req_ev not in on_map:
            hits.append(_row(path, RULE_STRUCTURE, f"{path} must trigger on '{req_ev}' (found: {', '.join(sorted(on_map))})."))
    jobs = {k: v for k, v in doc["jobs"].items() if isinstance(v, dict)}
    routing = policy.get("runner_routing", {})
    allowed_heavy = set(routing.get("allowed_heavy_pools", []))
    allowed_e2e = set(routing.get("allowed_e2e_pools", []))
    reusable_ref = policy.get("reusable_workflow", "")
    caller_id = policy.get("caller_job_id", "gates")
    verdict_id = policy.get("required_gate", "ci-ok")
    for jid, job in jobs.items():
        if (coe := job.get("continue-on-error")) is not None and str(coe).strip().lower() != "false":
            hits.append(_row(path, RULE_STRUCTURE, f"Job '{jid}' must not set continue-on-error ({coe!r})."))
        if "-merge" in json.dumps(job.get("runs-on", "")).lower():
            hits.append(_row(path, RULE_STRUCTURE, f"Job '{jid}' uses retired '-merge' alias; use canonical sylphx-linux-large."))
    verdict = jobs.get(verdict_id)
    if verdict is None:
        return hits + [_row(path, RULE_STRUCTURE, f"Missing single top-level required verdict job '{verdict_id}'.")]
    if not re.search(r"\balways\s*\(\s*\)", str(verdict.get("if", ""))) or re.search(r"!\s*always\s*\(", str(verdict.get("if", ""))):
        hits.append(_row(path, RULE_STRUCTURE, f"Job '{verdict_id}' must declare 'if: always()' so failed/skipped gates cannot pass."))
    call_job = jobs.get(caller_id)
    if reusable_ref and isinstance(call_job, dict) and str(call_job.get("uses", "")).strip() == reusable_ref:
        extra = sorted(set(jobs) - {caller_id, verdict_id})
        if extra:
            hits.append(_row(path, RULE_STRUCTURE, f"Caller ci.yml cannot add extra jobs alongside '{caller_id}' + '{verdict_id}': {', '.join(extra)}."))
        if caller_id not in _needs_set(verdict):
            hits.append(_row(path, RULE_STRUCTURE, f"Top-level '{verdict_id}' must depend on '{caller_id}'."))
        with_cfg = call_job.get("with") if isinstance(call_job.get("with"), dict) else {}
        if str(with_cfg.get("conformance-mode", "enforce")).strip() != "enforce":
            hits.append(_row(path, RULE_STRUCTURE, f"Job '{caller_id}' must not weaken with.conformance-mode below 'enforce'."))
        hp = str(with_cfg.get("heavy-pool", "")).strip()
        if hp and allowed_heavy and hp not in allowed_heavy:
            hits.append(_row(path, RULE_STRUCTURE, f"Job '{caller_id}' heavy-pool '{hp}' is outside allowed pools."))
        ep = str(with_cfg.get("e2e-pool", "")).strip()
        if ep and allowed_e2e and ep not in allowed_e2e:
            hits.append(_row(path, RULE_STRUCTURE, f"Job '{caller_id}' e2e-pool '{ep}' is outside allowed pools."))
        return hits
    req_gates = list(policy.get("required_gate_jobs", []))
    if missing := [g for g in req_gates if g not in jobs]:
        hits.append(_row(path, RULE_STRUCTURE, f"Missing required 5-Gate job(s): {', '.join(missing)}."))
    if missing_needs := [g for g in req_gates if g not in _needs_set(verdict)]:
        hits.append(_row(path, RULE_STRUCTURE, f"Job '{verdict_id}' needs must include all 5 gates (missing: {', '.join(missing_needs)})."))
    for gated in ["formal-proofs", *policy.get("heavy_gate_jobs", [])]:
        if gated in jobs and not _depends_on(jobs, gated, "static-and-policy"):
            hits.append(_row(path, RULE_STRUCTURE, f"Gate '{gated}' must depend on 'static-and-policy' (policy gates heavy/formal jobs)."))
    return hits


def _formal_suites(paths) -> list[str]:
    return sorted(
        p for p in paths
        if p == "formal/lean-toolchain"
        or (len(parts := PurePosixPath(p).parts) == 3 and parts[0] == "formal" and parts[1] != ".lake" and parts[2] == "lean-toolchain")
    )


def _validate_formal_path(key: str, raw, paths, errs: list[dict]) -> PurePosixPath | None:
    if not isinstance(raw, str) or not raw or raw != raw.strip() or "\x00" in raw or "\\" in raw or raw.startswith("/"):
        errs.append(_row("sylphx.toml", RULE_FORMAL, f"[ci] {key} must be a non-empty repo-relative path.")); return None
    pp = PurePosixPath(raw)
    if not pp.parts or pp.as_posix() != raw or ".." in pp.parts:
        errs.append(_row("sylphx.toml", RULE_FORMAL, f"[ci] {key} '{raw}' must be normalized without '.' or '..' segments.")); return None
    if raw not in paths:
        errs.append(_row(raw, RULE_FORMAL, f"Declared [ci] {key} '{raw}' does not exist in repository."))
    return pp


def _check_formal_bridge_manifest(ci_cfg: dict, paths, suites: list[str]) -> list[dict]:
    has_oracle, has_diff, has_kani = "formal_oracle" in ci_cfg, "formal_differential_test" in ci_cfg, "formal_kani" in ci_cfg
    if not (has_oracle or has_diff or has_kani):
        return []
    errs: list[dict] = []
    if str(ci_cfg.get("formal", "")).strip().lower() == "none":
        errs.append(_row("sylphx.toml", RULE_FORMAL, "Cannot declare formal_oracle/formal_differential_test/formal_kani when [ci] formal = \"none\"."))
    if has_oracle or has_diff:
        if not (has_oracle and has_diff):
            errs.append(_row("sylphx.toml", RULE_FORMAL, "Stage-B differential bridge requires both [ci] formal_oracle and formal_differential_test."))
        if not suites:
            errs.append(_row("sylphx.toml", RULE_FORMAL, "Stage-B differential bridge requires formal/lean-toolchain (or formal/<suite>/lean-toolchain)."))
    for key in ("formal_oracle", "formal_differential_test", "formal_kani"):
        if key not in ci_cfg:
            continue
        raw = ci_cfg[key]
        if (pp := _validate_formal_path(key, raw, paths, errs)) is None:
            continue
        if key == "formal_oracle":
            if pp.parts[0] != "formal" or ".lake" in pp.parts:
                errs.append(_row("sylphx.toml", RULE_FORMAL, f"[ci] formal_oracle '{raw}' must live under formal/ (excluding .lake/)."))
            elif suites and not any(raw.startswith(PurePosixPath(tc).parent.as_posix() + "/") for tc in suites):
                errs.append(_row("sylphx.toml", RULE_FORMAL, f"[ci] formal_oracle '{raw}' must live inside a formal suite with its own lean-toolchain."))
        elif pp.parts[0] == "formal" or (key == "formal_kani" and not raw.endswith(".rs")):
            errs.append(_row("sylphx.toml", RULE_FORMAL, f"[ci] {key} '{raw}' must target a {'Rust .rs harness' if key == 'formal_kani' else 'production file'} outside formal/."))
    return errs


def _scan_formal_manifest(ci_cfg: dict, paths, formal_required: bool) -> list[dict]:
    suites = _formal_suites(paths)
    bridge_errs = _check_formal_bridge_manifest(ci_cfg, paths, suites)
    if suites:
        errs: list[dict] = list(bridge_errs)
        for tc in suites:
            sdir = PurePosixPath(tc).parent.as_posix() + "/"
            has_lean = any(
                p.startswith(sdir) and p.endswith(".lean") and "/.lake/" not in p and PurePosixPath(p).name != "lakefile.lean"
                for p in paths
            )
            if not has_lean:
                errs.append(_row(tc, RULE_FORMAL, f"{tc} exists without any Lean 4 .lean proof files under {sdir}."))
        return errs
    formal_val = str(ci_cfg.get("formal", "")).strip().lower()
    reason = str(ci_cfg.get("formal_reason", "")).strip()
    if formal_val == "none":
        if formal_required:
            return [_row("sylphx.toml", RULE_FORMAL, "Core repository cannot opt out via formal = \"none\"; add machine-checked Lean 4 specs under formal/.")] + bridge_errs
        if not reason:
            return [_row("sylphx.toml", RULE_FORMAL, "[ci] formal = \"none\" requires a non-empty formal_reason justification.")] + bridge_errs
        return bridge_errs
    msg = "Core repository requires formal/lean-toolchain (or formal/<suite>/lean-toolchain) and >=1 .lean proof file." if formal_required else "Non-core repo without formal/ Lean proofs must declare [ci] formal = \"none\" and formal_reason."
    return [_row("sylphx.toml", RULE_FORMAL, msg)] + bridge_errs


def _scan_code_file(path: str, text: str, added_lines: set[int] | None,
                    ignore_reg: dict[tuple[str, str], dict], reg_path: str, *, mode: str = "") -> list[dict]:
    if _skip_code(path):
        return []
    hits: list[dict] = []
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".lean":
        hits.extend(_SC.scan_lean(path, text, None if path.startswith("formal/") else added_lines))
    if suffix in _ROLE_CODE_EXTS:
        exempt_pg = mode == "org_control" and path == ".github/actions/rust-ci/postgres.sh"
        hits.extend(_SC.scan_rls_and_urls(path, text, added_lines, exempt_fixture_bootstrap=exempt_pg))
    if suffix == ".rs":
        hits.extend(_SC.scan_rust_ignores(path, text, added_lines, ignore_reg, reg_path))
    return hits


def _evaluate(head, base, current, previous, changed, *, repository: str = "", mode_override: str | None = None,
              today: date | None = None) -> list[dict]:
    policy = load_policy()
    now = today or datetime.now(timezone.utc).date()
    reg_path = policy["ignore_registry"]["path"]
    ci_cfg, cfg_errors = _read_sylphx_ci_config(head, current)
    mode, allowed, formal_required, v_imgs, v_brk, v_crt, mode_errors = _resolve_mode_and_allowlist(repository, ci_cfg, policy, mode_override)
    v_mc = _MC.validate_money_catalogue_names(ci_cfg, policy)[0] if mode in {"enforce", "staged"} else []
    v_rc = _RC.validate_rust_check_names(ci_cfg, policy)[0] if mode in {"enforce", "staged"} else []
    ignore_reg, reg_errors = _parse_ignore_registry(head, current, policy, now)
    hits: list[dict] = [*cfg_errors, *mode_errors, *reg_errors]

    head_wfs = _workflow_entries(current)
    base_wfs = set(_workflow_entries(previous)) if base is not None else set()
    if mode in {"enforce", "org_control"}:
        for wf in head_wfs:
            if (name := wf[len(WORKFLOW_DIR):]) not in allowed:
                hits.append(_row(wf, RULE_WORKFLOW, f"Non-standard workflow '{name}' is outside the approved allowlist ({', '.join(sorted(allowed))})."))
    elif mode == "staged" and base is not None:
        for wf in head_wfs:
            if (name := wf[len(WORKFLOW_DIR):]) not in allowed and wf not in base_wfs:
                hits.append(_row(wf, RULE_WORKFLOW, f"New ad-hoc workflow '{name}' outside approved allowlist; upgrade {policy['standard_id']} in SylphxAI/.github instead."))

    if mode in {"enforce", "staged"}:
        for label, names, checker in (
            ("image publish", v_imgs, _IP.check_image_publish_workflow),
            ("broker publish", v_brk, _IP.check_broker_publish_workflow),
            ("crates publish", v_crt, _IP.check_crates_publish_workflow),
            ("money catalogue", v_mc, _MC.check_money_catalogue_workflow),
            ("rust check", v_rc, _RC.check_rust_check_workflow),
        ):
            if not names:
                continue
            wf_paths = [f"{WORKFLOW_DIR}{item}" for item in names]
            head._prefetch([p for p in wf_paths if p in current])
            for wp in wf_paths:
                if wp not in current:
                    hits.append(_row(wp, RULE_WORKFLOW, f"Declared {label} workflow '{wp}' does not exist."))
                else:
                    hits.extend(checker(wp, head.read(wp, encoding_errors="replace") or "", policy))

    if mode == "enforce":
        if ".github/workflows/ci.yml" not in current:
            hits.append(_row(".github/workflows/ci.yml", RULE_STRUCTURE, "Missing canonical .github/workflows/ci.yml."))
        else:
            head._prefetch([".github/workflows/ci.yml"])
            hits.extend(_check_ci_yml_structure(head.read(".github/workflows/ci.yml", encoding_errors="replace") or "", policy))
        hits.extend(_scan_formal_manifest(ci_cfg, current, formal_required))
    elif mode == "staged" and any(k in ci_cfg for k in ("formal_oracle", "formal_differential_test", "formal_kani")):
        hits.extend(_check_formal_bridge_manifest(ci_cfg, current, _formal_suites(current)))

    scan_all = mode == "enforce" and base is None
    targets = sorted(p for p in (current if scan_all else changed) if p in current and not _skip_code(p)
                     and PurePosixPath(p).suffix.lower() in (_ROLE_CODE_EXTS | {".lean"}))
    if targets:
        head._prefetch(targets)
        if base is not None:
            base._prefetch([p for p in targets if p in previous])
        for p in targets:
            new_text = head.read(p, encoding_errors="replace") or ""
            old_text = (base.read(p, encoding_errors="replace") or "") if (base is not None and p in previous) else ""
            added = None if (scan_all or base is None) else _added_line_numbers(old_text, new_text)
            hits.extend(_scan_code_file(p, new_text, added, ignore_reg, reg_path, mode=mode))
    return hits


def findings(head, base, current, previous, changed, *, repository: str = "") -> list[dict]:
    return _evaluate(head, base, current, previous, changed, repository=repository)


def full_tree_findings(head, current, *, repository: str = "") -> list[dict]:
    return _evaluate(head, None, current, set(), set(), repository=repository)


class _GitTree:
    def __init__(self, repo: Path, rev: str):
        self.repo, self.rev = repo, rev
    def _prefetch(self, paths) -> None:
        return None
    def read(self, path: str, encoding_errors: str = "replace") -> str:
        res = subprocess.run(["git", "-C", str(self.repo), "show", f"{self.rev}:{path}"], capture_output=True, check=False)
        return res.stdout.decode("utf-8", errors=encoding_errors) if res.returncode == 0 else ""


def _git_files(repo: Path, rev: str) -> set[str]:
    return {p.decode("utf-8", errors="replace") for p in subprocess.check_output(["git", "-C", str(repo), "ls-tree", "-r", "--name-only", "-z", rev]).split(b"\0") if p}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check")
    chk.add_argument("--repo", default="."); chk.add_argument("--head", default="HEAD")
    chk.add_argument("--base", default=""); chk.add_argument("--repository", default="")
    chk.add_argument("--mode", choices=("auto", "enforce", "staged", "org_control"), default="auto")
    chk.add_argument("--json", action="store_true")
    ax = sub.add_parser("check-lean-axioms")
    ax.add_argument("--theorems", nargs="+", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "check-lean-axioms":
        errs = audit_lean_axioms(sys.stdin.read(), set(args.theorems))
        for err in errs:
            print(f"::error::{err}")
        return 1 if errs else 0
    repo = Path(args.repo).resolve()
    current = _git_files(repo, args.head)
    previous = _git_files(repo, args.base) if args.base else set()
    changed = {p.decode("utf-8", errors="replace") for p in subprocess.check_output(["git", "-C", str(repo), "diff", "--name-only", "-z", args.base, args.head]).split(b"\0") if p} if args.base else set()
    rows = _evaluate(_GitTree(repo, args.head), _GitTree(repo, args.base) if args.base else None, current, previous, changed, repository=args.repository, mode_override=args.mode)
    if args.json:
        print(json.dumps(rows, indent=2, sort_keys=True))
    else:
        for r in rows:
            print(f"::error file={r['path']},line={r['line']}::{r['rule']}: {r['reason']}")
        print(f"ci-standard: {len(rows)} violation(s) (mode={args.mode})")
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
