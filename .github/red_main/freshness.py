"""Reconcile a revert against authenticated Verify evidence on live trunk."""
import argparse
import json
import re
import subprocess
import sys
from urllib.parse import quote, urlencode

try:
    import proof
except ModuleNotFoundError:
    import importlib.util
    from pathlib import Path

    _proof_spec = importlib.util.spec_from_file_location(
        "proof", Path(__file__).resolve().parents[1] / "actions/ci-range/post_main.py"
    )
    proof = importlib.util.module_from_spec(_proof_spec)
    _proof_spec.loader.exec_module(proof)

UNAVAILABLE = (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError)
RED = {"failure", "timed_out", "action_required", "startup_failure"}
WALK_LIMIT = 100


def trunk_tip(repo, branch):
    ref = f"refs/heads/{branch}"
    row = proof.api(f"repos/{repo}/git/ref/{quote(ref.removeprefix('refs/'), safe='/')}")
    obj = row.get("object", {})
    if row.get("ref") != ref or obj.get("type") != "commit" or not proof.valid_sha(obj.get("sha")):
        raise ValueError("live trunk ref is unavailable")
    return obj["sha"]


def descendants(repo, red, tip):
    """Newest first, following first parents only (never topic-branch commits)."""
    if tip == red:
        return []
    comparison = proof.api(f"repos/{repo}/compare/{red}...{tip}?per_page={WALK_LIMIT}")
    commits = comparison.get("commits")
    count = comparison.get("total_commits")
    if (comparison.get("status") != "ahead" or comparison.get("merge_base_commit", {}).get("sha") != red
            or type(count) is not int or not 1 <= count <= WALK_LIMIT
            or not isinstance(commits, list) or len(commits) != count):
        raise ValueError("live trunk comparison is not a complete ahead range")
    parents = {}
    for row in commits:
        sha = row.get("sha")
        parent_list = row.get("parents")
        if (not proof.valid_sha(sha) or sha == red or sha in parents
                or not parent_list or not proof.valid_sha(parent_list[0].get("sha"))):
            raise ValueError("live trunk comparison has invalid ancestry")
        parents[sha] = parent_list[0]["sha"]
    chain = []
    while tip != red:
        if tip not in parents or len(chain) >= count:
            raise ValueError("failed revision is not on live first-parent trunk")
        chain.append(tip)
        tip = parents[tip]
    return chain


def jobs(repo, run):
    return proof.paged(f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest", "jobs")


def failure_lanes(repo, run, aggregate):
    lanes = set()
    for job in jobs(repo, run):
        if job.get("name") == aggregate or job.get("status") != "completed":
            continue
        if job.get("conclusion") in RED or proof.failure_before_cancel(job):
            if not proof.authenticated_job(run, job, repo):
                raise ValueError("original failing lane has no authenticated check")
            lanes.add(proof.lane_of(job))
    return lanes


def lane_verdict(repo, run, lanes):
    if not lanes:
        return "unknown"
    matches = {lane: [] for lane in lanes}
    for job in jobs(repo, run):
        if isinstance(job.get("name"), str) and proof.lane_of(job) in matches:
            matches[proof.lane_of(job)].append(job)
    results = set()
    for lane_jobs in matches.values():
        if len(lane_jobs) != 1:
            results.add("unknown")
            continue
        job = lane_jobs[0]
        if job.get("status") != "completed" or not proof.authenticated_job(run, job, repo):
            results.add("unknown")
        elif job.get("conclusion") in RED or proof.failure_before_cancel(job):
            results.add("red")
        elif job.get("conclusion") == "success":
            results.add("green")
        else:
            results.add("unknown")
    if "red" in results:
        return "red"
    return "green" if results == {"green"} else "unknown"


def traced_lanes(repo, branch, workflow, aggregate, red, original_id, targets):
    if not re.fullmatch(r"[1-9][0-9]*", original_id):
        raise ValueError("invalid original Verify run id")
    original = proof.api(f"repos/{repo}/actions/runs/{original_id}")
    if (original.get("id") != int(original_id)
            or proof.producer_origin(original, repo, branch, workflow, red) != "eligible"):
        raise ValueError("original Verify run identity is unavailable")
    lanes = failure_lanes(repo, original, aggregate)
    if not set(targets) <= lanes:
        raise ValueError("traced lanes do not match authenticated failure")
    return set(targets) if targets else lanes


def assess(repo, branch, workflow, aggregate, red, original_id, targets=()):
    """Return (stale|current|unknown, evidence SHA).

    Healing on any strict, live first-parent descendant supersedes this
    particular failure, even if a later commit broke something again. Before
    authorizing a revert of an older SHA, the live tip must still prove a
    failure of a traced lane. Commits inside a push need not have their own
    runs. A missing or unrelated run is never treated as proof at the tip.
    """
    if not proof.valid_sha(red):
        raise ValueError("invalid red revision")
    tip = trunk_tip(repo, branch)
    chain = descendants(repo, red, tip)
    if not chain:
        verdict = proof.sha_verdict(repo, branch, workflow, red, aggregate)
        result = ("stale" if verdict == "success" else "current" if verdict in RED else "unknown", red)
    else:
        lanes = None
        live_red = False
        incomplete = False
        result = ("unknown", tip)
        # Prefer positive supersession; failure at the live tip cannot hide
        # an already proven recovery between that tip and the triggering SHA.
        for sha in chain:
            try:
                run = proof.latest_run(proof.push_runs(repo, branch, workflow, sha), sha)
                if run is None:
                    continue
                if proof.producer_origin(run, repo, branch, workflow, sha) != "eligible":
                    raise ValueError("descendant run origin is unavailable")
                verdict = proof.checked_verdict(run, repo, branch, workflow, aggregate)
                if verdict == "success":
                    result = ("stale", sha)
                    break
                if lanes is None:
                    lanes = traced_lanes(repo, branch, workflow, aggregate, red, original_id, targets)
                lane_result = lane_verdict(repo, run, lanes)
                if lane_result == "green":
                    result = ("stale", sha)
                    break
                if sha == tip:
                    live_red = verdict in RED and lane_result == "red"
                incomplete |= lane_result == "unknown"
            except UNAVAILABLE:
                # Missing evidence does not erase independently attested
                # recovery on another descendant, but cannot allow a revert.
                incomplete = True
        else:
            original_verdict = proof.sha_verdict(repo, branch, workflow, red, aggregate)
            if original_verdict == "success":
                result = ("stale", red)
            elif original_verdict in RED and live_red and not incomplete:
                result = ("current", tip)
    # The Verify reads above are not an atomic snapshot with the branch ref.
    # A moved ref invalidates the decision rather than permitting a write.
    return result if trunk_tip(repo, branch) == tip else ("unknown", tip)


def forge(*args):
    """PR operations use only the installation token already used to open PRs."""
    result = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError("GitHub refused a revert PR read or write")
    return json.loads(result.stdout) if result.stdout else None


def owned_anchor(pr, repo, branch, app):
    """Return the red SHA and Verify run of a same-repo, builder-authored revert.

    The branch and generated body format also match reverts opened by older
    versions of this workflow. A label, subject, or SHA substring is not proof
    of ownership and user-controlled lane names are never used as evidence.
    """
    user, base, head = (pr.get(key) or {} for key in ("user", "base", "head"))
    base_repo, head_repo = base.get("repo") or {}, head.get("repo") or {}
    if (not re.fullmatch(r"[a-zA-Z0-9-]+", app) or user.get("type") != "Bot"
            or user.get("login") != f"{app}[bot]" or pr.get("state") != "open"
            or base.get("ref") != branch or not proof.positive_id(pr.get("number"))
            or not proof.positive_id(base_repo.get("id")) or base_repo.get("id") != head_repo.get("id")
            or any(row.get("full_name") != repo for row in (base_repo, head_repo))):
        return None
    ref = re.fullmatch(r"auto-revert/([a-f0-9]{9})-[1-9][0-9]*-[1-9][0-9]*", head.get("ref") or "")
    body = pr.get("body") or ""
    red = re.match(rf"The verify workflow failed on `{re.escape(branch)}` at `([a-f0-9]{{40}})` in lane\(s\) `", body)
    run = re.search(rf"(?m)^- verify run: https://github\.com/{re.escape(repo)}/actions/runs/([1-9][0-9]*)$", body)
    if not (ref and red and run and red[1].startswith(ref[1])):
        return None
    # New PRs preserve the traced lane scope for future invocations. Legacy
    # PRs fall back to all authenticated failing lanes of the original run.
    marker = re.search(r"(?m)^<!-- red-main-traced-lanes:v1 (\[[^<>]*\]) -->$", body)
    lanes = json.loads(marker[1]) if marker else []
    if not all(isinstance(lane, str) and lane for lane in lanes):
        raise ValueError("owned revert has invalid traced lane metadata")
    return red[1], run[1], tuple(sorted(set(lanes)))


def open_reverts(repo, branch, app):
    if not re.fullmatch(r"[a-zA-Z0-9-]+", app):
        raise ValueError("revert installation identity is unavailable")
    seen = set()
    for page in range(1, 6):
        query = urlencode({"state": "open", "base": branch, "per_page": 100, "page": page})
        rows = forge(f"repos/{repo}/pulls?{query}")
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("open revert list unavailable")
        for row in rows:
            anchor = owned_anchor(row, repo, branch, app)
            if anchor and row["number"] not in seen:
                seen.add(row["number"])
                yield row["number"], anchor
        if len(rows) < 100:
            return
    raise ValueError("open revert listing exceeded its page limit")


def gql(query, *fields):
    response = forge("graphql", "-f", f"query={query}", *fields)
    if not isinstance(response, dict) or response.get("errors") or not response.get("data"):
        raise ValueError("revert PR queue state or mutation was unavailable")
    return response["data"]


def queue_state(node, number):
    row = gql("query($id:ID!){node(id:$id){... on PullRequest{number state autoMergeRequest{enabledAt} "
              "isInMergeQueue}}}", "-f", f"id={node}")["node"]
    if row.get("number") != number or row.get("state") != "OPEN" or type(row.get("isInMergeQueue")) is not bool:
        raise ValueError("owned revert queue state unavailable")
    return row


def disarm_mutation(operation, query, node, number):
    row = gql(query, "-f", f"id={node}")
    if row[operation]["pullRequest"]["number"] != number:
        raise ValueError("revert PR disarm was not confirmed")


def retire(repo, branch, app, number, anchor, healed):
    path = f"repos/{repo}/pulls/{number}"
    pr = forge(path)
    if pr.get("number") != number or owned_anchor(pr, repo, branch, app) != anchor:
        raise ValueError("stale revert is no longer an open owned pull request")
    node = pr.get("node_id")
    if not isinstance(node, str) or not node:
        raise ValueError("owned revert node identity unavailable")
    row = queue_state(node, number)
    if row["autoMergeRequest"] is not None:
        disarm_mutation("disablePullRequestAutoMerge",
            "mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id}){pullRequest{number}}}",
            node, number)
        row = queue_state(node, number)
        if row["autoMergeRequest"] is not None:
            raise ValueError("owned revert auto-merge is still armed")
    if row["isInMergeQueue"]:
        dequeued = gql("mutation($id:ID!){dequeuePullRequest(input:{id:$id}){mergeQueueEntry{id}}}",
                       "-f", f"id={node}")
        if not dequeued["dequeuePullRequest"]["mergeQueueEntry"]["id"] or queue_state(node, number)["isInMergeQueue"]:
            raise ValueError("owned revert dequeue was not confirmed")
    closed = forge("--method", "PATCH", path, "-f", "state=closed")
    if closed.get("number") != number or closed.get("state") != "closed" or closed.get("merged") is not False:
        raise ValueError("stale revert closure was not confirmed")
    print(f"Closed stale revert #{number}; authenticated recovery at `{healed}`.", file=sys.stderr, flush=True)
    forge("--method", "POST", f"repos/{repo}/issues/{number}/comments", "-f",
          f"body=Closing this automatic revert: authenticated Verify evidence on `{branch}` at `{healed}` "
          f"supersedes the failure at `{anchor[0]}`. The revert is no longer needed.")


def reconcile(repo, branch, workflow, aggregate, app):
    # Snapshot before closing anything so paging cannot skip a PR as the open
    # list shrinks. Unknown evidence never closes or disarms a standing PR.
    for number, anchor in list(open_reverts(repo, branch, app)):
        try:
            verdict, healed = assess(repo, branch, workflow, aggregate, *anchor)
        except UNAVAILABLE as error:
            print(f"::warning::Could not prove freshness of owned revert #{number}: {error}", file=sys.stderr)
            continue
        if verdict == "stale":
            retire(repo, branch, app, number, anchor, healed)
        elif verdict == "unknown":
            print(f"::warning::Freshness of owned revert #{number} is unverified; leaving it untouched.", file=sys.stderr)


def read_targets(path):
    lanes = set()
    if path:
        with open(path, encoding="utf-8") as source:
            for line in source:
                columns = line.rstrip("\n").split("\t")
                if len(columns) != 3 or not all(columns):
                    raise ValueError("traced lane evidence is invalid")
                lanes.add(columns[2])
    return tuple(sorted(lanes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "reconcile", "marker"))
    for name in ("repo", "branch", "workflow", "aggregate", "app"):
        parser.add_argument(name)
    parser.add_argument("--red")
    parser.add_argument("--run")
    parser.add_argument("--targets")
    parser.add_argument("--pr", type=int)
    args = parser.parse_args()
    proof_scope = (args.repo, args.branch, args.workflow, args.aggregate)
    if args.command == "reconcile":
        reconcile(*proof_scope, args.app)
        return
    targets = read_targets(args.targets)
    if args.command == "marker":
        if targets:
            # Keep job display strings out of visible Markdown/HTML.
            payload = json.dumps(targets).replace("<", "\\u003c").replace(">", "\\u003e").replace("-", "\\u002d")
            print(f"<!-- red-main-traced-lanes:v1 {payload} -->")
        return
    verdict, evidence = assess(*proof_scope, args.red, args.run, targets)
    if args.pr and verdict == "stale":
        retire(args.repo, args.branch, args.app, args.pr, (args.red, args.run, targets), evidence)
    print(verdict, evidence)


if __name__ == "__main__":
    try:
        main()
    except UNAVAILABLE as error:
        print(f"revert freshness unavailable: {error}", file=sys.stderr)
        sys.exit(1)
