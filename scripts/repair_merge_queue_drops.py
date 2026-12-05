#!/usr/bin/env python3
"""Detect and repair GitHub Merge Queue silent drops (CLEAN + auto-merge + unqueued).

GitHub occasionally transitions an auto-merge pull request to mergeStateStatus=CLEAN
after required checks finish (or after another PR merges to main) without inserting a
MergeQueueEntry, leaving the PR stalled indefinitely at mergeQueueEntry=null.

This tool scans one or more repositories via bounded per-repository GraphQL queries
with transient HTTP 5xx/429 retries (avoiding GitHub's organization-wide
mergeStateStatus complexity cap) and, when run with --apply, idempotently calls
enqueuePullRequest ONLY on pull requests that satisfy every fail-closed predicate:
  1. Target repository is not archived and has an active mergeQueue.
  2. Pull request is OPEN and not a draft (isDraft == false).
  3. Owner explicitly enabled auto-merge (autoMergeRequest != null).
  4. All rulesets and required checks pass (mergeStateStatus == "CLEAN").
  5. Pull request is absent from the merge queue (mergeQueueEntry == null).
  6. PR has waited at least --min-age-seconds since its latest update/auto-merge enable.

Dry-run is the default; nothing is mutated without --apply.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_GRAPHQL_URL = "https://api.github.com/graphql"
DEFAULT_POLICY = Path(__file__).resolve().parents[1] / "policy" / "architecture-repositories.json"
DEFAULT_MAX_REPAIRS = 25
RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})

REPO_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    isArchived
    mergeQueue {
      id
    }
    pullRequests(first: 50, states: OPEN, after: $cursor) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        number
        title
        state
        isDraft
        mergeStateStatus
        updatedAt
        autoMergeRequest {
          enabledAt
        }
        mergeQueueEntry {
          id
          position
          state
        }
      }
    }
  }
}
"""

ENQUEUE_MUTATION = """
mutation($pullRequestId: ID!) {
  enqueuePullRequest(input: {pullRequestId: $pullRequestId}) {
    mergeQueueEntry {
      id
      position
      state
    }
  }
}
"""

BENIGN_RACE_FRAGMENTS = (
    "already in the merge queue",
    "already queued",
    "already merged",
    "pull request is merged",
    "pull request is closed",
    "not mergeable",
    "merge queue is not enabled",
)


class GraphQLError(RuntimeError):
    """Raised when the GitHub GraphQL API returns an HTTP or GraphQL error."""


Transport = Callable[[str, dict[str, Any]], dict[str, Any]]


def make_http_transport(
    token: str,
    graphql_url: str = DEFAULT_GRAPHQL_URL,
    timeout: int = 30,
    max_attempts: int = 3,
    retry_base_seconds: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Transport:
    attempts = max(1, max_attempts)

    def _call(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
        last_exc: GraphQLError | None = None
        for attempt in range(1, attempts + 1):
            req = urllib.request.Request(
                graphql_url,
                data=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "sylphx-merge-queue-guard/1.0",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")[:400]
                last_exc = GraphQLError(f"HTTP {exc.code}: {body}")
                if exc.code in RETRYABLE_HTTP_CODES and attempt < attempts:
                    sleep_fn(retry_base_seconds * (2 ** (attempt - 1)))
                    continue
                raise last_exc from exc
            except urllib.error.URLError as exc:
                last_exc = GraphQLError(f"Network error: {exc.reason}")
                if attempt < attempts:
                    sleep_fn(retry_base_seconds * (2 ** (attempt - 1)))
                    continue
                raise last_exc from exc
            parsed = json.loads(raw)
            if parsed.get("errors"):
                msgs = "; ".join(str(e.get("message", e)) for e in parsed["errors"])
                raise GraphQLError(msgs)
            return parsed.get("data") or {}
        assert last_exc is not None
        raise last_exc

    return _call


def parse_iso8601(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = dt.datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def is_benign_race_error(message: str) -> bool:
    lower = message.lower()
    return any(fragment in lower for fragment in BENIGN_RACE_FRAGMENTS)


def select_dropped_prs(
    repo_data: dict[str, Any] | None,
    *,
    now: dt.datetime,
    min_age_seconds: int = 0,
) -> list[dict[str, Any]]:
    """Return OPEN, non-draft, auto-merge-armed, CLEAN PRs missing from an active merge queue."""
    if not repo_data or repo_data.get("isArchived"):
        return []
    if not repo_data.get("mergeQueue"):
        return []
    repo_name = repo_data.get("nameWithOwner") or ""
    prs = (repo_data.get("pullRequests") or {}).get("nodes") or []
    dropped: list[dict[str, Any]] = []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        if pr.get("state", "OPEN") != "OPEN":
            continue
        if pr.get("isDraft") is not False:
            continue
        auto_merge = pr.get("autoMergeRequest")
        if not auto_merge:
            continue
        if pr.get("mergeStateStatus") != "CLEAN":
            continue
        if pr.get("mergeQueueEntry") is not None:
            continue
        timestamps = [
            ts
            for ts in (
                parse_iso8601(pr.get("updatedAt")),
                parse_iso8601(auto_merge.get("enabledAt") if isinstance(auto_merge, dict) else None),
            )
            if ts is not None
        ]
        if min_age_seconds > 0 and timestamps:
            latest = max(timestamps)
            age_seconds = (now - latest).total_seconds()
            if age_seconds < min_age_seconds:
                continue
        dropped.append(
            {
                "repo": repo_name,
                "number": pr["number"],
                "id": pr["id"],
                "title": pr.get("title", ""),
                "updated_at": pr.get("updatedAt"),
                "auto_merge_enabled_at": auto_merge.get("enabledAt") if isinstance(auto_merge, dict) else None,
            }
        )
    return dropped


def fetch_repo_drops(
    repo: str,
    transport: Transport,
    *,
    now: dt.datetime,
    min_age_seconds: int = 0,
    max_pages: int = 4,
) -> list[dict[str, Any]]:
    if "/" not in repo:
        raise ValueError(f"Repository must be OWNER/NAME, got {repo!r}")
    owner, name = repo.split("/", 1)
    cursor: str | None = None
    all_drops: list[dict[str, Any]] = []
    for _ in range(max_pages):
        data = transport(REPO_QUERY, {"owner": owner, "name": name, "cursor": cursor})
        repo_data = data.get("repository")
        if not repo_data or repo_data.get("isArchived") or not repo_data.get("mergeQueue"):
            break
        all_drops.extend(select_dropped_prs(repo_data, now=now, min_age_seconds=min_age_seconds))
        page_info = (repo_data.get("pullRequests") or {}).get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
    return all_drops


def repair_dropped_pr(drop: dict[str, Any], transport: Transport, *, apply: bool) -> dict[str, Any]:
    result = dict(drop)
    if not apply:
        result["action"] = "dry_run"
        return result
    try:
        data = transport(ENQUEUE_MUTATION, {"pullRequestId": drop["id"]})
        entry = ((data.get("enqueuePullRequest") or {}).get("mergeQueueEntry")) or {}
        result["action"] = "enqueued"
        result["position"] = entry.get("position")
        result["queue_state"] = entry.get("state")
    except GraphQLError as exc:
        msg = str(exc)
        if is_benign_race_error(msg):
            result["action"] = "skipped_race"
            result["detail"] = msg
        else:
            result["action"] = "error"
            result["error"] = msg
    return result


def load_policy_repos(policy_path: Path) -> list[str]:
    doc = json.loads(policy_path.read_text(encoding="utf-8"))
    seen: set[str] = set()
    repos: list[str] = []
    for entry in doc.get("repositories", []):
        if entry.get("archived"):
            continue
        full_name = entry.get("full_name")
        if full_name and full_name not in seen:
            seen.add(full_name)
            repos.append(full_name)
    return repos


def run_guard(
    repos: list[str],
    transport: Transport,
    *,
    apply: bool = False,
    min_age_seconds: int = 0,
    max_repairs: int = DEFAULT_MAX_REPAIRS,
    now: dt.datetime | None = None,
    max_workers: int = 8,
) -> dict[str, Any]:
    current = now or dt.datetime.now(dt.timezone.utc)
    drops: list[dict[str, Any]] = []
    scan_errors: list[dict[str, str]] = []

    def _scan(repo: str) -> tuple[str, list[dict[str, Any]], str | None]:
        try:
            return repo, fetch_repo_drops(repo, transport, now=current, min_age_seconds=min_age_seconds), None
        except (GraphQLError, OSError, ValueError) as exc:
            return repo, [], str(exc)

    worker_count = max(1, min(max_workers, len(repos))) if repos else 1
    if worker_count == 1:
        scan_results = [_scan(r) for r in repos]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            scan_results = list(pool.map(_scan, repos))

    for repo, repo_drops, err in scan_results:
        if err is not None:
            scan_errors.append({"repo": repo, "error": err})
        else:
            drops.extend(repo_drops)

    repairs: list[dict[str, Any]] = []
    enqueued_attempts = 0
    capped_count = 0
    for drop in drops:
        if apply and max_repairs > 0 and enqueued_attempts >= max_repairs:
            capped = dict(drop)
            capped["action"] = "capped"
            capped["detail"] = f"velocity cap reached (max_repairs={max_repairs})"
            repairs.append(capped)
            capped_count += 1
            continue
        outcome = repair_dropped_pr(drop, transport, apply=apply)
        repairs.append(outcome)
        if outcome.get("action") == "enqueued":
            enqueued_attempts += 1

    repair_errors = [r for r in repairs if r.get("action") == "error"]
    return {
        "scanned_repos": len(repos),
        "apply": apply,
        "min_age_seconds": min_age_seconds,
        "max_repairs": max_repairs,
        "dropped_count": len(drops),
        "enqueued_count": sum(1 for r in repairs if r.get("action") == "enqueued"),
        "skipped_race_count": sum(1 for r in repairs if r.get("action") == "skipped_race"),
        "capped_count": capped_count,
        "error_count": len(scan_errors) + len(repair_errors),
        "repairs": repairs,
        "scan_errors": scan_errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Repair GitHub Merge Queue silent drops.")
    parser.add_argument("--repo", action="append", default=[], help="Repository in OWNER/NAME form (repeatable).")
    parser.add_argument(
        "--policy",
        type=Path,
        help="Optional policy/architecture-repositories.json path to scan all non-archived repos.",
    )
    parser.add_argument("--apply", action="store_true", help="Enqueue dropped PRs via GraphQL enqueuePullRequest.")
    parser.add_argument(
        "--min-age-seconds",
        type=int,
        default=0,
        help="Minimum age in seconds since updatedAt/autoMergeRequest.enabledAt before repairing.",
    )
    parser.add_argument(
        "--max-repairs",
        type=int,
        default=DEFAULT_MAX_REPAIRS,
        help="Velocity cap on enqueued PRs per run (0 = unlimited).",
    )
    parser.add_argument("--max-workers", type=int, default=8, help="Parallel repository GraphQL workers.")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary to stdout.")
    args = parser.parse_args(argv)

    repos: list[str] = list(dict.fromkeys(args.repo))
    if args.policy:
        for r in load_policy_repos(args.policy):
            if r not in repos:
                repos.append(r)
    if not repos:
        parser.error("Provide at least one --repo OWNER/NAME or --policy PATH.")

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("::error::GH_TOKEN or GITHUB_TOKEN is required.", file=sys.stderr)
        return 2

    graphql_url = os.environ.get("GITHUB_GRAPHQL_URL") or DEFAULT_GRAPHQL_URL
    transport = make_http_transport(token=token, graphql_url=graphql_url)
    summary = run_guard(
        repos,
        transport,
        apply=args.apply,
        min_age_seconds=max(0, args.min_age_seconds),
        max_repairs=max(0, args.max_repairs),
        max_workers=max(1, args.max_workers),
    )

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(
            f"merge-queue-guard: scanned={summary['scanned_repos']} dropped={summary['dropped_count']} "
            f"enqueued={summary['enqueued_count']} skipped_race={summary['skipped_race_count']} "
            f"capped={summary['capped_count']} errors={summary['error_count']} apply={summary['apply']}"
        )
        for item in summary["repairs"]:
            print(
                f"  {item['repo']}#{item['number']}: action={item['action']} "
                f"pos={item.get('position')} state={item.get('queue_state')} "
                f"detail={item.get('detail') or item.get('error') or ''}".rstrip()
            )
        for err in summary["scan_errors"]:
            print(f"::error::merge-queue-guard scan failed for {err['repo']}: {err['error']}", file=sys.stderr)

    return 1 if summary["error_count"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
