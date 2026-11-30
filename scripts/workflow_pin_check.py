#!/usr/bin/env python3
"""Fail action or reusable-workflow pins whose commit or target is not on the default branch.

A pin to the head of an unmerged pull request works until the pull request is squash-merged
and its branch deleted: the commit becomes unreachable, and the next `merge_group` run fails
at startup with no job and no annotation. This check catches the pin while the pull request
that adds it is open, and names the file and line.

  workflow_pin_check.py check --dir REPO   judge REPO/.github/workflows and REPO/.github/actions
  workflow_pin_check.py audit --org ORG    judge every non-archived repository of ORG (read-only)

A pin is `uses: owner/repo[/path]@<40-hex>` where `owner` is one of the organizations in
policy/optimistic-merge.json (override with --owner). Only enterprise .github sources
can use @main; all other remote uses require a SHA. A local ./ call has no pin.
`owner/repo@sha` passes when the SHA is on the captured default-branch commit and contains
the action metadata or reusable workflow. Off-branch, missing and unreadable targets fail.

Read-only: REST compare reads and GraphQL queries through the `gh` CLI (GH_TOKEN in CI).
Exit 1 on any offender.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_optimistic_merge as om  # noqa: E402  (same reader, same conventions)
import action_pin_drift_check as provenance  # noqa: E402 - reason: reuse the adjacent immutable source proof reader
from workflow_ref_policy import ENTERPRISE_SOURCES, format_errors, github_refs

ROOT = Path(__file__).resolve().parents[1]


def default_owners() -> list[str]:
    return list(json.loads((ROOT / "policy" / "optimistic-merge.json").read_text())["orgs"])


def find_pins(text: str, owners: list[str]) -> list[dict]:
    """Every full-SHA pin of an owned repository in one workflow or action file, with its line."""
    wanted = {o.lower() for o in owners}
    return [{"line": line, "repo": repo, "path": path, "sha": ref.lower()}
            for line, repo, path, ref, _ in github_refs(text)
            if (repo.split('/')[0].lower() in wanted or repo.lower() in ENTERPRISE_SOURCES)
            and provenance.FULL_SHA.fullmatch(ref)]


class Reachability:
    """One captured default-branch anchor per repository; cached ancestry and exact-file proof."""

    def __init__(self, gh):
        self.gh, self.branches, self.sources, self.anchors = gh, {}, {}, {}

    def check(self, repo: str, sha: str, path: str = "") -> tuple[bool, str]:
        try:
            if repo not in self.branches:
                self.branches[repo] = self.gh.rest(f"repos/{repo}")["default_branch"]
                self.sources[repo] = provenance.Commits(self.gh, repository=repo)
            if repo not in self.anchors:
                self.anchors[repo], _ = self.sources[repo].main_head(repo, self.branches[repo])
            head = self.anchors[repo]
            proof = self.sources[repo].evidence(sha, head)
            if proof.get("error"):
                raise ValueError(proof["error"])
        except Exception as err:  # noqa: BLE001 - unreadable is a failure, whatever the reason
            return False, f"{sha[:9]} could not be read on {repo} ({str(err)[:80]}): not on its default branch, or no access"
        if proof.get("ancestor") is not True:
            return False, f"{sha[:9]} is not on {repo} {self.branches[repo]} (anchor {head[:9]}): merge the pull request that holds it, then pin the merge commit"
        targets = provenance.target_paths(path)
        if not targets.intersection(proof.get("files", ())):
            return False, f"target is absent at {repo}@{sha[:9]}: " + " or ".join(sorted(targets))
        return True, ""


def judge(files: dict[str, str], owners: list[str], reach: Reachability) -> list[dict]:
    """Offenders in `files` ({path: text}): [{file, line, repo, sha, why}]."""
    offenders = [{"file": path, "line": line, "repo": repo, "sha": ref, "why": why}
                 for path, line, repo, ref, why in format_errors(files)]
    for name in sorted(files):
        for pin in find_pins(files[name] or "", owners):
            ok, why = reach.check(pin["repo"], pin["sha"], pin["path"])
            if not ok:
                offenders.append({"file": name, "line": pin["line"], "repo": pin["repo"], "sha": pin["sha"], "why": why})
    for repo in sorted({repo for text in files.values() for _, repo, _, ref, _ in github_refs(text or '')
                        if repo.lower() in ENTERPRISE_SOURCES and ref == 'main'}):
        try:
            # Check that the moving ref currently resolves, not just that its format is allowed.
            source = reach.sources.setdefault(repo, provenance.Commits(reach.gh, repo))
            if repo not in reach.anchors:
                reach.anchors[repo], _ = source.main_head(repo)
            head = reach.anchors[repo]
            facts = {head: source.evidence(head, head)}
        except Exception as error:
            head, facts = '', {'': {'error': str(error)[:200]}}
        offenders.extend({**finding, "repo": repo} for finding in
                         provenance.validate_pin_provenance(files, head, facts,
                             require_main_marker=False, repository=repo) if finding['sha'] == 'main')
    for repo, source in reach.sources.items():
        if repo.lower() in ENTERPRISE_SOURCES and repo in reach.anchors:
            offenders.extend({**finding, "repo": repo} for finding in
                             provenance.dependency_errors(files, source, reach.anchors[repo], repo))
    return offenders


def read_dir(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for sub in (".github/workflows", ".github/actions"):
        base = root / sub
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if path.is_file() and path.suffix in (".yml", ".yaml"):
                    files[str(path.relative_to(root))] = path.read_text(errors="replace")
    return files


def read_repo(gh, org: str, name: str) -> tuple[dict[str, str] | None, str]:
    """Workflows and nested composite actions; incomplete reads fail closed."""
    return provenance.read_repo(gh, org, name)


def audit(gh, orgs: list[str], owners: list[str], hands_off: list[str]) -> dict:
    reach = Reachability(gh)
    repos = []
    for org in orgs:
        for base in om.list_org(gh, org):
            repo = f"{org}/{base['name']}"
            if org.lower() in om.NEVER_READ_OWNERS or any(fnmatch.fnmatchcase(repo, pattern) for pattern in hands_off):
                continue
            files, error = read_repo(gh, org, base["name"])
            if files is None:
                repos.append({"repo": repo, "status": "UNREADABLE", "offenders": [], "error": error})
                continue
            offenders = judge(files, owners, reach)
            repos.append({"repo": repo, "status": "FAIL" if offenders else "PASS", "offenders": offenders,
                          "pins": sum(len(find_pins(t, owners)) for t in files.values())})
    counts = {s: sum(1 for r in repos if r["status"] == s) for s in ("PASS", "FAIL", "UNREADABLE")}
    return {"repos": repos, "summary": {"repos": len(repos), **counts}}


def render_offenders(offenders: list[dict]) -> str:
    return "\n".join(f"{o['file']}:{o['line']}: pin {o['repo']}@{o['sha'][:9]}: {o['why']}" for o in offenders)


def main(argv: list[str] | None = None, gh=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--owner", action="append", help="owner whose pins are judged (default: the policy organizations)")
    sub = parser.add_subparsers(dest="mode", required=True)
    check = sub.add_parser("check", help="judge one checked-out repository")
    check.add_argument("--dir", default=".")
    check.add_argument("--shared-only", action="store_true",
                       help="check enterprise .github source proofs and remote ref format")
    scan = sub.add_parser("audit", help="judge every repository of the organizations")
    scan.add_argument("--org", action="append", required=True)
    scan.add_argument("--json", dest="json_out")
    args = parser.parse_args(argv)
    gh = gh or om.Gh()
    if args.mode == "check":
        files = read_dir(Path(args.dir))
        if args.shared_only:
            try:
                report = provenance.review_pins(files, os.environ.get("GITHUB_REPOSITORY", ""), gh=gh)
            except Exception as error:  # noqa: BLE001 - reason: unavailable shared-source proof must fail closed
                print(f"::error::shared pin proof unavailable: {str(error)[:200]}")
                return 1
            print(f"shared pin proof: {report['mode']}, main anchors {report['heads']}")
            offenders = report["offenders"]
        else:
            offenders = judge(files, args.owner or default_owners(), Reachability(gh))
        if offenders:
            print(render_offenders(offenders))
            for o in offenders:
                print(f"::error file={o['file']},line={o['line']}::{o['why']}")
            return 1
        print("workflow pins ok")
        return 0
    policy = json.loads((ROOT / "policy" / "optimistic-merge.json").read_text())
    hands_off = [r for e in policy.get("exemptions", []) if e["class"] == "hands-off" for r in e["repos"]]
    report = audit(gh, args.org, args.owner or default_owners(), hands_off)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=1))
    for repo in report["repos"]:
        if repo["status"] == "FAIL":
            print(f"FAIL   {repo['repo']}\n" + "\n".join("         " + line for line in render_offenders(repo["offenders"]).splitlines()))
        elif repo["status"] == "UNREADABLE":
            print(f"UNREAD {repo['repo']}  {repo['error']}")
    s = report["summary"]
    print(f"{s['repos']} repositories: {s['PASS']} PASS, {s['FAIL']} FAIL, {s['UNREADABLE']} unreadable")
    return 1 if s["FAIL"] or s["UNREADABLE"] else 0


if __name__ == "__main__":
    sys.exit(main())
