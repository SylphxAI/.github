#!/usr/bin/env python3
"""Tests for per-lane ancestor tree-equivalence proof reuse (.github/actions/ci-range/lane_reuse.py)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ACTION_DIR = ROOT / ".github/actions/ci-range"
sys.path.insert(0, str(ACTION_DIR))

import ci_range
import lane_reuse
import post_main as proof

REPO = "Cubeage/cubeage-platform"
REPO_ID = 424242
WORKFLOW_FILE = "verify.yml"
WORKFLOW_PATH = ".github/workflows/verify.yml"
WORKFLOW_ID = 777
BRANCH = "main"
BASE = "0" * 40
ANC_1 = "1" * 40
ANC_2 = "2" * 40
HEAD = "3" * 40


def make_run(run_id: int, sha: str, *, event: str = "push", conclusion: str = "failure") -> dict:
    return {
        "id": run_id,
        "workflow_id": WORKFLOW_ID,
        "check_suite_id": run_id + 1000,
        "run_attempt": 1,
        "event": event,
        "path": WORKFLOW_PATH,
        "head_branch": BRANCH,
        "head_sha": sha,
        "status": "completed",
        "conclusion": conclusion,
        "repository": {"id": REPO_ID, "full_name": REPO},
        "head_repository": {"id": REPO_ID, "full_name": REPO},
    }


def make_job(job_id: int, run_id: int, sha: str, name: str, *, conclusion: str = "success") -> dict:
    return {
        "id": job_id,
        "run_id": run_id,
        "head_sha": sha,
        "name": name,
        "status": "completed",
        "conclusion": conclusion,
        "check_run_url": f"https://api.github.com/repos/{REPO}/check-runs/{job_id + 500}",
    }


def make_payload(sha: str = HEAD) -> dict:
    return {
        "ref": f"refs/heads/{BRANCH}",
        "after": sha,
        "deleted": False,
        "repository": {"id": REPO_ID, "full_name": REPO, "default_branch": BRANCH},
    }


class LaneReuseTest(unittest.TestCase):
    lanes = {
        "rust": ["crates/*", "Cargo.toml", "Cargo.lock"],
        "web": ["apps/web-solid/*", "packages/*"],
    }
    global_rules = ci_range.parse_global_patterns(".github/*")

    def run_select(self, diffs: dict[str, list[str]], runs_by_sha: dict[str, list[dict]], jobs_by_run: dict[int, list[dict]], *, mapping: dict | None = None):
        if mapping is None:
            mapping = {"rust": ["rust / Rust tests"], "web": ["Web"]}

        def fake_git(*args, check=True, strip=True):
            if args[0] == "rev-list":
                return f"{ANC_1}\n{ANC_2}\n"
            if args[0] == "diff":
                anc = args[4]
                paths = diffs.get(anc, [])
                return ("\0".join(paths) + "\0") if paths else ""
            raise AssertionError(f"unexpected git args: {args}")

        def fake_api(path: str):
            if path == f"repos/{REPO}/actions/workflows/{WORKFLOW_FILE}":
                return {"id": WORKFLOW_ID, "path": WORKFLOW_PATH, "state": "active"}
            raise AssertionError(f"unexpected api path: {path}")

        def fake_paged(path: str, key: str):
            if key == "workflow_runs":
                sha = path.split("head_sha=", 1)[1]
                return runs_by_sha.get(sha, [])
            if key == "jobs":
                run_id = int(path.split("/runs/", 1)[1].split("/", 1)[0])
                return jobs_by_run.get(run_id, [])
            raise AssertionError(f"unexpected paged: {path} {key}")

        env = {
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_REF": f"refs/heads/{BRANCH}",
            "GITHUB_SHA": HEAD,
            "LANE_PROOF_JOBS": json.dumps(mapping),
        }
        with patch.dict(os.environ, env, clear=False), \
                patch.object(proof, "api", side_effect=fake_api), \
                patch.object(proof, "paged", side_effect=fake_paged), \
                patch.object(proof, "authenticated_job", return_value=True):
            return lane_reuse.select(
                "push", make_payload(), BRANCH, HEAD, WORKFLOW_FILE, BASE,
                self.lanes, self.global_rules, ci_range.matches_global, fake_git,
                {"rust": True, "web": True}, {"rust": False, "web": False}, {},
            )

    def test_reuses_unchanged_rust_lane_across_red_main_hotfix(self):
        # ANC_1 failed Web (so aggregate verified failed), but passed Rust.
        # HEAD only changed apps/web-solid/src/login.ts -> Rust inputs identical to ANC_1.
        run1 = make_run(9001, ANC_1, conclusion="failure")
        jobs1 = [
            make_job(101, 9001, ANC_1, "rust / Rust tests", conclusion="success"),
            make_job(102, 9001, ANC_1, "Web", conclusion="failure"),
        ]
        execute, reused, evidence = self.run_select(
            {ANC_1: ["apps/web-solid/src/login.ts"], ANC_2: ["apps/web-solid/src/login.ts", "crates/server/src/main.rs"]},
            {ANC_1: [run1]},
            {9001: jobs1},
        )
        self.assertEqual(execute, {"rust": False, "web": True})
        self.assertEqual(reused, {"rust": True, "web": False})
        self.assertEqual(evidence["lane_proofs"]["rust"]["ancestor"], ANC_1)
        self.assertEqual(evidence["lane_proofs"]["rust"]["run"], 9001)

    def test_changed_lane_input_blocks_reuse(self):
        run1 = make_run(9001, ANC_1, conclusion="failure")
        jobs1 = [make_job(101, 9001, ANC_1, "rust / Rust tests", conclusion="success")]
        execute, reused, evidence = self.run_select(
            {ANC_1: ["crates/server/src/main.rs"]},
            {ANC_1: [run1]},
            {9001: jobs1},
        )
        self.assertEqual(execute, {"rust": True, "web": True})
        self.assertEqual(reused, {"rust": False, "web": False})
        self.assertNotIn("lane_proofs", evidence)

    def test_global_ci_change_blocks_all_lane_reuse(self):
        run1 = make_run(9001, ANC_1, conclusion="failure")
        jobs1 = [make_job(101, 9001, ANC_1, "rust / Rust tests", conclusion="success")]
        execute, reused, evidence = self.run_select(
            {ANC_1: [".github/workflows/verify.yml"]},
            {ANC_1: [run1]},
            {9001: jobs1},
        )
        self.assertEqual(execute, {"rust": True, "web": True})
        self.assertEqual(reused, {"rust": False, "web": False})

    def test_unauthenticated_job_fails_closed(self):
        run1 = make_run(9001, ANC_1, conclusion="failure")
        jobs1 = [make_job(101, 9001, ANC_1, "rust / Rust tests", conclusion="success")]
        with patch.object(proof, "authenticated_job", return_value=False):
            # Override the inner patch by calling directly
            def fake_git(*args, check=True, strip=True):
                if args[0] == "rev-list":
                    return f"{ANC_1}\n"
                return "apps/web-solid/src/login.ts\0"

            with patch.dict(os.environ, {
                "GITHUB_REPOSITORY": REPO,
                "GITHUB_REF": f"refs/heads/{BRANCH}",
                "GITHUB_SHA": HEAD,
                "LANE_PROOF_JOBS": json.dumps({"rust": ["rust / Rust tests"]}),
            }, clear=False), \
                    patch.object(proof, "api", return_value={"id": WORKFLOW_ID, "path": WORKFLOW_PATH, "state": "active"}), \
                    patch.object(proof, "paged", side_effect=lambda p, k: [run1] if k == "workflow_runs" else jobs1):
                execute, reused, _ = lane_reuse.select(
                    "push", make_payload(), BRANCH, HEAD, WORKFLOW_FILE, BASE,
                    self.lanes, self.global_rules, ci_range.matches_global, fake_git,
                    {"rust": True, "web": True}, {"rust": False, "web": False}, {},
                )
        self.assertEqual(execute, {"rust": True, "web": True})
        self.assertEqual(reused, {"rust": False, "web": False})


if __name__ == "__main__":
    unittest.main()
