"""Behavior of the exact-tree fast path and its full-CI fallback."""

import importlib.util
import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit


ACTION = Path(__file__).resolve().parents[1] / ".github/actions/tree-verified-check"
SPEC = importlib.util.spec_from_file_location("tree_verified_check", ACTION / "verify.py")
VERIFY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFY)
REPO = "example/repo"
ROOT = f"/repos/{REPO}"
BASE, QUEUE, HEAD, TREE, OTHER = (val * 40 for val in "abcde")
REF = f"refs/heads/gh-readonly-queue/main/pr-17-{BASE}"
CHECK_PATH = f"{ROOT}/commits/{HEAD}/check-runs"
PULL_PATH = f"{ROOT}/pulls/17"
BRANCH_PATH = f"{ROOT}/git/ref/heads/main"
QUEUE_PATH = f"{ROOT}/git/commits/{QUEUE}"
HEAD_PATH = f"{ROOT}/git/commits/{HEAD}"
NOW = datetime(2026, 11, 30, 7, 30, tzinfo=timezone.utc)


def commit(sha, tree, *parents):
    return {"sha": sha, "tree": {"sha": tree}, "parents": [{"sha": p} for p in parents]}


def check(id_=101, **changes):
    return {"id": id_, "name": "ci-ok", "app": {"id": 15368}, "head_sha": HEAD,
            "status": "completed", "conclusion": "success",
            "completed_at": "2026-11-30T07:20:00Z", **changes}


def make_scenario(tmp_path):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({
        "action": "checks_requested", "repository": {"full_name": REPO},
        "merge_group": {"head_sha": QUEUE, "head_ref": REF, "base_sha": BASE,
                        "base_ref": "refs/heads/main"},
    }))
    env = {"GITHUB_EVENT_NAME": "merge_group", "GITHUB_EVENT_PATH": str(event),
           "GITHUB_SHA": QUEUE, "GITHUB_REF": REF, "GITHUB_REPOSITORY": REPO,
           "CHECK_NAME": "ci-ok", "CHECK_APP_ID": "15368", "CHECK_MAX_AGE": "120",
           "CHECK_TOKEN": "test-token"}
    responses = {
        PULL_PATH: {"number": 17, "state": "open", "head": {"sha": HEAD},
                    "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}}},
        BRANCH_PATH: {"ref": "refs/heads/main", "object": {"sha": BASE, "type": "commit"}},
        QUEUE_PATH: commit(QUEUE, TREE, BASE),
        HEAD_PATH: commit(HEAD, TREE, OTHER),
        CHECK_PATH: {"total_count": 1, "check_runs": [check()]},
    }
    calls = []

    def get(path):
        parsed = urlsplit(path)
        calls.append(parsed.path)
        if parsed.path == CHECK_PATH:
            params = parse_qs(parsed.query)
            assert params == {"filter": ["all"], "check_name": [env["CHECK_NAME"]],
                              "app_id": [env["CHECK_APP_ID"]], "per_page": ["100"],
                              "page": [params["page"][0]]}
        return responses[parsed.path]

    return env, responses, get, calls


class TreeVerifiedCheckTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp_path = Path(temp.name)

    def scenario(self):
        return make_scenario(self.tmp_path)

    def test_reuses_fresh_success_on_identical_squash_tree(self):
        env, _, get, _ = self.scenario()
        assert VERIFY.evaluate(env, get, NOW) == ("true", HEAD, TREE, "tree_verified")

    def test_reuses_fresh_success_on_identical_two_parent_merge(self):
        env, responses, get, _ = self.scenario()
        responses[QUEUE_PATH] = commit(QUEUE, TREE, BASE, HEAD)
        assert VERIFY.evaluate(env, get, NOW) == ("true", HEAD, TREE, "tree_verified")

    def test_refuses_unproven_queue_or_pr(self):
        cases = [
                (PULL_PATH, ("base", "sha"), OTHER, "base_changed"),
                (BRANCH_PATH, ("object", "sha"), OTHER, "base_changed"),
                (HEAD_PATH, ("tree", "sha"), OTHER, "tree_mismatch"),
                (QUEUE_PATH, ("parents",), [{"sha": OTHER}, {"sha": HEAD}], "unverified_queue_parents"),
                (QUEUE_PATH, ("parents",), [{"sha": BASE}, {"sha": OTHER}], "unverified_queue_parents"),
                (QUEUE_PATH, ("parents",), [{"sha": BASE}, {"sha": HEAD}, {"sha": OTHER}], "unverified_queue_parents"),
                (QUEUE_PATH, ("sha",), OTHER, "invalid_evidence"),
                (PULL_PATH, ("state",), "closed", "pull_request_changed"),
                (CHECK_PATH, ("total_count",), 2, "invalid_evidence"),
            ]
        for path, keys, value, reason in cases:
            with self.subTest(case=(path, keys, value, reason)):
                env, responses, get, _ = self.scenario()
                row = responses[path]
                for key in keys[:-1]:
                    row = row[key]
                row[keys[-1]] = value
                assert VERIFY.evaluate(env, get, NOW) == ("false", "", "", reason)

    def test_refuses_untrusted_incomplete_or_stale_check(self):
        cases = [
                ({"app": {"id": 42}}, "unverified_app_id"),
                ({"app": {"id": "15368"}}, "unverified_app_id"),
                ({"name": "ci-ok / other"}, "invalid_evidence"),
                ({"head_sha": OTHER}, "invalid_evidence"),
                ({"conclusion": "failure"}, "no_green_check_for_tree"),
                ({"status": "queued", "conclusion": None, "completed_at": None}, "no_green_check_for_tree"),
                ({"completed_at": "2026-11-30T04:00:00Z"}, "check_outside_age_window"),
                ({"completed_at": "2026-11-30T07:31:00Z"}, "check_outside_age_window"),
            ]
        for changes, reason in cases:
            with self.subTest(case=(changes, reason)):
                env, responses, get, _ = self.scenario()
                responses[CHECK_PATH]["check_runs"][0].update(changes)
                assert VERIFY.evaluate(env, get, NOW) == ("false", "", "", reason)

    def test_no_reuse_after_a_newer_failure_or_pending_retry(self):
        cases = [
                (100, "completed", "2026-11-30T07:05:00Z", "true"),
                (100, "completed", "2026-11-30T07:25:00Z", "false"),
                (102, "completed", "2026-11-30T07:25:00Z", "false"),
                (102, "in_progress", None, "false"),
            ]
        for id_, status, finished, short_circuit in cases:
            with self.subTest(case=(id_, status, finished, short_circuit)):
                env, responses, get, _ = self.scenario()
                responses[CHECK_PATH].update(total_count=2, check_runs=[
                    check(), check(id_, status=status, conclusion="failure", completed_at=finished),
                ])
                assert VERIFY.evaluate(env, get, NOW)[0] == short_circuit

    def test_later_page_failure_overrides_green(self):
        env, responses, get, calls = self.scenario()
        responses[CHECK_PATH].update(total_count=101, check_runs=[check(i) for i in range(1, 101)])

        def paged(path):
            row = get(path)
            if "page=2" in path:
                return {"total_count": 101, "check_runs": [check(101, conclusion="failure")]}
            return row

        assert VERIFY.evaluate(env, paged, NOW) == ("false", "", "", "no_green_check_for_tree")
        assert calls.count(CHECK_PATH) == 2

    def test_evidence_changed_during_verification(self):
        cases = [
                (PULL_PATH, "pull_request_changed"), (CHECK_PATH, "check_runs_changed"),
            ]
        for changing_path, reason in cases:
            with self.subTest(case=(changing_path, reason)):
                env, _, get, calls = self.scenario()

                def changed(path):
                    row = get(path)
                    if path.startswith(changing_path) and calls.count(changing_path) == 2:
                        if changing_path == PULL_PATH:
                            return {**row, "head": {"sha": OTHER}}
                        return {**row, "check_runs": [check(102, conclusion="failure")]}
                    return row

                assert VERIFY.evaluate(env, changed, NOW) == ("false", "", "", reason)

    def test_non_merge_group_never_requests_api_or_reads_payload(self):
        env, _, get, calls = self.scenario()
        env.update(GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH="not-present")
        assert VERIFY.evaluate(env, get, NOW) == ("false", "", "", "non_merge_group")
        assert calls == []

    def test_api_failure_writes_false_and_main_returns_normally(self):
        cases = [
                TimeoutError("deadline"), HTTPError(None, 500, "server error", None, None),
                HTTPError(None, 429, "rate limit", None, None),
            ]
        for error in cases:
            with self.subTest(case=(error)):
                env, _, _, _ = self.scenario()
                output = self.tmp_path / "github-output"
                output.unlink(missing_ok=True)
                env["GITHUB_OUTPUT"] = str(output)

                class Unavailable:
                    def open(self, request, *, timeout):
                        assert request.full_url == f"https://api.github.com{PULL_PATH}"
                        assert timeout == 3
                        raise error

                with patch.dict(os.environ, env), patch.object(VERIFY, "build_opener", return_value=Unavailable()):
                    self.assertIsNone(VERIFY.main())
                assert output.read_text().splitlines() == [
                    "short-circuit=false", "matched-commit=", "tree-sha=", "reason=api_unavailable",
                ]
