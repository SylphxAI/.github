"""Fail-closed tree check reuse for native GitHub.com merge groups."""

import importlib.util
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class Miss(ValueError):
    """A safe refusal whose reason can be emitted as a workflow output."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def require(condition, reason="invalid_evidence"):
    if not condition:
        raise Miss(reason)


def sha(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value))
    require(value != "0" * 40)
    return value


def positive_int(value):
    return type(value) is int and value > 0


def github_get(token):
    opener = build_opener(NoRedirect())

    def get(path):
        request = Request("https://api.github.com" + path, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        try:
            with opener.open(request, timeout=3) as response:
                return json.load(response)
        except Exception:
            # Do not emit exception text, request headers, or remote data.
            raise Miss("api_unavailable") from None

    return get


def git_commit(get, root, commit):
    row = get(f"{root}/git/commits/{commit}")
    require(row["sha"] == commit)
    return sha(row["tree"]["sha"]), [sha(p["sha"]) for p in row["parents"]]


def check_rows(get, root, head, name, app_id):
    # GitHub's default filter hides historical runs. Never accept a partial list.
    endpoint = f"{root}/commits/{head}/check-runs"
    rows = {}
    total = None
    for page in range(1, 6):
        params = urlencode(dict(filter="all", check_name=name, app_id=app_id,
                                per_page=100, page=page))
        response = get(f"{endpoint}?{params}")
        count, batch = response["total_count"], response["check_runs"]
        require(type(count) is int and (total is None or total == count)
                and 0 <= count <= 500 and isinstance(batch, list)
                and len(batch) == min(100, count - len(rows)))
        total = count
        for row in batch:
            check_id = row["id"]
            require(positive_int(check_id) and check_id not in rows)
            require(row["head_sha"] == head and row["name"] == name)
            require(positive_int(row["app"]["id"]) and row["app"]["id"] == app_id,
                    "unverified_app_id")
            rows[check_id] = row
        if len(rows) == total:
            return rows
    raise Miss("invalid_evidence")


def completed_at(row):
    value = row["completed_at"]
    require(isinstance(value, str) and value.endswith("Z"))
    return datetime.fromisoformat(value[:-1] + "+00:00")


def green_check(rows, age, now):
    no_green = "no_green_check_for_tree"
    require(rows and all(row["status"] == "completed" for row in rows.values()), no_green)
    latest = rows[max(rows)]
    require(latest["conclusion"] == "success", no_green)
    finished = completed_at(latest)
    require(timedelta() <= now - finished <= age, "check_outside_age_window")
    # Also reject an older run ID that failed after the selected success.
    require(all(row["conclusion"] == "success" or completed_at(row) < finished
                for row in rows.values()), no_green)


def subtree_proof(cwd, base, source, queue, source_tree, queue_tree):
    # Python isolated mode deliberately excludes cwd and the script directory.
    # Load only the action-owned sibling, never a module from the checkout.
    spec = importlib.util.spec_from_file_location("subtrees", Path(__file__).with_name("subtrees.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        module.prove(cwd, base, source, queue, source_tree, queue_tree)
    except module.Unsupported as miss:
        raise Miss(str(miss)) from None


def verify(get, env, payload, now):
    name = env["CHECK_NAME"]
    app_id = int(env["CHECK_APP_ID"])
    minutes = int(env["CHECK_MAX_AGE"])
    require(name.strip() and app_id > 0 and minutes > 0, "invalid_input")
    age = timedelta(minutes=minutes)
    repo = env["GITHUB_REPOSITORY"]
    require(re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repo)
            and repo.split("/")[1] not in (".", ".."))
    require(payload["action"] == "checks_requested"
            and payload["repository"]["full_name"] == repo)
    root = "/repos/" + repo
    group = payload["merge_group"]
    head, base = sha(group["head_sha"]), sha(group["base_sha"])
    ref = group["base_ref"]
    require(ref.startswith("refs/heads/") and head != base)
    branch = ref.removeprefix("refs/heads/")
    require(all(part and part not in (".", "..") for part in branch.split("/")))
    queue_ref = group["head_ref"]
    prefix = f"refs/heads/gh-readonly-queue/{branch}/"
    locator = re.fullmatch(r"pr-([1-9][0-9]*)-[0-9a-f]{40}", queue_ref.removeprefix(prefix))
    require(queue_ref.startswith(prefix) and locator and env["GITHUB_REF"] == queue_ref
            and env["GITHUB_SHA"] == head, "unrecognized_merge_group")
    pr_path = f"{root}/pulls/{locator[1]}"
    base_path = f"{root}/git/ref/heads/{quote(branch)}"

    def pull_head(same_repo=False):
        pr = get(pr_path)
        require(pr["number"] == int(locator[1]) and pr["state"] == "open"
                and pr["base"]["ref"] == branch
                and pr["base"]["repo"]["full_name"] == repo, "pull_request_changed")
        require(sha(pr["base"]["sha"]) == base, "base_changed")
        if same_repo:
            require(pr["head"]["repo"]["full_name"] == repo, "not_same_repository")
        return sha(pr["head"]["sha"])

    source = pull_head()
    tree, parents = git_commit(get, root, head)
    # One direct squash/single-commit rebase, or one two-parent merge of the
    # located PR. A stacked queue parent (or an unknown shape) isn't reusable.
    require(parents == [base] or parents == [base, source], "unverified_queue_parents")
    source_tree, _ = git_commit(get, root, source)
    disjoint = source_tree != tree
    require(not disjoint or env.get("CHECK_ALLOW_DISJOINT") == "true", "tree_mismatch")
    if disjoint:
        require(pull_head(same_repo=True) == source, "pull_request_changed")
        subtree_proof(env["GITHUB_WORKSPACE"], base, source, head, source_tree, tree)
        # Disjointness only proves composability. The new base must also have
        # passed the trusted suite; otherwise it may already be broken.
        base_rows = check_rows(get, root, base, name, app_id)
        require(base_rows, "no_green_check_for_base")
        green_check(base_rows, age, now)
    rows = check_rows(get, root, source, name, app_id)
    green_check(rows, age, now)
    require(pull_head(same_repo=disjoint) == source, "pull_request_changed")
    require(check_rows(get, root, source, name, app_id) == rows, "check_runs_changed")
    if disjoint:
        require(check_rows(get, root, base, name, app_id) == base_rows, "check_runs_changed")
    current = get(base_path)
    require(current["ref"] == ref and current["object"]["type"] == "commit")
    require(sha(current["object"]["sha"]) == base, "base_changed")
    return source, tree, "disjoint_subtrees_verified" if disjoint else "tree_verified"


def evaluate(env, get=None, now=None):
    event_name = env.get("GITHUB_EVENT_NAME")
    if event_name != "merge_group":
        return "false", "", "", "non_merge_group"
    try:
        with open(env["GITHUB_EVENT_PATH"], encoding="utf-8") as event:
            payload = json.load(event)
        if get is None:
            require(env.get("CHECK_TOKEN"), "invalid_input")
            get = github_get(env["CHECK_TOKEN"])
        source, tree, reason = verify(get, env, payload, now or datetime.now(timezone.utc))
        return "true", source, tree, reason
    except Miss as miss:
        return "false", "", "", str(miss)
    except Exception:
        return "false", "", "", "invalid_evidence"


def main():
    names = ("short-circuit", "matched-commit", "tree-sha", "reason")
    result = evaluate(os.environ)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write("".join(f"{name}={value}\n" for name, value in zip(names, result)))


if __name__ == "__main__":
    main()
