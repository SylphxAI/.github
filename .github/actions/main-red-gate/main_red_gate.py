#!/usr/bin/env python3
"""Stop the line: while the trunk is red and its way back is in motion, the merge queue admits only the revert or the fix.

Andon for the merge queue (docs/optimistic-merge.md). It runs in a merge group
only. The trunk is judged at the merge group's base SHA: the newest conclusive
Verify verdict on that commit or an ancestor decides. With `verdict-check`,
that exact workflow job decides even before trailing jobs finish; otherwise
the run conclusion decides. A later success clears an earlier failure. A
cancelled, skipped or superseded run is not an answer and is passed over (owner standards/dx.md:
a red trunk counts only a completed failure of the verifying run).

While red, a merge group is admitted when its pull request is the way back to
green: a revert (branch `auto-revert/*`, a title starting `Revert`, or the
red-main handler's `auto-revert` / `queue-jump:red-main` labels), a live-outage
fix (`queue-jump:outage`, which the handler never reverts either) or a pull
request labelled as the fix.

An ordinary merge group waits for a newer pending verdict instead of failing
immediately: poll every 60 seconds for up to `hold-minutes` (default 20). A
green verdict admits, a newer red verdict or an expired hold refuses. With
no pending verdict, an open revert or fix holds the line; otherwise the group
is admitted with a warning. Observe mode never waits or refuses. The red-main
handler reverts only after the same failure repeats on a second completed run,
and never reverts an infrastructure failure, a timed-out run or a run that did
not start; a queue that stayed shut on the first red would wait for a run that
nothing can start. The next change landing is what lets the handler decide. A
person can always pass a change with the fix label.

`mode: watch` is the other half of the andon: on a schedule in the caller's
ci.yml, it alerts when the trunk has stayed red past `watch-limit-minutes`
(30) WHATEVER the handler's verdict was. The handler reports a real failure by
tracing a culprit and reverting, and an infrastructure failure by reporting it
and never reverting; either report lands in a run's summary and an issue a
person may never open, and a trunk once stayed red for three days with every
reader taking the passing handler run as healthy. Watch files ONE issue per
repository, labelled `red-main-red-watchdog`, and comments on it for each
further red window. It reverts nothing and dispatches nothing.

Fail open: a state that cannot be read (API error, no verify run in sight)
admits, with a warning. A gate that jams the queue on its own fault is worse
than the red it guards against.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

FAILED = {"failure", "timed_out", "action_required", "startup_failure"}
REVERT_LABELS = {"auto-revert", "queue-jump:red-main"}
OUTAGE_LABEL = "queue-jump:outage"
WATCH_LABEL = "red-main-red-watchdog"
MERGE_GROUP_PR = re.compile(r"^(?:refs/heads/)?gh-readonly-queue/[^/].*?/pr-(\d+)-[0-9a-f]{7,40}$")
RUNS_PAGE_SIZE = 100
HISTORY_PAGE_LIMIT = 10


def trunk_state(runs: list[dict], branch: str) -> tuple[str, dict | None]:
    """('red'|'green'|'unknown', the deciding run) from push runs, newest first."""
    for run in runs:
        if run.get("event") != "push" or run.get("head_branch") != branch or run.get("status") != "completed":
            continue
        conclusion = run.get("conclusion")
        if conclusion in FAILED:
            return "red", run
        if conclusion == "success":
            return "green", run
        # cancelled, skipped, neutral, stale: superseded or not an answer
    return "unknown", None


def newer_unfinished_run(runs: list[dict], branch: str, deciding: dict | None) -> dict | None:
    """The newest push run on the trunk that has not finished and is newer than `deciding` (runs are newest first)."""
    for run in runs:
        if run is deciding:
            return None
        if run.get("event") == "push" and run.get("head_branch") == branch and run.get("status") != "completed":
            return run
    return None


def gate_runs(runs: list[dict], branch: str, base_sha: str, verdict_check: str,
              api: str, token: str, ancestry: dict[str, bool], deadline: float | None = None) -> list[dict]:
    """Project push runs onto verdict jobs, limited to ancestors of the group's base.

    Workflow jobs are scoped to this run's latest attempt, not checks on a SHA
    (which can also contain unrelated workflows). Read only through the newest
    conclusive verdict; older history cannot change the admission decision.
    """
    def _compare(target_sha: str) -> tuple[bool, object]:
        try:
            return True, _read(f"{api}/compare/{target_sha}...{base_sha}", token, deadline)
        except BaseException as exc:
            return False, exc

    eligible = [r for r in runs if r.get("event") == "push" and r.get("head_branch") == branch]
    prefetched: dict[str, tuple[bool, object]] = {}
    selected = []
    for idx, run in enumerate(eligible):
        sha = run.get("head_sha")
        if base_sha:
            if sha == base_sha:
                ancestry[sha] = True
            elif sha not in ancestry:
                if sha not in prefetched:
                    batch = []
                    for later in eligible[idx:]:
                        later_sha = later.get("head_sha")
                        if later_sha == base_sha or ancestry.get(later_sha) is True:
                            break
                        if later_sha not in ancestry and later_sha not in prefetched and later_sha not in batch:
                            batch.append(later_sha)
                            if len(batch) == 8:
                                break
                    if len(batch) > 1:
                        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                            for later_sha, outcome in zip(batch, pool.map(_compare, batch)):
                                prefetched[later_sha] = outcome
                    else:
                        prefetched[sha] = _compare(sha)
                ok, value = prefetched.pop(sha)
                if not ok:
                    if isinstance(value, urllib.error.HTTPError) and value.code == 403:
                        warn_ancestry_permission()
                    raise value
                ancestry[sha] = value.get("status") in {"ahead", "identical"}
            if not ancestry[sha]:
                continue
        projected = run
        if verdict_check:
            page = 1
            verdict = None
            while True:
                data = _read(f"{api}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100&page={page}", token, deadline)
                jobs = data.get("jobs", [])
                verdict = next((job for job in jobs if job.get("name") == verdict_check), None)
                if verdict is not None or len(jobs) < 100:
                    break
                page += 1
            # A missing verdict never borrows success from a different job or
            # the enclosing run. While the run is alive it is still in motion.
            projected = {**run, "status": verdict.get("status") if verdict else run.get("status"),
                         "conclusion": verdict.get("conclusion") if verdict else None}
        selected.append(projected)
        if projected.get("status") == "completed" and projected.get("conclusion") in FAILED | {"success"}:
            break
    return selected


def pr_number(head_ref: str) -> int | None:
    match = MERGE_GROUP_PR.match(head_ref or "")
    return int(match.group(1)) if match else None


def is_way_back(pull: dict, fix_label: str) -> str | None:
    """Why this pull request is a revert, an outage fix or the fix, or None."""
    labels = {(label.get("name") or "") for label in pull.get("labels", [])}
    head = (pull.get("head") or {}).get("ref") or ""
    title = (pull.get("title") or "").strip()
    if head.startswith("auto-revert/") or labels & REVERT_LABELS:
        return "revert from the red-main handler"
    if title.lower().startswith("revert"):
        return "revert"
    if OUTAGE_LABEL in labels:
        return "live-outage fix"
    if fix_label and fix_label in labels:
        return f"labelled {fix_label}"
    return None


def open_way_back(pulls: list[dict], fix_label: str) -> str | None:
    """Describe an open, non-draft revert or fix pull request (a draft cannot be queued), or None."""
    for pull in pulls:
        why = None if pull.get("draft") else is_way_back(pull, fix_label)
        if why:
            return f"pull request #{pull.get('number')} ({why}) is open"
    return None


def decide(state: str, pull: dict | None, mode: str, fix_label: str, motion: str | None) -> tuple[bool, str]:
    """(admit, message). `pull` None means the pull request could not be read; `motion` says what is already
    on its way to green (a running verify run, an open revert or fix), or None when nothing is."""
    if state != "red":
        return True, f"trunk is {state}: admitted"
    if pull is None:
        return True, "::warning::trunk is red but the pull request could not be read: admitted"
    why = is_way_back(pull, fix_label)
    if why:
        return True, f"trunk is red; this pull request is a way back to green ({why}): admitted"
    if motion is None:
        return True, ("::warning::trunk is red but nothing is on its way to green (no newer Verify run is running "
                      f"and no revert or `{fix_label}` pull request is open): admitted, so that the next completed "
                      "run can confirm the failure and let the red-main handler act")
    message = (f"trunk is red and {motion}: only a revert or a pull request labelled `{fix_label}` is admitted until "
               f"Verify is green again; this pull request is neither. Re-enqueue it once the trunk is green.")
    if mode != "enforce":
        return True, f"::warning::observe mode, would have refused: {message}"
    return False, f"::error::{message}"


def _get(url: str, token: str, timeout: float = 30) -> dict | list:
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


class HoldExpired(Exception):
    """The admission hold deadline elapsed, including refresh I/O."""


class HistoryIncomplete(Exception):
    """The history read budget ended before a conclusive baseline or history end."""


def _read(url: str, token: str, deadline: float | None = None) -> dict | list:
    if deadline is None:
        return _get(url, token)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise HoldExpired
    # urllib's timeout limits each socket operation, not the whole response.
    # A peer that trickles one byte before every socket timeout could therefore
    # keep this call alive past the hold. Run the blocking read separately and
    # bound the join, so the monotonic deadline covers connect and body reads.
    result: list[tuple[bool, object]] = []

    def read() -> None:
        try:
            result.append((True, _get(url, token, timeout=min(30, remaining))))
        except BaseException as exc:
            result.append((False, exc))

    worker = threading.Thread(target=read, daemon=True)
    worker.start()
    worker.join(remaining)
    if worker.is_alive() or time.monotonic() >= deadline:
        raise HoldExpired
    succeeded, value = result[0]
    if not succeeded:
        raise value
    data = value
    assert isinstance(data, (dict, list))
    return data


def warn_ancestry_permission() -> None:
    message = ("Commit ancestry read denied (HTTP 403). main-red-gate requires `contents: read` "
               "on the invoking job/token, alongside `actions: read` and `pull-requests: read`. "
               "Grant the missing permission in the caller; if already granted, check token repository access. "
               "This group is admitted with a warning (fail-open), not protected by the red-main gate.")
    print(f"::warning::{message}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as stream:
                stream.write(f"\n### main-red-gate: `contents: read` required\n\n{message}\n")
        except OSError as exc:
            print(f"::warning::cannot write ancestry permission warning to job summary ({exc})")


def _post(url: str, token: str, payload: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=30))


def red_minutes(run: dict, now: datetime.datetime) -> float | None:
    """How long the decisive red run has been red, or None when its age is unreadable."""
    stamp = run.get("created_at")
    if not isinstance(stamp, str) or not stamp:
        return None
    at = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if at.tzinfo is None:
        return None
    return (now - at).total_seconds() / 60.0


def watch_alert(repo: str, branch: str, run: dict, minutes: float, token: str) -> str:
    """File or comment on the ONE watchdog issue for a trunk red past the limit; return the message."""
    api = f"https://api.github.com/repos/{repo}"
    body = (f"The trunk `{branch}` of `{repo}` has been red for {minutes:.0f} minutes: "
            f"the newest conclusive {run.get('conclusion')} verify run is {run.get('html_url')} "
            f"on `{(run.get('head_sha') or '')[:9]}`. The red-main handler either classified it "
            "infrastructure (reported, never reverted) or has not finished; either way nothing pages "
            "a person. A safety net that fails silently is worse than none. Open the run, read the "
            "failed step, and forward-fix or re-run the net.")
    try:
        _post(f"{api}/labels", token, {"name": WATCH_LABEL, "color": "b60205",
                                       "description": "red-main watchdog alert"})
        _post(f"{api}/labels", token, {"name": "owner:ops", "color": "b60205",
                                       "description": "red-main watchdog alert"})
        open_issues = _get(f"{api}/issues?state=open&labels={WATCH_LABEL}&per_page=1", token)
        number = open_issues[0]["number"] if isinstance(open_issues, list) and open_issues else None
        if number:
            _post(f"{api}/issues/{number}/comments", token, {"body": body})
            return f"::error::trunk red {minutes:.0f} minutes; commented on the watchdog issue #{number}"
        created = _post(f"{api}/issues", token, {
            "title": f"{branch} is red past the watchdog limit", "body": body,
            "labels": [WATCH_LABEL, "owner:ops"]})
        return f"::error::trunk red {minutes:.0f} minutes; watchdog issue #{created.get('number')} opened"
    except urllib.error.HTTPError as exc:
        return f"::error::trunk red {minutes:.0f} minutes; the watchdog issue needs issues: write ({exc.code})"


def watch(env: dict, repo: str, token: str, branch: str, runs: list[dict], now: datetime.datetime) -> int:
    """Alert when the trunk has been red past the limit, whatever the handler's verdict was."""
    limit = float(env.get("WATCH_LIMIT_MINUTES", "30") or 30)
    state, run = trunk_state(runs, branch)
    if state != "red":
        print(f"watch: trunk is {state}: nothing to alert")
        return 0
    minutes = red_minutes(run, now)
    if minutes is None:
        print("::warning::watch: the red run's age could not be read: not alerting")
        return 0
    if minutes < limit:
        print(f"watch: trunk red {minutes:.0f} minutes (< {limit:.0f}): nothing to alert")
        return 0
    # A way back already in motion is the net working: do not page over it.
    try:
        pulls = _get(f"https://api.github.com/repos/{repo}/pulls?state=open&per_page=100", token)
        motion = open_way_back(pulls, env.get("FIX_LABEL", "main-red-fix"))
    except Exception as exc:
        print(f"::warning::watch: open pull requests could not be read ({exc}): alerting anyway")
        motion = None
    if motion:
        print(f"watch: trunk red {minutes:.0f} minutes but {motion}: nothing to alert")
        return 0
    print(watch_alert(repo, branch, run, minutes, token))
    return 0


def main() -> int:
    env = os.environ
    repo, token, branch = env["REPO"], env["TOKEN"], env.get("BASE_BRANCH", "main").removeprefix("refs/heads/")
    mode, fix_label = env.get("MODE", "enforce"), env.get("FIX_LABEL", "main-red-fix")
    api = f"https://api.github.com/repos/{repo}"
    if mode == "watch":
        # The scheduled half of the andon: no pull request, no merge group.
        try:
            data = _get(f"{api}/actions/workflows/{env['VERIFY_WORKFLOW']}/runs"
                        f"?event=push&branch={branch}&per_page=30", token)
        except Exception as exc:
            print(f"::warning::watch: cannot read {env['VERIFY_WORKFLOW']} runs ({exc}): not alerting")
            return 0
        return watch(env, repo, token, branch, data.get("workflow_runs", []),
                     datetime.datetime.now(datetime.timezone.utc))
    if env.get("EVENT_NAME") != "merge_group":
        print("not a merge group: nothing to gate")
        return 0
    try:
        hold_minutes = float(env.get("HOLD_MINUTES", "20") or 20)
        if not math.isfinite(hold_minutes) or hold_minutes < 0:
            raise ValueError("must be a finite non-negative number")
    except ValueError as exc:
        print(f"::error::invalid hold-minutes: {exc}")
        return 1
    # Both the merge group's base and ancestry answers are immutable during a hold.
    ancestry: dict[str, bool] = {}

    def read_runs(deadline: float | None = None) -> list[dict]:
        selected = []
        for page in range(1, HISTORY_PAGE_LIMIT + 1):
            data = _read(f"{api}/actions/workflows/{env['VERIFY_WORKFLOW']}/runs"
                         f"?event=push&branch={branch}&per_page={RUNS_PAGE_SIZE}&page={page}", token, deadline)
            history = data.get("workflow_runs", [])
            projected = gate_runs(history, branch, env.get("BASE_SHA", ""),
                                  env.get("VERDICT_CHECK", ""), api, token, ancestry, deadline)
            selected.extend(projected)
            if trunk_state(projected, branch)[0] != "unknown" or len(history) < RUNS_PAGE_SIZE:
                return selected
        raise HistoryIncomplete(f"workflow history read budget exhausted after {HISTORY_PAGE_LIMIT} pages "
                                f"({HISTORY_PAGE_LIMIT * RUNS_PAGE_SIZE} runs) without a conclusive base verdict")

    def incomplete_history(exc: HistoryIncomplete, deadline: float | None = None) -> int:
        if mode != "enforce":
            print(f"::warning::observe mode, would have refused: {exc}: admitted")
            return 0
        # Exhaustion is not evidence of green, but it must not block the way
        # back either. A failed/late eligibility read cannot turn the exhausted
        # history budget into an ordinary-group admission.
        number = pr_number(env.get("MERGE_GROUP_REF", ""))
        if number is not None:
            try:
                why = is_way_back(_read(f"{api}/pulls/{number}", token, deadline), fix_label)
                if why:
                    print(f"::warning::{exc}; this pull request is a way back to green ({why}): admitted")
                    return 0
            except Exception as error:
                print(f"::warning::cannot establish recovery eligibility ({error})")
        print(f"::error::{exc}: refused; re-enqueue after Verify establishes the base verdict")
        return 1

    try:
        runs = read_runs()
        state, run = trunk_state(runs, branch)
    except HistoryIncomplete as exc:
        return incomplete_history(exc)
    except Exception as exc:
        print(f"::warning::cannot read {env['VERIFY_WORKFLOW']} runs ({exc}): admitted")
        return 0
    if state != "red":
        print(f"trunk is {state}" + (f" (run {run['id']})" if run else "") + ": admitted")
        return 0
    print(f"trunk is red: {run.get('html_url')} on {run.get('head_sha', '')[:9]} concluded {run.get('conclusion')}")
    number = pr_number(env.get("MERGE_GROUP_REF", ""))
    pull = None
    if number is not None:
        try:
            pull = _get(f"{api}/pulls/{number}", token)
        except Exception as exc:
            print(f"::warning::cannot read pull request {number} ({exc})")
    motion = None
    if pull is not None and not is_way_back(pull, fix_label):
        running = newer_unfinished_run(runs, branch, run)
        if running and mode == "enforce":
            deadline = time.monotonic() + hold_minutes * 60
            initial_red = run.get("id")
            def expired() -> int:
                print(f"::error::hold expired after {hold_minutes:g} minutes: newer "
                      f"{env['VERIFY_WORKFLOW']} verdict is still pending ({running.get('html_url')}); "
                      "re-enqueue once the trunk is green or label its fix")
                return 1

            while running:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return expired()
                print(f"Holding merge group: newer {env['VERIFY_WORKFLOW']} verdict is pending "
                      f"({running.get('html_url')}); checking again in {min(60, remaining):g} seconds", flush=True)
                time.sleep(min(60, remaining))
                try:
                    runs = read_runs(deadline)
                    state, run = trunk_state(runs, branch)
                except HoldExpired:
                    return expired()
                except HistoryIncomplete as exc:
                    return incomplete_history(exc, deadline)
                except Exception as exc:
                    print(f"::warning::cannot refresh {env['VERIFY_WORKFLOW']} verdict ({exc}): admitted")
                    return 0
                if state != "red":
                    print(f"trunk is {state}: admitted after hold")
                    return 0
                # Labels and titles can change while the group waits. Re-read
                # the complete PR under the same deadline so a newly admitted
                # way back is never left waiting for a re-enqueue, even when
                # the refreshed verdict is red rather than merely pending.
                try:
                    pull = _read(f"{api}/pulls/{number}", token, deadline)
                except HoldExpired:
                    return expired()
                except Exception as exc:
                    print(f"::warning::cannot refresh pull request {number} ({exc}): admitted")
                    return 0
                if is_way_back(pull, fix_label):
                    why = is_way_back(pull, fix_label)
                    print(f"trunk is red; this pull request became a way back to green ({why}): admitted during hold")
                    return 0
                if run.get("id") != initial_red:
                    print(f"::error::newer {env['VERIFY_WORKFLOW']} verdict is red "
                          f"({run.get('html_url')}): refused after hold")
                    return 1
                running = newer_unfinished_run(runs, branch, run)
        if running:
            motion = f"a newer {env['VERIFY_WORKFLOW']} run is still running ({running.get('html_url')})"
        else:
            try:
                motion = open_way_back(_get(f"{api}/pulls?state=open&per_page=100", token), fix_label)
            except Exception as exc:
                print(f"::warning::cannot list open pull requests ({exc}): admitted")
                return 0
    admit, message = decide(state, pull, mode, fix_label, motion)
    print(message)
    return 0 if admit else 1


if __name__ == "__main__":
    sys.exit(main())
