"""Per-lane ancestor tree-equivalence proof reuse for Direct-Trunk pushes.

When trunk is red (so the aggregate `verified` base is several commits back),
a hotfix that touches only one service (e.g. `apps/web-solid/`) should not
re-run unchanged heavy lanes (e.g. `rust`) whose exact input tree already
passed an authenticated push run of the same workflow on a recent ancestor.

Fail-closed invariants:
  * Only native default-branch `push` runs (never PRs, forks, or explicit `only`).
  * Any change matching `global_patterns` or the lane's own include/exclude
    patterns stops the walk for that lane immediately.
  * Every listed job for a lane must be an authenticated `completed`/`success`
    job belonging to a verified `push` run of the exact same active workflow
    and repository on that exact ancestor SHA (verified via `post_main`).
  * Any API/git/parse error fails closed and keeps the lane scheduled.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import fnmatch
import json
import os
import re
from urllib.parse import quote

import post_main as proof

ANCESTOR_LIMIT = 20


def _lane_matches(path: str, patterns: list[str]) -> bool:
    includes = [p for p in patterns if not p.startswith("!")]
    excludes = [p[1:] for p in patterns if p.startswith("!")]
    if not excludes and (not patterns or "*" in patterns):
        return True
    return any(fnmatch.fnmatchcase(path, p) for p in (includes or ["*"])) and not any(
        fnmatch.fnmatchcase(path, p) for p in excludes
    )


def _lane_is_scoped(patterns: list[str]) -> bool:
    includes = [p for p in patterns if not p.startswith("!")]
    excludes = [p[1:] for p in patterns if p.startswith("!")]
    return bool(excludes or (patterns and "*" not in patterns))


def parse_mapping(text: str, lanes: dict[str, list[str]]) -> dict[str, list[str]]:
    mapping = json.loads(text)
    if not isinstance(mapping, dict) or not mapping or set(mapping) - set(lanes):
        raise ValueError("lane-proof-jobs must map declared lanes to exact job names")
    for lane, names in mapping.items():
        if (
            not isinstance(names, list)
            or not names
            or any(not isinstance(n, str) or not n.strip() for n in names)
            or len(set(names)) != len(names)
        ):
            raise ValueError(f"lane-proof-jobs[{lane!r}] needs distinct nonempty exact job names")
    return mapping


def _origin_ok(run: dict, repo: str, repo_id: int, workflow: str, workflow_id: int, branch: str, sha: str) -> bool:
    if not isinstance(run, dict):
        return False
    for field in ("id", "workflow_id", "check_suite_id", "run_attempt"):
        if not proof.positive_id(run.get(field)):
            return False
    for field in ("repository", "head_repository"):
        ident = run.get(field)
        if (
            not isinstance(ident, dict)
            or not proof.positive_id(ident.get("id"))
            or ident.get("id") != repo_id
            or ident.get("full_name") != repo
        ):
            return False
    return (
        run.get("event") == "push"
        and run.get("path") == workflow
        and run.get("workflow_id") == workflow_id
        and run.get("head_branch") == branch
        and run.get("head_sha") == sha
    )


def _ancestor_job_proof(
    repo: str,
    repo_id: int,
    workflow: str,
    workflow_id: int,
    branch: str,
    ancestor: str,
    job_names: list[str],
    cache: dict[str, list[tuple[dict, list[dict]]]],
) -> dict | None:
    if ancestor not in cache:
        runs = proof.paged(
            f"repos/{repo}/actions/workflows/{workflow_id}/runs?event=push&branch={quote(branch, safe='')}&head_sha={ancestor}",
            "workflow_runs",
        )
        eligible = sorted(
            [r for r in runs if _origin_ok(r, repo, repo_id, workflow, workflow_id, branch, ancestor)],
            key=lambda r: (r["id"], r["run_attempt"]),
            reverse=True,
        )
        candidates = eligible[:3]
        if len(candidates) > 1:
            with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
                job_lists = list(pool.map(
                    lambda run: proof.paged(f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest", "jobs"),
                    candidates,
                ))
            loaded = list(zip(candidates, job_lists))
        else:
            loaded = [
                (run, proof.paged(f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest", "jobs"))
                for run in candidates
            ]
        cache[ancestor] = loaded

    for run, jobs in cache[ancestor]:
        matched = []
        ok = True
        for name in sorted(job_names):
            matches = [j for j in jobs if j.get("name") == name]
            if len(matches) != 1:
                ok = False
                break
            job = matches[0]
            if job.get("status") != "completed" or job.get("conclusion") != "success":
                ok = False
                break
            matched.append((name, job))
        if not ok:
            continue
        if len(matched) > 1:
            with ThreadPoolExecutor(max_workers=min(8, len(matched))) as pool:
                auths = list(pool.map(lambda pair: proof.authenticated_job(run, pair[1], repo), matched))
        else:
            auths = [proof.authenticated_job(run, job, repo) for _, job in matched]
        if all(auths):
            selected = {
                name: {"job": job["id"], "check": proof.linked_check_id(job, repo)}
                for name, job in matched
            }
            return {
                "kind": "lane-tree-proof",
                "ancestor": ancestor,
                "run": run["id"],
                "attempt": run["run_attempt"],
                "jobs": selected,
            }
    return None


def select(
    event: str,
    payload: dict,
    branch: str,
    sha: str,
    workflow_file: str,
    base: str,
    lanes: dict[str, list[str]],
    global_rules: list[tuple[bool, str]],
    matches_global,
    git_fn,
    execute: dict[str, bool],
    reused: dict[str, bool],
    evidence: dict,
) -> tuple[dict[str, bool], dict[str, bool], dict]:
    """Attempt per-lane ancestor tree-equivalence proof reuse; fail closed."""
    raw = os.environ.get("LANE_PROOF_JOBS", "").strip()
    if not raw or event != "push" or os.environ.get("ONLY", "").strip():
        return execute, reused, evidence
    if not workflow_file or re.fullmatch(r"[A-Za-z0-9_.-]+\.ya?ml", workflow_file) is None:
        return execute, reused, evidence

    out_execute = dict(execute)
    out_reused = dict(reused)
    out_evidence = dict(evidence)
    try:
        mapping = parse_mapping(raw, lanes)
        repository = payload.get("repository", {})
        repo = os.environ["GITHUB_REPOSITORY"]
        repo_id = repository.get("id")
        if (
            not proof.positive_id(repo_id)
            or repository.get("full_name") != repo
            or repository.get("default_branch") != branch
            or payload.get("ref") != f"refs/heads/{branch}"
            or os.environ.get("GITHUB_REF") != payload["ref"]
            or not proof.valid_sha(sha)
            or os.environ.get("GITHUB_SHA") != sha
            or payload.get("after") != sha
            or payload.get("deleted") is not False
        ):
            raise ValueError("not an exact native default-branch push")

        pending = {
            lane: names
            for lane, names in mapping.items()
            if out_execute.get(lane) and not out_reused.get(lane) and _lane_is_scoped(lanes[lane])
        }
        if not pending:
            return out_execute, out_reused, out_evidence

        raw_ancestors = git_fn("rev-list", "--first-parent", "-n", str(ANCESTOR_LIMIT), f"{sha}^", check=False)
        ancestors = [line.strip() for line in raw_ancestors.splitlines() if proof.valid_sha(line.strip())]
        if base:
            trimmed = []
            for anc in ancestors:
                if anc == base:
                    break
                trimmed.append(anc)
            ancestors = trimmed
        if not ancestors:
            return out_execute, out_reused, out_evidence

        workflow_path = proof.workflow_path(workflow_file)
        meta = proof.api(f"repos/{repo}/actions/workflows/{quote(workflow_file, safe='')}")
        workflow_id = meta.get("id")
        if (
            not proof.positive_id(workflow_id)
            or meta.get("path") != workflow_path
            or meta.get("state") != "active"
        ):
            raise ValueError("workflow identity unavailable for lane proof")

        run_cache: dict[str, list[tuple[dict, list[dict]]]] = {}
        diff_cache: dict[str, list[str]] = {}
        lane_proofs: dict[str, dict] = {}

        for lane, job_names in pending.items():
            patterns = lanes[lane]
            for ancestor in ancestors:
                if ancestor not in diff_cache:
                    raw_diff = git_fn("diff", "--name-only", "--no-renames", "-z", ancestor, sha, strip=False)
                    diff_cache[ancestor] = raw_diff[:-1].split("\0") if raw_diff else []
                changed = diff_cache[ancestor]
                if any(matches_global(p, global_rules) or _lane_matches(p, patterns) for p in changed):
                    # Inputs for this lane (or global CI) changed since this ancestor;
                    # stop walking older commits for this lane.
                    break
                found = _ancestor_job_proof(
                    repo, repo_id, workflow_path, workflow_id, branch, ancestor, job_names, run_cache
                )
                if found is not None:
                    out_execute[lane] = False
                    out_reused[lane] = True
                    lane_proofs[lane] = found
                    break

        if lane_proofs:
            out_evidence["lane_proofs"] = lane_proofs
        return out_execute, out_reused, out_evidence
    except Exception as error:
        print(f"::warning::per-lane proof reuse unavailable ({error}); ordinary lane selection retained")
        return execute, reused, evidence
