#!/usr/bin/env python3
"""Audit policy file churn in one or more complete local Git histories (Git 2.39+)."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
import html
import json
from pathlib import Path
import re
import subprocess
import sys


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
