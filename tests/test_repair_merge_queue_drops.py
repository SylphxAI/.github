from __future__ import annotations

import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import repair_merge_queue_drops as guard


NOW = dt.datetime(2026, 12, 5, 22, 20, 0, tzinfo=dt.timezone.utc)


def _pr(
    number: int,
    *,
    pr_id: str | None = None,
    state: str = "OPEN",
    is_draft: bool = False,
    merge_state: str = "CLEAN",
    auto_merge: bool = True,
    auto_merge_at: str = "2026-12-05T22:10:00Z",
    updated_at: str = "2026-12-05T22:15:00Z",
    queue_entry: dict | None = None,
) -> dict:
    return {
        "id": pr_id or f"PR_{number}",
        "number": number,
        "title": f"PR #{number}",
        "state": state,
        "isDraft": is_draft,
        "mergeStateStatus": merge_state,
        "updatedAt": updated_at,
        "autoMergeRequest": {"enabledAt": auto_merge_at} if auto_merge else None,
        "mergeQueueEntry": queue_entry,
    }


def _repo_payload(prs: list[dict], *, has_queue: bool = True, archived: bool = False, name: str = "SylphxAI/.github") -> dict:
    return {
        "repository": {
            "nameWithOwner": name,
            "isArchived": archived,
            "mergeQueue": {"id": "MQ_1"} if has_queue else None,
            "pullRequests": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": prs,
            },
        }
    }


class TestRepairMergeQueueDrops(unittest.TestCase):
    def test_select_dropped_prs_enforces_all_fail_closed_predicates(self) -> None:
        repo = _repo_payload(
            [
                _pr(101),  # eligible drop
                _pr(102, is_draft=True),  # draft -> skip
                _pr(103, auto_merge=False),  # un-armed -> NEVER enqueue
                _pr(104, merge_state="BLOCKED"),  # checks not clean -> skip
                _pr(105, merge_state="DIRTY"),  # conflict -> skip
                _pr(106, queue_entry={"id": "MQE_1", "position": 1, "state": "QUEUED"}),  # already queued -> skip
                _pr(107, updated_at="2026-12-05T22:19:45Z"),  # within 60s grace -> skip when min_age=60
            ]
        )["repository"]

        selected_zero = guard.select_dropped_prs(repo, now=NOW, min_age_seconds=0)
        self.assertEqual([p["number"] for p in selected_zero], [101, 107])

        selected_aged = guard.select_dropped_prs(repo, now=NOW, min_age_seconds=60)
        self.assertEqual([p["number"] for p in selected_aged], [101])

    def test_skips_repos_without_merge_queue_or_archived(self) -> None:
        self.assertEqual(guard.select_dropped_prs(_repo_payload([_pr(1)], has_queue=False)["repository"], now=NOW), [])
        self.assertEqual(guard.select_dropped_prs(_repo_payload([_pr(1)], archived=True)["repository"], now=NOW), [])

    def test_dry_run_never_mutates_and_apply_enqueues_idempotently(self) -> None:
        mutations: list[str] = []

        def transport(query: str, variables: dict) -> dict:
            if "enqueuePullRequest" in query:
                mutations.append(variables["pullRequestId"])
                return {
                    "enqueuePullRequest": {
                        "mergeQueueEntry": {"id": "MQE_9", "position": 1, "state": "QUEUED"}
                    }
                }
            return _repo_payload([_pr(680, pr_id="PR_680"), _pr(681, auto_merge=False)])

        dry = guard.run_guard(["SylphxAI/.github"], transport, apply=False, now=NOW)
        self.assertEqual(dry["dropped_count"], 1)
        self.assertEqual(dry["enqueued_count"], 0)
        self.assertEqual(mutations, [])

        applied = guard.run_guard(["SylphxAI/.github"], transport, apply=True, now=NOW)
        self.assertEqual(applied["dropped_count"], 1)
        self.assertEqual(applied["enqueued_count"], 1)
        self.assertEqual(applied["error_count"], 0)
        self.assertEqual(mutations, ["PR_680"])
        self.assertEqual(applied["repairs"][0]["position"], 1)

    def test_velocity_cap_limits_enqueues_per_run(self) -> None:
        mutations: list[str] = []

        def transport(query: str, variables: dict) -> dict:
            if "enqueuePullRequest" in query:
                mutations.append(variables["pullRequestId"])
                return {"enqueuePullRequest": {"mergeQueueEntry": {"id": "M", "position": len(mutations), "state": "QUEUED"}}}
            return _repo_payload([_pr(1, pr_id="PR_1"), _pr(2, pr_id="PR_2"), _pr(3, pr_id="PR_3")])

        res = guard.run_guard(["SylphxAI/.github"], transport, apply=True, max_repairs=2, now=NOW)
        self.assertEqual(res["dropped_count"], 3)
        self.assertEqual(res["enqueued_count"], 2)
        self.assertEqual(res["capped_count"], 1)
        self.assertEqual(res["error_count"], 0)
        self.assertEqual(mutations, ["PR_1", "PR_2"])

    def test_http_transport_retries_transient_502_and_fails_closed_on_403(self) -> None:
        sleeps: list[float] = []
        calls = {"n": 0}

        class _OkResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({"data": {"ok": True}}).encode("utf-8")

        def fake_urlopen(req, timeout=30):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {}, io.BytesIO(b"upstream 502"))
            return _OkResp()

        transport = guard.make_http_transport("tok", max_attempts=3, retry_base_seconds=0.1, sleep_fn=sleeps.append)
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            self.assertEqual(transport("query { viewer { login } }", {}), {"ok": True})
        self.assertEqual(calls["n"], 2)
        self.assertEqual(sleeps, [0.1])

        def fake_403(req, timeout=30):
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"denied"))

        sleeps.clear()
        with mock.patch("urllib.request.urlopen", side_effect=fake_403):
            with self.assertRaises(guard.GraphQLError):
                transport("query { viewer { login } }", {})
        self.assertEqual(sleeps, [])

    def test_benign_race_is_skipped_and_real_error_fails_closed(self) -> None:
        def race_transport(query: str, variables: dict) -> dict:
            if "enqueuePullRequest" in query:
                raise guard.GraphQLError("Pull request is already in the merge queue")
            return _repo_payload([_pr(10, pr_id="PR_10")])

        raced = guard.run_guard(["SylphxAI/.github"], race_transport, apply=True, now=NOW)
        self.assertEqual(raced["skipped_race_count"], 1)
        self.assertEqual(raced["error_count"], 0)

        def forbidden_transport(query: str, variables: dict) -> dict:
            if "enqueuePullRequest" in query:
                raise guard.GraphQLError("HTTP 403: Resource not accessible by integration")
            return _repo_payload([_pr(11, pr_id="PR_11")])

        failed = guard.run_guard(["SylphxAI/.github"], forbidden_transport, apply=True, now=NOW)
        self.assertEqual(failed["error_count"], 1)
        self.assertEqual(failed["repairs"][0]["action"], "error")

    def test_load_policy_repos_excludes_archived(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "repos.json"
            p.write_text(
                json.dumps(
                    {
                        "repositories": [
                            {"full_name": "SylphxAI/sylphx", "archived": False},
                            {"full_name": "SylphxAI/viszy", "archived": True},
                            {"full_name": "SylphxAI/sylphx", "archived": False},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(guard.load_policy_repos(p), ["SylphxAI/sylphx"])

    def test_workflow_contract(self) -> None:
        wf_path = ROOT / ".github/workflows/merge-queue-guard.yml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        triggers = wf.get("on") or wf.get(True)
        self.assertIn("workflow_run", triggers)
        self.assertIn("workflow_call", triggers)
        self.assertIn("push", triggers)
        wc = triggers["workflow_call"]
        self.assertIn("app-id", wc["inputs"])
        self.assertIn("app-private-key", wc["secrets"])
        self.assertIn("SYLPHX_BUILDER_PRIVATE_KEY", wc["secrets"])
        self.assertIn("token", wc["secrets"])
        self.assertFalse(wf["concurrency"]["cancel-in-progress"])
        job = wf["jobs"]["repair"]
        self.assertLessEqual(job["timeout-minutes"], 10)
        self.assertEqual(job["permissions"], {"contents": "write", "pull-requests": "write"})
        checkout = job["steps"][0]
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", checkout["uses"])
        self.assertFalse(checkout["with"]["persist-credentials"])
        self.assertEqual(checkout["with"]["repository"], "SylphxAI/.github")
        self.assertEqual(checkout["with"]["ref"], "${{ job.workflow_sha }}")
        app_step = job["steps"][2]
        self.assertIn("actions/create-github-app-token@64ab729a6294000f5aa4a4bc0b73d1f32bc45510", app_step["uses"])
        self.assertEqual(app_step["with"]["repositories"], "${{ github.event.repository.name }}")
        self.assertEqual(app_step["with"]["permission-contents"], "write")
        self.assertEqual(app_step["with"]["permission-pull-requests"], "write")
        repair_step = job["steps"][3]
        self.assertEqual(
            repair_step["env"]["GH_TOKEN"],
            "${{ steps.app-token.outputs.token || secrets.token || github.token }}",
        )


if __name__ == "__main__":
    unittest.main()
