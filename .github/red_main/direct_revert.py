#!/usr/bin/env python3
"""Fast, bounded Direct-Trunk auto-revert onto the repository's default branch.

Reverts one or more proven culprit commits cleanly onto `<trunk>` using
standard non-force fast-forward push within a strict wall-clock deadline
(default 120 s). Retries boundedly on concurrent fast-forward races while
re-checking live trunk freshness before every push. Fails closed on merge
conflicts, unavailable freshness, auth rejection, or deadline expiry.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

AUTH_RE = re.compile(r"HTTP 401|Bad credentials|Authentication failed", re.IGNORECASE)
REFUSED_RE = re.compile(
    r"GH006|protected branch hook declined|repository rule violations|"
    r"HTTP 403|permission to .* denied|remote rejected.*protected|"
    r"cannot be pushed directly",
    re.IGNORECASE,
)
RACE_RE = re.compile(
    r"non-fast-forward|fetch first|failed to push some refs|"
    r"Updates were rejected|cannot lock ref|stale info",
    re.IGNORECASE,
)
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def git_cmd(repo_dir: Path, *args: str) -> list[str]:
    cmd = ["git", "-C", str(repo_dir)]
    if os.environ.get("GH_TOKEN"):
        cmd += [
            "-c",
            "credential.helper=",
            "-c",
            'credential.helper=!f() { printf "username=x-access-token\\npassword=%s\\n" "$GH_TOKEN"; }; f',
        ]
    return cmd + list(args)


def run_git(
    repo_dir: Path,
    args: tuple[str, ...],
    timeout: float,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    run_env["GIT_TERMINAL_PROMPT"] = "0"
    if env:
        run_env.update(env)
    return subprocess.run(
        git_cmd(repo_dir, *args),
        text=True,
        capture_output=True,
        timeout=max(1.0, timeout),
        env=run_env,
    )


def already_reverted(repo_dir: Path, sha: str, timeout: float) -> bool:
    """Return True if a descendant commit on first-parent HEAD already reverted `sha`."""
    proc = run_git(
        repo_dir,
        ("log", "--first-parent", "--format=%B%x00", f"{sha}..HEAD"),
        timeout=timeout,
    )
    if proc.returncode != 0:
        return False
    needle = re.compile(rf"^This reverts commit {re.escape(sha[:7])}[0-9a-f]*\b", re.MULTILINE)
    return bool(needle.search(proc.stdout))


def is_ancestor(repo_dir: Path, sha: str, timeout: float) -> bool:
    proc = run_git(repo_dir, ("merge-base", "--is-ancestor", sha, "HEAD"), timeout=timeout)
    return proc.returncode == 0


def read_attribution_trailers(attribution_dir: Path | None, sha: str) -> list[str]:
    if attribution_dir is None:
        return []
    path = attribution_dir / f"attribution-{sha}"
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines[1:] if line.strip()]


def run_freshness(cmd: list[str], timeout: float) -> tuple[str, str]:
    try:
        proc = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            timeout=max(1.0, timeout),
        )
    except subprocess.TimeoutExpired:
        return "unverified", "freshness check timed out"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:300]
        return "unverified", detail or f"freshness check exited {proc.returncode}"
    parts = proc.stdout.strip().split(None, 1)
    verdict = parts[0] if parts else ""
    evidence = parts[1].strip() if len(parts) > 1 else ""
    if verdict == "current":
        return "current", evidence
    if verdict == "stale":
        return "stale", evidence
    return "unverified", f"unexpected freshness verdict: {proc.stdout.strip()[:200]}"


def direct_revert(
    *,
    repo_dir: Path,
    trunk: str,
    culprits: list[str],
    attribution_dir: Path | None = None,
    run_url: str = "",
    deadline_seconds: int = 120,
    max_attempts: int = 4,
    depth: int = 50,
    freshness_cmd: list[str] | None = None,
) -> dict[str, object]:
    if not trunk or not culprits or any(not SHA_RE.match(sha) for sha in culprits):
        return {
            "status": "push_error",
            "revert_sha": "",
            "attempts": 0,
            "elapsed_seconds": 0.0,
            "detail": "invalid trunk or culprit SHA list",
        }

    budget = max(5, min(int(deadline_seconds), 120))
    attempts_cap = max(1, min(int(max_attempts), 8))
    start = time.monotonic()
    deadline = start + budget

    def elapsed() -> float:
        return round(time.monotonic() - start, 3)

    def remaining() -> float:
        return deadline - time.monotonic()

    last_detail = ""
    for attempt in range(1, attempts_cap + 1):
        rem = remaining()
        if rem <= 0:
            return {
                "status": "deadline_exceeded",
                "revert_sha": "",
                "attempts": attempt - 1,
                "elapsed_seconds": elapsed(),
                "detail": last_detail or f"exceeded {budget}s direct-revert budget",
            }

        try:
            fetch = run_git(
                repo_dir,
                ("fetch", "--quiet", f"--depth={max(depth, len(culprits) + 20)}", "origin", trunk),
                timeout=min(rem, 30.0),
            )
        except subprocess.TimeoutExpired:
            return {
                "status": "deadline_exceeded",
                "revert_sha": "",
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": f"git fetch origin {trunk} timed out",
            }
        if fetch.returncode != 0:
            err = (fetch.stderr or fetch.stdout).strip()[:300]
            status = "auth_error" if AUTH_RE.search(err) else "push_error"
            return {
                "status": status,
                "revert_sha": "",
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": f"fetch origin {trunk} failed: {err}",
            }

        checkout = run_git(
            repo_dir,
            ("checkout", "--quiet", "-B", trunk, "FETCH_HEAD"),
            timeout=min(max(remaining(), 1.0), 15.0),
        )
        if checkout.returncode != 0:
            err = (checkout.stderr or checkout.stdout).strip()[:300]
            return {
                "status": "push_error",
                "revert_sha": "",
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": f"checkout {trunk} failed: {err}",
            }

        pending_culprits: list[str] = []
        for sha in culprits:
            if not is_ancestor(repo_dir, sha, timeout=min(max(remaining(), 1.0), 10.0)):
                # Deepen once if shallow fetch missed the culprit commit.
                unshallow = run_git(
                    repo_dir,
                    ("fetch", "--quiet", "origin", trunk),
                    timeout=min(max(remaining(), 1.0), 30.0),
                )
                if unshallow.returncode == 0:
                    run_git(
                        repo_dir,
                        ("checkout", "--quiet", "-B", trunk, "FETCH_HEAD"),
                        timeout=min(max(remaining(), 1.0), 15.0),
                    )
            if already_reverted(repo_dir, sha, timeout=min(max(remaining(), 1.0), 10.0)):
                continue
            pending_culprits.append(sha)

        if not pending_culprits:
            return {
                "status": "already_reverted",
                "revert_sha": "",
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": "all culprit commit(s) are already reverted on trunk",
            }

        for sha in pending_culprits:
            rem = remaining()
            if rem <= 0:
                return {
                    "status": "deadline_exceeded",
                    "revert_sha": "",
                    "attempts": attempt,
                    "elapsed_seconds": elapsed(),
                    "detail": f"exceeded {budget}s budget while applying revert",
                }
            rev = run_git(repo_dir, ("revert", "--no-edit", sha), timeout=min(rem, 30.0))
            if rev.returncode != 0:
                run_git(repo_dir, ("revert", "--abort"), timeout=10.0)
                err = (rev.stderr or rev.stdout).strip()[:300]
                return {
                    "status": "conflict",
                    "revert_sha": "",
                    "attempts": attempt,
                    "elapsed_seconds": elapsed(),
                    "detail": err or f"revert of {sha} conflicted with {trunk}",
                }
            trailers = read_attribution_trailers(attribution_dir, sha)
            if run_url:
                trailers.append(f"Auto-Revert-Run: {run_url}")
            if trailers:
                amend_args = ["commit", "--amend", "--no-edit"]
                for trailer in trailers:
                    amend_args += ["--trailer", trailer]
                amend = run_git(repo_dir, tuple(amend_args), timeout=min(max(remaining(), 1.0), 15.0))
                if amend.returncode != 0:
                    err = (amend.stderr or amend.stdout).strip()[:300]
                    return {
                        "status": "push_error",
                        "revert_sha": "",
                        "attempts": attempt,
                        "elapsed_seconds": elapsed(),
                        "detail": f"amending revert trailers failed: {err}",
                    }

        if freshness_cmd:
            rem = remaining()
            if rem <= 0:
                return {
                    "status": "deadline_exceeded",
                    "revert_sha": "",
                    "attempts": attempt,
                    "elapsed_seconds": elapsed(),
                    "detail": f"exceeded {budget}s budget before freshness check",
                }
            verdict, evidence = run_freshness(freshness_cmd, timeout=min(rem, 30.0))
            if verdict == "stale":
                return {
                    "status": "stale",
                    "revert_sha": "",
                    "attempts": attempt,
                    "elapsed_seconds": elapsed(),
                    "detail": evidence,
                }
            if verdict != "current":
                return {
                    "status": "unverified",
                    "revert_sha": "",
                    "attempts": attempt,
                    "elapsed_seconds": elapsed(),
                    "detail": evidence,
                }

        rem = remaining()
        if rem <= 0:
            return {
                "status": "deadline_exceeded",
                "revert_sha": "",
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": f"exceeded {budget}s budget before push",
            }

        # Strictly non-force fast-forward push onto `<trunk>`.
        try:
            push = run_git(
                repo_dir,
                ("push", "origin", f"HEAD:refs/heads/{trunk}"),
                timeout=min(rem, 30.0),
            )
        except subprocess.TimeoutExpired:
            return {
                "status": "deadline_exceeded",
                "revert_sha": "",
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": f"git push origin HEAD:refs/heads/{trunk} timed out",
            }

        if push.returncode == 0:
            head = run_git(repo_dir, ("rev-parse", "HEAD"), timeout=10.0)
            revert_sha = head.stdout.strip() if head.returncode == 0 else ""
            return {
                "status": "pushed",
                "revert_sha": revert_sha,
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": f"direct auto-revert landed on {trunk}",
            }

        err = (push.stderr or push.stdout).strip()[:400]
        last_detail = err
        if AUTH_RE.search(err):
            return {
                "status": "auth_error",
                "revert_sha": "",
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": err,
            }
        if REFUSED_RE.search(err):
            return {
                "status": "push_refused",
                "revert_sha": "",
                "attempts": attempt,
                "elapsed_seconds": elapsed(),
                "detail": err,
            }
        if RACE_RE.search(err) and attempt < attempts_cap:
            backoff = min(float(2 ** (attempt - 1)), max(0.0, remaining() - 1.0))
            if backoff > 0:
                time.sleep(backoff)
            continue
        return {
            "status": "push_error",
            "revert_sha": "",
            "attempts": attempt,
            "elapsed_seconds": elapsed(),
            "detail": err,
        }

    return {
        "status": "deadline_exceeded",
        "revert_sha": "",
        "attempts": attempts_cap,
        "elapsed_seconds": elapsed(),
        "detail": last_detail or "exhausted fast-forward retry budget",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Direct-Trunk bounded auto-revert onto trunk.")
    parser.add_argument("--repo-dir", required=True, type=Path)
    parser.add_argument("--trunk", required=True)
    parser.add_argument("--culprits", nargs="+", required=True)
    parser.add_argument("--attribution-dir", type=Path, default=None)
    parser.add_argument("--run-url", default="")
    parser.add_argument("--deadline-seconds", type=int, default=120)
    parser.add_argument("--max-attempts", type=int, default=4)
    parser.add_argument("--depth", type=int, default=50)
    parser.add_argument("--freshness-cmd-json", default="")
    args = parser.parse_args(argv)

    freshness_cmd = json.loads(args.freshness_cmd_json) if args.freshness_cmd_json else None
    result = direct_revert(
        repo_dir=args.repo_dir,
        trunk=args.trunk,
        culprits=args.culprits,
        attribution_dir=args.attribution_dir,
        run_url=args.run_url,
        deadline_seconds=args.deadline_seconds,
        max_attempts=args.max_attempts,
        depth=args.depth,
        freshness_cmd=freshness_cmd,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
