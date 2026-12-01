#!/usr/bin/env python3
"""Audit policy file churn in one or more complete local Git histories (Git 2.39+)."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
import html
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit


DEFAULT_GLOBS = (
    "policy/*", ".github/actions/*", ".github/workflows/*", "*allowlist*",
    "*networkpolic*", "*validatingadmission*", "*kyverno*", "*cilium*",
    "*firewall*", "*guard*", "*ruleset*", "*scrubber*", "*ssrf*", "*security-gate*",
)
TRIPPED = "3-Patch Circuit Breaker tripped — STOP patching, refactor root boundary!"


def git(repo, *args):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", repo, *args],
        check=True, capture_output=True,
        env={key: value for key, value in os.environ.items() if key != "PROJECT_TARGETS_TOKEN"},
    ).stdout


def touches(repo, start, end, matches):
    if git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true":
        raise ValueError(f"{repo}: shallow history; fetch full history before auditing")
    changes = git(
        repo, "log", "--format=%x00%x00%ct", "-z", "--name-only",
        "--no-renames", "--diff-merges=combined", "--root", "--no-color",
        "--no-show-signature", "--no-notes", f"--since-as-filter=@{start}",
        f"--until=@{end}", "HEAD", "--",
    )
    # Two NULs mark each header, after the preceding record terminator.
    # Git prefixes the first path with LF for ordinary diffs, NUL for combined diffs.
    counts = Counter()
    total_commits = policy_commits = 0
    records = changes.removeprefix(b"\0\0").split(b"\0\0\0") if changes else []
    for record in records:
        total_commits += 1
        _, _, raw_paths = record.partition(b"\0")  # skip committer timestamp
        paths = raw_paths[1:].rstrip(b"\0").decode("utf-8", "surrogateescape")
        matched = {path for path in paths.split("\0") if path and matches(path)}
        counts.update(matched)
        policy_commits += bool(matched)
    return counts, total_commits, policy_commits


def push_target(args, report, token):
    # This optional reporting destination must never change the audit verdict.
    if args.max_policy_share is None or len(report["repositories"]) != 1:
        return {"status": "skipped", "reason": "requires --max-policy-share and one repository"}
    try:
        origin = urlsplit(args.target_api_url)
        port = origin.port
        if (not origin.hostname or origin.username is not None or origin.path not in ("", "/")
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "\\?#" for c in args.target_api_url)
                or not (origin.scheme == "https"
                        or origin.scheme == "http" and origin.hostname in ("localhost", "127.0.0.1"))):
            raise ValueError
    except ValueError:
        return {"status": "failed", "reason": "expected an HTTPS origin (HTTP only for localhost or 127.0.0.1)"}
    if (not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", args.target_project)
            or not re.fullmatch(r"[a-z0-9._-]{1,64}", args.target_key)
            or args.target_key in (".", "..")):
        return {"status": "failed", "reason": "invalid project slug or target key"}
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
        return {"status": "failed", "reason": "invalid bearer credential format"}

    repository = report["repositories"][0]
    server, slug, run = (os.environ.get(key) for key in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    name = slug or Path(os.path.abspath(repository["repo"])).name
    path = f"/v1/projects/{args.target_project}/targets/{args.target_key}"
    body = json.dumps({
        "name": args.target_name or f"{args.days}d Policy Commit Share ({name})",
        "phase_id": None,
        "current_value": repository["policy_commit_share_pct"],
        "target_value": args.max_policy_share,
        "comparator": "<=",
        "unit": "%",
        "source_kind": "webhook",
        "source_url": f"{server.rstrip('/')}/{slug}/actions/runs/{run}" if server and slug and run else None,
        "observed_at_ms": time.time_ns() // 1_000_000,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    # http.client never follows redirects or consults proxy environment variables.
    # Never read the response body or log exception strings: either can echo credentials.
    connect = http.client.HTTPSConnection if origin.scheme == "https" else http.client.HTTPConnection
    for attempt in range(3):
        try:
            with closing(connect(origin.hostname, port, timeout=5)) as connection:
                connection.request("POST", path, body=body, headers=headers)
                with connection.getresponse() as response:
                    status = response.status
        except (OSError, http.client.HTTPException, ValueError):
            result = {"status": "failed", "reason": "project target request failed"}
        else:
            if 200 <= status < 300:
                return {"status": "sent", "http_status": status}
            result = {"status": "failed", "http_status": status}
            if status not in (408, 429) and not 500 <= status < 600:
                return result
        if attempt < 2:
            time.sleep(0.25 * (attempt + 1))
    return result


def markdown(report):
    rows = ["## 3-Patch Circuit Breaker", "",
            f"UTC window: {report['since']} → {report['until']} · maximum: "
            f"{report['max_touches']} commits per path · repositories: {len(report['repositories'])}", ""]

    def cell(value):
        # Render filenames as data even if they contain markup or control bytes.
        return "<code>" + html.escape(json.dumps(value)[1:-1]).replace("|", "&#124;") + "</code>"

    rows += ["| Repository | Total commits | Policy commits | Policy commit share |",
             "| --- | ---: | ---: | ---: |"]
    for repo in report["repositories"]:
        share = f"{repo['policy_commit_share_pct']:.1f}%"
        if repo.get("policy_share_exceeded"):
            share += " **(exceeded)**"
        rows.append(f"| {cell(repo['repo'])} | {repo['total_commits']} | {repo['policy_commits']} | {share} |")
    rows.append("")
    if "max_policy_share" in report:
        rows += [f"Maximum policy commit share: {report['max_policy_share']:g}% (before rounding).", ""]
    if push := report.get("target_push"):
        detail = f"HTTP {push['http_status']}" if "http_status" in push else push["reason"]
        rows += [f"Project target push: **{push['status']}** ({detail}).", ""]
    if not report["tripped"]:
        return "\n".join([*rows, "No paths exceeded the threshold.", ""])
    rows += [f"**{TRIPPED}**", "", "| Repository | Path | Commits |", "| --- | --- | ---: |"]
    for repository in report["repositories"]:
        rows.extend(f"| {cell(repository['repo'])} | {cell(trip['path'])} | {trip['touches']} |"
                    for trip in repository["trips"])
    return "\n".join([*rows, ""])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Counts distinct commits reachable from HEAD by committer time, including "
        "additions/deletions and merge edits absent from every parent. A rename "
        "touches both paths. JSON goes to stdout; Markdown goes to stderr unless redirected."
    ))
    parser.add_argument("repo", nargs="*", help="local Git worktree(s); defaults to .")
    parser.add_argument("--days", type=int, default=14, help="trailing 24-hour periods (default: 14)")
    parser.add_argument("--max-touches", type=int, default=2, help="trip only above this count (default: 2)")
    parser.add_argument("--as-of", metavar="UTC", help="ISO-8601 timestamp with offset for reproducible runs")
    parser.add_argument("--glob", action="append", help="replace default patterns; repeatable, case-insensitive")
    parser.add_argument("--extra-glob", action="append", help="add to the active globs; repeatable, case-insensitive")
    parser.add_argument("--regex", action="append", help="additional case-insensitive search pattern; repeatable")
    parser.add_argument("--markdown", type=Path, metavar="FILE", help="append Markdown to FILE instead of stderr")
    parser.add_argument("--fail-on-trip", action="store_true", help="exit 1 on a path trip or share breach (2 on scan errors)")
    parser.add_argument("--max-policy-share", type=float, metavar="PCT",
                        help="report if any repository exceeds this percentage before rounding (default: disabled)")
    parser.add_argument("--target-api-url", default="https://spiron.ai", help="project targets API origin (default: https://spiron.ai)")
    parser.add_argument("--target-project", help="publish to this project slug when PROJECT_TARGETS_TOKEN is set")
    parser.add_argument("--target-key", default="policy_commit_share_pct", help="project target key")
    parser.add_argument("--target-name", help="target display name (default: <days>d Policy Commit Share (<repo>))")
    args = parser.parse_args(argv)
    if args.days < 1 or args.max_touches < 0:
        parser.error("--days must be positive and --max-touches must be nonnegative")
    if args.max_policy_share is not None and not 0 <= args.max_policy_share <= 100:
        parser.error("--max-policy-share must be between 0 and 100")
    try:
        end = (datetime.fromisoformat(args.as_of.replace("Z", "+00:00")) if args.as_of
               else datetime.now(timezone.utc))
        if end.utcoffset() is None:
            raise ValueError("--as-of must include a UTC offset")
        end = end.astimezone(timezone.utc).replace(microsecond=0)
        start = end - timedelta(days=args.days)
        if start.timestamp() < 0:
            raise ValueError("the audit window must start at or after the Git epoch (1970-01-01)")
        patterns = (*(args.glob or DEFAULT_GLOBS), *(args.extra_glob or ()))
        globs = tuple(pattern.casefold() for pattern in patterns)
        regexes = [re.compile(pattern, re.IGNORECASE) for pattern in args.regex or []]

        def matches(path):
            return (any(fnmatchcase(path.casefold(), glob) for glob in globs)
                    or any(regex.search(path) for regex in regexes))

        repositories = []
        for repo in sorted(set(args.repo or ["."])):
            counts, total_commits, policy_commits = touches(repo, int(start.timestamp()), int(end.timestamp()), matches)
            share = 100 * policy_commits / total_commits if total_commits else 0.0
            trips = [{"path": path, "touches": count} for path, count in sorted(counts.items())
                     if count > args.max_touches]
            result = {"repo": repo, "matched_paths": len(counts), "trips": trips,
                      "total_commits": total_commits, "policy_commits": policy_commits,
                      "policy_commit_share_pct": round(share, 1)}
            if args.max_policy_share is not None:
                result["policy_share_exceeded"] = share > args.max_policy_share
            repositories.append(result)
        report = {"since": start.isoformat(), "until": end.isoformat(), "days": args.days,
                  "max_touches": args.max_touches, "repositories": repositories,
                  "tripped": any(repo["trips"] for repo in repositories)}
        if args.max_policy_share is not None:
            report["max_policy_share"] = args.max_policy_share
        if args.target_project and (token := os.environ.get("PROJECT_TARGETS_TOKEN")):
            report["target_push"] = push_target(args, report, token)
        if args.markdown:
            with args.markdown.open("a", encoding="utf-8") as output:
                output.write(markdown(report))
        else:
            sys.stderr.write(markdown(report))
        print(json.dumps(report, indent=2))
        share_exceeded = any(repo.get("policy_share_exceeded") for repo in repositories)
        return int(args.fail_on_trip and (report["tripped"] or share_exceeded))
    except subprocess.CalledProcessError as error:
        parser.exit(2, f"Git audit failed: {error.stderr.decode(errors='replace').strip()}\n")
    except re.error as error:
        parser.exit(2, f"Invalid --regex: {error}\n")
    except (OSError, ValueError, OverflowError) as error:
        parser.exit(2, f"Circuit breaker audit failed: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
