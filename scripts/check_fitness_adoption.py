#!/usr/bin/env python3
"""Deterministic Org-Wide 10-Repo CI Fitness Adoption Check.

Inspects live GitHub workflows (and optional fitness configs) across the 10
target SylphxAI repositories and prints exact `X/10` PASS/FAIL adoption status.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from dataclasses import asdict, dataclass
from typing import Callable, Protocol

DEFAULT_ORG = "SylphxAI"
TARGET_REPOS: tuple[str, ...] = (
    "craton", "sylphx-data", "sylphx-fabric", "sylphx-vcs", "sylphx-cell",
    "sylphx-os", "sylphx", "anyagents", "growth", "ai-web",
)

POLICY_RATCHET_RE = re.compile(
    r"^\s*-?\s*uses:\s*['\"]?SylphxAI/\.github/\.github/actions/policy-ratchet@[^\s'\"#]+"
)
SHARED_BASELINE_RE = re.compile(
    r"^\s*-?\s*uses:\s*['\"]?SylphxAI/\.github/\.github/workflows/shared-baseline-check\.yml@[0-9a-fA-F]{40}(?=[\s'\"#]|$)"
)


class RepoFetcher(Protocol):
    def list_dir(self, org: str, repo: str, path: str) -> list[str]: ...
    def read_file(self, org: str, repo: str, path: str) -> str | None: ...


class GhApiFetcher:
    def __init__(self, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> None:
        self._runner = runner

    def list_dir(self, org: str, repo: str, path: str) -> list[str]:
        res = self._runner(
            ["gh", "api", f"repos/{org}/{repo}/contents/{path}", "--jq", ".[].name"],
            capture_output=True, text=True, check=False,
        )
        if res.returncode != 0:
            return []
        return sorted(line.strip() for line in res.stdout.splitlines() if line.strip())

    def read_file(self, org: str, repo: str, path: str) -> str | None:
        res = self._runner(
            ["gh", "api", f"repos/{org}/{repo}/contents/{path}", "-H", "Accept: application/vnd.github.raw"],
            capture_output=True, text=True, check=False,
        )
        return res.stdout if res.returncode == 0 else None


@dataclass(frozen=True)
class RepoAdoption:
    repo: str
    passed: bool
    workflow_matches: tuple[str, ...]
    has_ratchet_config: bool
    has_banlist_config: bool


def detect_gates_in_workflow(content: str) -> list[str]:
    gates: list[str] = []
    for raw_line in content.splitlines():
        stripped = raw_line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        if POLICY_RATCHET_RE.search(raw_line) and "policy-ratchet" not in gates:
            gates.append("policy-ratchet")
        if SHARED_BASELINE_RE.search(raw_line) and "shared-baseline-check" not in gates:
            gates.append("shared-baseline-check")
    return gates


def inspect_repo(
    org: str, repo: str, fetcher: RepoFetcher, require_ratchet_config: bool = False
) -> RepoAdoption:
    dot_github = set(fetcher.list_dir(org, repo, ".github"))
    has_ratchet = "file-size-ratchet.json" in dot_github
    has_banlist = "dual-path-banlist.json" in dot_github
    matches: list[str] = []
    for wf in sorted(n for n in fetcher.list_dir(org, repo, ".github/workflows") if n.endswith((".yml", ".yaml"))):
        content = fetcher.read_file(org, repo, f".github/workflows/{wf}")
        gates = detect_gates_in_workflow(content) if content else []
        if gates:
            matches.append(f"{wf}({','.join(gates)})")
    passed = bool(matches) and (has_ratchet if require_ratchet_config else True)
    return RepoAdoption(repo, passed, tuple(matches), has_ratchet, has_banlist)


def inspect_org(
    org: str = DEFAULT_ORG,
    repos: tuple[str, ...] = TARGET_REPOS,
    fetcher: RepoFetcher | None = None,
    require_ratchet_config: bool = False,
) -> list[RepoAdoption]:
    active = fetcher if fetcher is not None else GhApiFetcher()
    return [inspect_repo(org, repo, active, require_ratchet_config) for repo in repos]


def format_report(results: list[RepoAdoption], org: str = DEFAULT_ORG) -> str:
    passed = sum(1 for r in results if r.passed)
    full = sum(1 for r in results if r.workflow_matches and r.has_ratchet_config)
    total = len(results)
    lines = [f"Org-Wide Fitness Gate Adoption ({org}):"]
    for row in results:
        status = "PASS" if row.passed else "FAIL"
        wf_col = ",".join(row.workflow_matches) if row.workflow_matches else "none"
        ratchet = "yes" if row.has_ratchet_config else "no"
        banlist = "yes" if row.has_banlist_config else "no"
        lines.append(
            f"  {status:<4}  {row.repo:<14}  workflow={wf_col:<36}  ratchet={ratchet:<3}  banlist={banlist}"
        )
    lines.append(
        f"Summary: {passed}/{total} PASS ({full}/{total} with workflow gate + .github/file-size-ratchet.json)"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Org-wide 10-repo CI fitness gate adoption check")
    parser.add_argument("--org", default=DEFAULT_ORG)
    parser.add_argument("--repos", default="")
    parser.add_argument("--require-ratchet-config", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)

    repos = tuple(r.strip() for r in args.repos.split(",") if r.strip()) if args.repos else TARGET_REPOS
    results = inspect_org(org=args.org, repos=repos, require_ratchet_config=args.require_ratchet_config)
    if args.json:
        print(json.dumps({
            "org": args.org,
            "passed": sum(1 for r in results if r.passed),
            "total": len(results),
            "repos": [asdict(r) for r in results],
        }, indent=2))
    else:
        print(format_report(results, org=args.org))
    return 1 if args.strict and any(not r.passed for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
