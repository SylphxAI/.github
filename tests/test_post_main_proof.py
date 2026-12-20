#!/usr/bin/env python3
"""Producer/origin regressions shared by range selection and auto-revert."""
import copy
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = ROOT / ".github/actions/ci-range/post_main.py"
spec = importlib.util.spec_from_file_location("post_main", SOURCE)
proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proof)
REPO = "SylphxAI/sylphx"
SHA = "a" * 40


def run(id=1, sha=SHA, **fields):
    row = dict(id=id, event="push", head_branch="main", path=".github/workflows/verify.yml",
               repository=dict(id=12, full_name=REPO), head_repository=dict(id=12, full_name=REPO),
               workflow_id=34, check_suite_id=56, head_sha=sha, run_attempt=1,
               conclusion="failure")
    row.update(fields)
    return row


def objects(row, conclusion="success", job_id=300, check_id=30):
    # Run, job and check identities deliberately differ, as in the provider
    # contract exercised by cloud's legacy release proof fixtures.
    job = dict(id=job_id, run_id=row["id"], run_attempt=row["run_attempt"],
               head_sha=row["head_sha"], name="verified", status="completed", conclusion=conclusion,
               check_run_url=f"https://api.github.com/repos/{REPO}/check-runs/{check_id}")
    check = dict(id=check_id, app=dict(id=15368, slug="github-actions"), head_sha=row["head_sha"],
                 name="verified", check_suite=dict(id=row["check_suite_id"]), status="completed",
                 conclusion=conclusion,
                 details_url=f"https://github.com/{REPO}/actions/runs/{row['id']}/job/{job_id}")
    return job, check


class Forge:
    """GitHub's run list as read on 2026-11-01: 1,235 runs, and a 1,000-result cap.

    With any filter the pages stop at 1,000, page 11 is empty and reports
    total_count 0, while earlier pages report every run. The unfiltered list has
    no cap. Each commit has one run, newest first; `verdicts` maps a commit
    position to its `verified` conclusion and anything unset is a failure.
    """

    def __init__(self, count=1235, verdicts=None, other=None):
        self.commits = [f"{n:040x}" for n in range(1, count + 1)]
        self.verdicts = verdicts or {}
        self.rows = [run(count - n, sha) for n, sha in enumerate(self.commits)]
        self.rows += other or []
        self.reads = []

    def __call__(self, path):
        self.reads.append(path)
        if "/check-runs?" in path:
            sha = path.split("/commits/", 1)[1].split("/", 1)[0]
            index = self.commits.index(sha)
            verdict = self.verdicts.get(index, "failure")
            rows = [objects(self.rows[index], verdict)[1]] if verdict is not None else []
            return {"total_count": len(rows), "check_runs": rows}
        if "/commits?" in path:
            sha, size = path.split("sha=")[1].split("&per_page=")
            start = self.commits.index(sha)
            return [{"sha": head, "parents": [{"sha": p} for p in self.commits[i + 1:i + 2]]}
                    for i, head in enumerate(self.commits[start:start + int(size)], start)]
        if "/check-runs/" in path:
            return self.check
        if "/jobs?" in path:
            identity = int(path.split("/actions/runs/")[1].split("/")[0])
            row = next(r for r in self.rows if r["id"] == identity)
            verdict = self.verdicts.get(self.commits.index(row["head_sha"]), "failure")
            if verdict is None:     # A replaced run: cancelled, no jobs.
                return {"total_count": 0, "jobs": []}
            job, self.check = objects(row, verdict)
            return {"total_count": 1, "jobs": [job]}
        query = dict(part.split("=", 1) for part in path.split("?", 1)[1].split("&"))
        page = int(query["page"])
        rows = self.rows
        if "head_sha" in query:
            rows = [r for r in rows if r["head_sha"] == query["head_sha"]]
        elif "branch" in query or "event" in query or "status" in query:
            if page > 10:
                return {"total_count": 0, "workflow_runs": []}
            rows = [r for r in rows if r["head_branch"] == query["branch"]][:1000]
            return {"total_count": len(self.rows), "workflow_runs": rows[(page - 1) * 100:page * 100]}
        return {"total_count": len(rows), "workflow_runs": rows[(page - 1) * 100:page * 100]}


class ProofTest(unittest.TestCase):
    def test_handler_stages_the_single_canonical_post_main_source(self):
        self.assertFalse((ROOT / ".github/red_main/proof.py").exists())
        workflow = yaml.safe_load((ROOT / ".github/workflows/red-main.yml").read_text())
        jobs = workflow["jobs"]
        programs = next(s for s in jobs["red-main"]["steps"] if s.get("id") == "programs")
        self.assertIn(".github/actions/ci-range", programs["with"]["sparse-checkout"].splitlines())
        helpers = next(s for s in jobs["red-main"]["steps"] if s.get("id") == "helpers")
        self.assertIn("post_main.py", helpers["env"]["PROOF_SRC"])
        self.assertIn('install -m 600 "$PROOF_SRC" "$RUNNER_TEMP/red-main/proof.py"', helpers["run"])

    def test_only_full_post_main_origin_is_proof(self):
        self.assertTrue(proof.full_push(run(), REPO, "main", "verify.yml", SHA))
        for fields in (dict(event="workflow_dispatch"), dict(event="merge_group"),
                       dict(path=".github/workflows/recording.yml"), dict(head_branch="sylphx-verify/x"),
                       dict(head_sha="b" * 40), dict(head_repository=dict(id=88, full_name="attacker/cloud"))):
            self.assertFalse(proof.full_push(run(**fields), REPO, "main", "verify.yml", SHA), fields)

    def test_partial_null_and_invalid_producers_are_unknown_not_ineligible(self):
        partials = [None, {}, dict(run(), repository=None), dict(run(), head_repository=None)]
        for field in ("id", "workflow_id", "check_suite_id", "run_attempt", "event", "path",
                      "head_branch", "head_sha", "repository", "head_repository"):
            missing = run()
            missing.pop(field)
            partials.extend([missing, run(**{field: None})])
        partials.extend([run(id=0), run(id=True), run(head_sha="invalid"),
                         run(head_branch=""), run(path="invalid"), run(event="")])
        for row in partials:
            with self.subTest(row=row), patch.object(proof, "paged") as jobs:
                self.assertEqual(proof.checked_verdict(row, REPO, "main", "verify.yml"), "unknown")
                jobs.assert_not_called()

    def test_partial_newer_history_never_exposes_an_older_success(self):
        newer = run(2, check_suite_id=None)
        with patch.object(proof, "api", return_value={"total_count": 2, "workflow_runs": [run(1), newer]}), \
                patch.object(proof, "paged", wraps=proof.paged) as pages:
            self.assertEqual(proof.sha_verdict(REPO, "main", "verify.yml", SHA), "unknown")
            self.assertEqual(pages.call_count, 1)  # No older producer's jobs are read.
        for invalid in (None, {}, run(2, head_sha=None), run(2, run_attempt=None)):
            with self.subTest(row=invalid), patch.object(proof, "api", return_value={"total_count": 2, "workflow_runs": [run(1), invalid]}):
                with self.assertRaisesRegex(ValueError, "identity unavailable"):
                    proof.sha_verdict(REPO, "main", "verify.yml", SHA)

    def test_history_envelope_must_be_complete_and_consistent(self):
        def rows(start, n):
            return [run(i) for i in range(start, start + n)]
        bad = ({"workflow_runs": [run(1)]}, {"total_count": None, "workflow_runs": [run(1)]},
               {"total_count": "1", "workflow_runs": [run(1)]}, {"total_count": -1, "workflow_runs": []},
               {"total_count": True, "workflow_runs": [run(1)]},
               {"total_count": 2, "workflow_runs": [run(1)]},      # omitted newest
               {"total_count": 1, "workflow_runs": [run(1), run(2)]},
               {"total_count": 1, "workflow_runs": [run(1), run(1)]},
               {"total_count": 1, "workflow_runs": None})
        for body in bad:
            with self.subTest(body=body), patch.object(proof, "api", return_value=body):
                with self.assertRaises(ValueError):
                    proof.paged("p", "workflow_runs")
        pages = [dict(total_count=101, workflow_runs=rows(1, 100)), dict(total_count=101, workflow_runs=rows(101, 1))]
        with patch.object(proof, "api", side_effect=pages):
            self.assertEqual(len(proof.paged("p", "workflow_runs")), 101)
        pages = [dict(total_count=101, workflow_runs=rows(1, 100)), dict(total_count=102, workflow_runs=rows(101, 1))]
        with patch.object(proof, "api", side_effect=pages):
            with self.assertRaises(ValueError):
                proof.paged("p", "workflow_runs")
        with patch.object(proof, "api", side_effect=[dict(total_count=600, workflow_runs=rows(i * 100 + 1, 100)) for i in range(5)]):
            with self.assertRaisesRegex(ValueError, "exhausted"):
                proof.paged("p", "workflow_runs")
        with patch.object(proof, "api", side_effect=[dict(total_count=600, workflow_runs=rows(i * 100 + 1, 100)) for i in range(2)]):
            with self.assertRaisesRegex(ValueError, "exhausted"):
                proof.paged("p", "workflow_runs", limit=2)

    def test_jobs_reject_incomplete_counts_and_cross_page_duplicates(self):
        row = run()
        verified, _ = objects(row)
        first = dict(total_count=31, jobs=[verified] + [{"id": i} for i in range(1, 30)])
        for last, error in (
            (dict(total_count=32, jobs=[{"id": 30}]), "count/page inconsistent"),
            (dict(total_count=31, jobs=[]), "count/page inconsistent"),
            (dict(total_count=31, jobs=[{"id": 1}]), "identity unavailable or repeated"),
        ):
            with self.subTest(last=last), patch.object(proof, "api", side_effect=[first, last]) as api, \
                    patch.object(proof, "authenticated_job") as authenticated:
                with self.assertRaisesRegex(ValueError, error):
                    proof.checked_verdict(row, REPO, "main", "verify.yml")
                self.assertEqual(api.call_count, 2)
                authenticated.assert_not_called()

    def test_omitted_newest_same_sha_producer_never_exposes_older_proof(self):
        old = run(1)
        for verdict in ("success", "failure"):
            job, check = objects(old, verdict)
            def api(path):
                if "/runs?" in path:   # provider advertises two rows but returns only the older
                    return {"total_count": 2, "workflow_runs": [old]}
                if "/check-runs?" in path:
                    return {"total_count": 1, "check_runs": [objects(old)[1]]}
                if "/commits?" in path:
                    return [{"sha": "b" * 40, "parents": [{"sha": SHA}]}]
                return {"total_count": 1, "jobs": [job]} if "/jobs?" in path else check
            with self.subTest(older=verdict), patch.object(proof, "api", side_effect=api):
                with self.assertRaisesRegex(ValueError, "inconsistent"):
                    proof.sha_verdict(REPO, "main", "verify.yml", SHA)
                with self.assertRaisesRegex(ValueError, "inconsistent"):
                    proof.last_verified(REPO, "main", "verify.yml", "b" * 40, remote=True)

    def test_newest_same_sha_found_on_later_page(self):
        newest = run(300)
        job, check = objects(newest, "failure")
        pages = [dict(total_count=101, workflow_runs=[run(i) for i in range(1, 101)]),
                 dict(total_count=101, workflow_runs=[newest])]
        def api(path):
            if "/runs?" in path:
                return pages[int(path.rsplit("page=", 1)[1]) - 1]
            return {"total_count": 1, "jobs": [job]} if "/jobs?" in path else check
        with patch.object(proof, "api", side_effect=api):
            self.assertEqual(proof.sha_verdict(REPO, "main", "verify.yml", SHA), "failure")

    def test_ineligible_producer_is_distinct_from_unavailable_proof(self):
        for fields in (dict(event="workflow_dispatch"), dict(event="merge_group"),
                       dict(path=".github/workflows/recording.yml")):
            with self.subTest(fields=fields), patch.object(proof, "paged") as jobs:
                self.assertEqual(proof.checked_verdict(run(**fields), REPO, "main", "verify.yml"), "ineligible")
                jobs.assert_not_called()
        with patch.object(proof, "paged", return_value=[]):
            self.assertEqual(proof.checked_verdict(run(), REPO, "main", "verify.yml"), "unknown")

    def test_unavailable_proof_cannot_supply_a_base(self):
        row = run(sha="b" * 40)
        for failure in ("unknown", RuntimeError("HTTP 502")):
            with self.subTest(failure=failure), patch.object(proof, "push_runs", return_value=[row]), \
                    patch.object(proof, "has_successful_check", side_effect=lambda _repo, sha, _name: sha == row["head_sha"]), \
                    patch.object(proof, "remote_ancestors", return_value=[row["head_sha"]]), \
                    patch.object(proof, "checked_verdict", side_effect=failure if isinstance(failure, Exception) else None,
                                 return_value=failure):
                if isinstance(failure, Exception):
                    with self.assertRaisesRegex(RuntimeError, "HTTP 502"):
                        proof.last_verified(REPO, "main", "verify.yml", SHA, remote=True)
                else:
                    self.assertEqual(proof.last_verified(REPO, "main", "verify.yml", SHA, remote=True), "")

    def test_optional_publish_failure_does_not_erase_verified_success(self):
        row = run(conclusion="failure")
        job, check = objects(row)
        with patch.object(proof, "paged", return_value=[job]), patch.object(proof, "api", return_value=check):
            self.assertEqual(proof.checked_verdict(row, REPO, "main", "verify.yml"), "success")

    def test_distinct_job_and_check_ids_preserve_success_and_failure(self):
        row = run()
        for verdict in ("success", "failure"):
            with self.subTest(verdict=verdict):
                job, check = objects(row, verdict)
                self.assertEqual((row["id"], job["id"], check["id"]), (1, 300, 30))
                with patch.object(proof, "paged", return_value=[job]), \
                        patch.object(proof, "api", return_value=check) as read:
                    self.assertEqual(proof.checked_verdict(row, REPO, "main", "verify.yml"), verdict)
                    read.assert_called_once_with(f"repos/{REPO}/check-runs/30")

    def test_check_url_shape_is_validated_before_any_check_fetch(self):
        row = run()
        job, check = objects(row)
        url = job["check_run_url"]
        invalid = (None, 30, url.replace("https:", "http:"), url.replace("api.github.com", "evil.invalid"),
                   url.replace("api.github.com", "user@api.github.com"),
                   url.replace("api.github.com", "api.github.com:443"),
                   url.replace(REPO, "attacker/cloud"), url + "?x=1", url + "#x", url + "/",
                   url.replace("/30", "/0"), url.replace("/30", "/-30"),
                   url.replace("/30", "/030"), url.replace("/30", "/30/31"))
        for value in invalid:
            with self.subTest(url=value), patch.object(proof, "paged", return_value=[dict(job, check_run_url=value)]), \
                    patch.object(proof, "api", return_value=check) as read:
                self.assertEqual(proof.checked_verdict(row, REPO, "main", "verify.yml"), "unknown")
                read.assert_not_called()

    def test_failed_lane_selection_requires_valid_complete_job_evidence(self):
        job = dict(id=300, run_id=9, name="rust", status="completed", conclusion="failure")
        for invalid in (dict(name=None), dict(name=""), dict(name="rust\nother"),
                        dict(run_id=None), dict(run_id=8), dict(status="mystery"),
                        dict(conclusion=None), dict(conclusion="mystery")):
            with self.subTest(invalid=invalid), patch.object(proof, "paged", return_value=[dict(job, **invalid)]):
                with self.assertRaises(ValueError):
                    proof.failed_lanes(REPO, "9")
        with patch.object(proof, "paged", return_value=[job, dict(job, id=301, name="lint", conclusion="success")]):
            self.assertEqual(proof.failed_lanes(REPO, "9"), "rust")
        # A comma only matters in a lane that is joined into the list: a passing
        # lane may carry one, and a failing one is written with ';'.
        with patch.object(proof, "paged", return_value=[job, dict(job, id=301, name="a (b, c)", conclusion="success")]):
            self.assertEqual(proof.failed_lanes(REPO, "9"), "rust")
        with patch.object(proof, "paged", return_value=[dict(job, name="a (b, c)")]):
            self.assertEqual(proof.failed_lanes(REPO, "9"), "a (b; c)")
        with patch.object(proof, "api", return_value={"total_count": 2, "jobs": []}):
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                proof.failed_lanes(REPO, "9")

    def test_previous_run_reader_ignores_an_in_progress_non_lane_job(self):
        failed = dict(id=300, run_id=9, name="rust", status="completed", conclusion="failure")
        alert = dict(id=302, run_id=9, name="Red-main alert", status="in_progress", conclusion=None)
        queued = dict(id=303, run_id=9, name="publish", status="queued", conclusion=None)
        done = {"id": 9, "status": "completed", "conclusion": "failure"}
        with patch.object(proof, "paged", return_value=[alert, failed, queued]), \
                patch.object(proof, "api", return_value=done) as read:
            self.assertEqual(proof.failed_lanes(REPO, "9"), "rust")
            read.assert_called_once_with(f"repos/{REPO}/actions/runs/9")
        # No pending job: the run is not read again.
        with patch.object(proof, "paged", return_value=[failed]), \
                patch.object(proof, "api") as read:
            self.assertEqual(proof.failed_lanes(REPO, "9"), "rust")
            read.assert_not_called()

    def test_previous_run_reader_errors_when_the_run_is_still_active_or_unreadable(self):
        failed = dict(id=300, run_id=9, name="rust", status="completed", conclusion="failure")
        alert = dict(id=302, run_id=9, name="Red-main alert", status="in_progress", conclusion=None)
        for run in ({"id": 9, "status": "in_progress"}, {"id": 8, "status": "completed"}, None, []):
            with self.subTest(run=run), patch.object(proof, "paged", return_value=[failed, alert]), \
                    patch.object(proof, "api", return_value=run):
                with self.assertRaisesRegex(ValueError, "still active"):
                    proof.failed_lanes(REPO, "9")
        with patch.object(proof, "paged", return_value=[failed, alert]), \
                patch.object(proof, "api", side_effect=OSError("down")):
            with self.assertRaises(OSError):
                proof.failed_lanes(REPO, "9")

    def fake_gh(self, jobs, run=None):
        """Run the shipped CLI against a fake `gh` that serves one run and its jobs."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        bin_dir = pathlib.Path(temp.name)
        responses = {"jobs": {"total_count": len(jobs), "jobs": jobs}, "run": run}
        (bin_dir / "responses.json").write_text(json.dumps(responses))
        (bin_dir / "gh").write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            f"r = json.load(open({str(bin_dir / 'responses.json')!r}))\n"
            "path = sys.argv[2]\n"
            "body = r['jobs'] if '/jobs' in path else r['run']\n"
            "if body is None:\n    sys.exit(1)\n"
            "print('HTTP/2.0 200 OK\\n')\n"
            "print(json.dumps(body))\n")
        (bin_dir / "gh").chmod(0o755)
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", GH_TOKEN="x")
        return subprocess.run([sys.executable, str(SOURCE), "failed-lanes", REPO, "main", "verify.yml", "9"],
                              capture_output=True, text=True, env=env, timeout=60)

    def test_cli_returns_failed_lanes_past_an_in_progress_non_lane_job(self):
        jobs = [dict(id=300, run_id=9, name="rust", status="completed", conclusion="failure"),
                dict(id=301, run_id=9, name="lint", status="completed", conclusion="success"),
                dict(id=302, run_id=9, name="Red-main alert", status="in_progress", conclusion=None)]
        done = self.fake_gh(jobs, run={"id": 9, "status": "completed", "conclusion": "failure"})
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "rust"), done.stderr)

    def test_cli_reader_error_exits_non_zero_so_the_handler_alert_pages(self):
        jobs = [dict(id=300, run_id=9, name="rust", status="mystery", conclusion=None)]
        done = self.fake_gh(jobs)
        self.assertEqual(done.returncode, 1)
        self.assertIn("post-main proof unavailable", done.stderr)
        # An active run with a pending job is also an error, not a partial list.
        jobs = [dict(id=300, run_id=9, name="rust", status="completed", conclusion="failure"),
                dict(id=302, run_id=9, name="Red-main alert", status="in_progress", conclusion=None)]
        done = self.fake_gh(jobs, run={"id": 9, "status": "in_progress"})
        self.assertEqual(done.returncode, 1)
        # The handler pages on any failed step: the confirm step has no continue-on-error.
        workflow = yaml.safe_load((ROOT / ".github/workflows/red-main.yml").read_text())
        steps = {step["name"]: step for step in workflow["jobs"]["red-main"]["steps"]}
        self.assertEqual(steps["Alert that the red-main handler itself failed"]["if"], "failure()")
        self.assertNotIn("continue-on-error",
                         steps["Confirm the same unit failed on two consecutive completed runs"])

    def test_check_id_cli_uses_the_same_strict_link_for_annotations(self):
        job, _ = objects(run())
        output = io.StringIO()
        with patch.object(proof.sys, "argv", ["proof.py", "check-id", REPO]), \
                patch.object(proof.sys, "stdin", io.StringIO(json.dumps(job))), \
                patch.object(proof.sys, "stdout", output):
            proof.main()
        self.assertEqual(output.getvalue(), "30\n")
        with patch.object(proof.sys, "argv", ["proof.py", "check-id", REPO]), \
                patch.object(proof.sys, "stdin", io.StringIO(json.dumps(dict(job, check_run_url="https://evil.invalid/30")))):
            with self.assertRaisesRegex(ValueError, "invalid job check_run_url"):
                proof.main()

    def test_linked_check_and_actual_job_must_both_match(self):
        row = run()
        job, check = objects(row)
        for field, value in (("id", job["id"]),
                             ("details_url", check["details_url"].replace("/job/300", "/job/30")),
                             ("details_url", check["details_url"].replace("/job/300", "/job/301")),
                             ("conclusion", "failure")):
            with self.subTest(field=field, value=value), patch.object(proof, "paged", return_value=[job]), \
                    patch.object(proof, "api", return_value=dict(check, **{field: value})):
                self.assertEqual(proof.checked_verdict(row, REPO, "main", "verify.yml"), "unknown")

    def test_unknown_producer_or_job_membership_never_admits(self):
        row = run()
        job, check = objects(row)
        bad_checks = []
        for field, value in (("app", dict(id=1, slug="github-actions")), ("check_suite", dict(id=1)),
                             ("details_url", "https://example.invalid/run/1"), ("head_sha", "b" * 40)):
            bad = copy.deepcopy(check)
            bad[field] = value
            bad_checks.append(bad)
        for bad in bad_checks:
            with patch.object(proof, "paged", return_value=[job]), patch.object(proof, "api", return_value=bad):
                self.assertEqual(proof.checked_verdict(row, REPO, "main", "verify.yml"), "unknown")
        for field, value in (("run_attempt", 2), ("run_id", 2), ("check_run_url", "https://example.invalid/x")):
            bad = dict(job, **{field: value})
            with patch.object(proof, "paged", return_value=[bad]):
                self.assertEqual(proof.checked_verdict(row, REPO, "main", "verify.yml"), "unknown")

    def test_numeric_identity_aliases_are_not_authenticated(self):
        row = run()
        job, check = objects(row)
        for field in ("id", "run_id", "run_attempt"):
            for value in (float(job[field]), True):
                with self.subTest(job_field=field, value=value), patch.object(proof, "api", return_value=check):
                    self.assertFalse(proof.authenticated_job(row, dict(job, **{field: value}), REPO))
        for path in (("id",), ("app", "id"), ("check_suite", "id")):
            bad = copy.deepcopy(check)
            target = bad if len(path) == 1 else bad[path[0]]
            target[path[-1]] = float(target[path[-1]])
            with self.subTest(check_path=path), patch.object(proof, "api", return_value=bad):
                self.assertFalse(proof.authenticated_job(row, job, REPO))
        for bad in (None, [], dict(check, app=None), dict(check, check_suite=[])):
            with self.subTest(shape=bad), patch.object(proof, "api", return_value=bad):
                self.assertFalse(proof.authenticated_job(row, job, REPO))

    def test_diagnostic_and_merge_group_success_cannot_mask_main_failure(self):
        genuine = run(id=1)
        rows = [genuine, run(id=2, event="workflow_dispatch"), run(id=3, event="merge_group"),
                run(id=4, path=".github/workflows/recording.yml")]
        job, check = objects(genuine, "failure")
        def api(path):
            if "/runs?" in path:
                return {"total_count": len(rows), "workflow_runs": rows}
            if "/jobs?" in path:
                return {"total_count": 1, "jobs": [job]}
            return check
        with patch.object(proof, "api", side_effect=api):
            self.assertEqual(proof.sha_verdict(REPO, "main", "verify.yml", SHA), "failure")

    def test_base_is_newest_ancestor_not_newest_successful_workflow(self):
        bad, good = "b" * 40, "c" * 40
        rows = [run(id=1, sha=bad), run(id=2, sha=good)]
        # The later diagnostic/recording success is deliberately absent from
        # push_runs; the genuine failure at the closer ancestor still decides.
        with patch.object(proof, "push_runs", return_value=rows), \
                patch.object(proof, "has_successful_check", return_value=True), \
                patch.object(proof, "checked_verdict", side_effect=["failure", "success"]), \
                patch.object(proof.subprocess, "run", return_value=type("Result", (),
                             {"returncode": 0, "stdout": f"{bad}\n{good}\n"})()):
            self.assertEqual(proof.last_verified(REPO, "main", "verify.yml"), good)

    def test_newer_genuine_failure_not_hidden_by_older_run_rerun(self):
        old = run(1, run_attempt=99)
        newest = run(2, run_attempt=1)
        old_job, old_check = objects(old, "success", job_id=900, check_id=90)
        job, check = objects(newest, "failure")
        # The older run's rerun gets newer job/check ids, but cannot replace
        # the newest approved run as the proof for this SHA.
        self.assertGreater(old_job["id"], job["id"])
        self.assertGreater(old_check["id"], check["id"])
        for rows in ([old, newest], [newest, old]):
            with self.subTest(rows=rows), patch.object(proof, "push_runs", return_value=rows), \
                    patch.object(proof, "paged", return_value=[job]) as jobs, \
                    patch.object(proof, "api", return_value=check):
                self.assertEqual(proof.sha_verdict(REPO, "main", "verify.yml", SHA), "failure")
                jobs.assert_called_once_with(f"repos/{REPO}/actions/runs/2/jobs?filter=latest", "jobs")

    def test_latest_attempt_is_selected_only_within_the_newest_run(self):
        rows = [run(1, run_attempt=99), run(2, run_attempt=1), run(2, run_attempt=2)]
        self.assertEqual(proof.latest_run(rows, SHA), rows[2])

    def test_auto_revert_uses_helper_for_event_green_guard_and_baseline(self):
        text = (ROOT / ".github/workflows/red-main.yml").read_text()
        self.assertIn('read_proof run "$REPO" "$TRUNK" "$VERIFY_WORKFLOW" "$run_id"', text)
        self.assertIn('read_proof sha "$REPO" "$TRUNK" "$VERIFY_WORKFLOW" "$HEAD_SHA"', text)
        self.assertIn('proof.py" remote-base "$REPO" "$TRUNK" "$VERIFY_WORKFLOW" "$HEAD_SHA"', text)
        # The no-action guard and the helper ship in the checked-in programs.
        self.assertIn('if [ -f "$STATE_DIR/quiet" ]; then exit 0; fi',
                      (ROOT / ".github/red_main/lib.sh").read_text())
        for body in (text, *[p.read_text() for p in (ROOT / ".github/red_main").iterdir() if p.is_file()]):
            self.assertNotIn("status=success&per_page=1", body)
            self.assertNotIn("check_name=$name&filter=latest", body)


class BaseWalkTest(unittest.TestCase):
    """One run covers every commit since the last verified one (cloud#8893)."""

    def walk(self, forge):
        """`git rev-list` from a checkout at the forge's newest commit."""
        def rev_list(args, **_):
            self.assertEqual(args[-1], f"{forge.commits[0]}^")
            limit = int(args[3].split("=")[1])
            return type("Result", (), {"returncode": 0, "stdout": "\n".join(forge.commits[1:1 + limit])})()
        with patch.object(proof, "api", side_effect=forge), patch.object(proof.subprocess, "run", side_effect=rev_list):
            return proof.last_verified(REPO, "main", "verify.yml", forge.commits[0])

    def test_a_history_past_the_provider_cap_still_finds_its_base(self):
        forge = Forge(verdicts={3: "success"})
        self.assertEqual(self.walk(forge), forge.commits[3])

    def test_the_reads_follow_the_range_not_the_history(self):
        for count in (50, 1235, 5000):
            with self.subTest(count=count):
                forge = Forge(count=count, verdicts={1: None, 2: "failure", 3: "success"})
                self.assertEqual(self.walk(forge), forge.commits[3])
                listings = [path for path in forge.reads if "/actions/workflows/" in path]
                self.assertEqual(len(listings), 1)
                self.assertEqual(len([path for path in forge.reads if "/jobs?" in path]), 1)
                self.assertTrue(all("head_sha=" in path for path in listings), listings)
                self.assertLessEqual(len(forge.reads), 8)

    def test_cancelled_and_failed_ancestors_never_touch_jobs(self):
        forge = Forge(count=4, verdicts={1: "cancelled", 2: "failure", 3: "success"})
        self.assertEqual(self.walk(forge), forge.commits[3])
        jobs = [path for path in forge.reads if "/jobs?" in path]
        self.assertEqual(len(jobs), 1)
        self.assertIn(f"/runs/{forge.rows[3]['id']}/jobs?", jobs[0])
        checks = [path for path in forge.reads if "/check-runs?" in path]
        self.assertEqual(len(checks), 3)
        self.assertTrue(all("check_name=verified&app_id=15368&filter=all" in path for path in checks))

    def test_successful_hint_still_requires_authenticated_producer_and_linked_check(self):
        for mismatch in ("producer", "check_suite"):
            with self.subTest(mismatch=mismatch):
                forge = Forge(count=3, verdicts={1: "success"})
                def read(path):
                    body = forge(path)
                    if mismatch == "producer" and "/actions/workflows/" in path:
                        return dict(body, workflow_runs=[dict(row, event="workflow_dispatch")
                                                         for row in body["workflow_runs"]])
                    if mismatch == "check_suite" and "/check-runs/" in path:
                        return dict(body, check_suite={"id": 9999})
                    return body
                with patch.object(proof, "local_ancestors", return_value=forge.commits[1:]), \
                        patch.object(proof, "api", side_effect=read):
                    self.assertEqual(proof.last_verified(REPO, "main", "verify.yml"), "")
                self.assertEqual(sum("/check-runs/" in path for path in forge.reads), int(mismatch == "check_suite"))

    def test_incomplete_check_list_cannot_silently_expose_an_older_base(self):
        with patch.object(proof, "local_ancestors", return_value=[SHA, "b" * 40]), \
                patch.object(proof, "api", return_value={"total_count": 1, "check_runs": []}) as reader:
            with self.assertRaisesRegex(ValueError, "check_runs history count/page inconsistent"):
                proof.last_verified(REPO, "main", "verify.yml")
        reader.assert_called_once()

    def test_every_unverified_commit_stays_in_the_range(self):
        # A red commit nobody fixed, a replaced run with no jobs and a run with
        # no readable verdict are all walked over: the base is older than each.
        forge = Forge(verdicts={0: "failure", 1: None, 2: "cancelled", 3: "failure", 4: "skipped", 5: "success", 6: "success"})
        self.assertEqual(self.walk(forge), forge.commits[5])

    def test_the_head_is_never_its_own_base(self):
        forge = Forge(verdicts={0: "success", 1: "failure", 2: "success"})
        self.assertEqual(self.walk(forge), forge.commits[2])

    def test_the_walk_stops_at_its_limit_and_finds_no_base(self):
        forge = Forge(verdicts={proof.WALK_LIMIT + 1: "success"})
        self.assertEqual(self.walk(forge), "")
        self.assertEqual(len([path for path in forge.reads if "/check-runs?" in path]), proof.WALK_LIMIT)
        self.assertFalse(any("/actions/" in path for path in forge.reads))

    def test_a_success_at_the_limit_is_still_found(self):
        forge = Forge(verdicts={proof.WALK_LIMIT: "success"})
        self.assertEqual(self.walk(forge), forge.commits[proof.WALK_LIMIT])

    def test_a_failed_read_is_an_error_not_an_older_base(self):
        forge = Forge(verdicts={3: "success"})
        def flaky(path):
            if forge.commits[2] in path:
                raise RuntimeError("HTTP 502")
            return forge(path)
        listing = type("Result", (), {"returncode": 0, "stdout": "\n".join(forge.commits[1:])})()
        with patch.object(proof, "api", side_effect=flaky), patch.object(proof.subprocess, "run", return_value=listing), \
                self.assertRaisesRegex(RuntimeError, "HTTP 502"):
            proof.last_verified(REPO, "main", "verify.yml", forge.commits[0])

    def test_the_remote_walk_reads_the_same_base_from_one_parent_page(self):
        forge = Forge(verdicts={3: "success"})
        with patch.object(proof, "api", side_effect=forge):
            self.assertEqual(proof.last_verified(REPO, "main", "verify.yml", forge.commits[0], remote=True), forge.commits[3])
        self.assertEqual(sum("/commits?" in path for path in forge.reads), 1)

    def test_remote_red_main_can_reach_a_distant_proof_but_stays_bounded(self):
        for depth in (222, proof.REMOTE_WALK_LIMIT, proof.REMOTE_WALK_LIMIT + 1):
            forge = Forge(verdicts={depth: "success"})
            with self.subTest(depth=depth), patch.object(proof, "api", side_effect=forge):
                base = proof.last_verified(REPO, "main", "verify.yml", forge.commits[0], remote=True)
                self.assertEqual(base, forge.commits[depth] if depth <= proof.REMOTE_WALK_LIMIT else "")

    def test_a_root_commit_has_no_base(self):
        forge = Forge(count=1)
        with patch.object(proof, "api", side_effect=forge):
            self.assertEqual(proof.last_verified(REPO, "main", "verify.yml", forge.commits[0], remote=True), "")


class ProofReadRetryTest(unittest.TestCase):
    @staticmethod
    def reply(status, body=None, headers=""):
        return subprocess.CompletedProcess([], int(status != 200),
            f"HTTP/2.0 {status} Status\n{headers}\n{json.dumps(body)}", "")

    def test_jobs_502_then_200_recovers_the_authenticated_base(self):
        forge = Forge(count=4, verdicts={1: "success"})
        requests = []
        def gh(args, **kwargs):
            self.assertEqual(args[:2], ["gh", "api"])
            self.assertIn("--include", args)
            path = args[2]
            requests.append(path)
            if "/jobs?" in path and requests.count(path) == 1:
                return self.reply(502, headers="Retry-After: 3\n")
            return self.reply(200, forge(path))
        with patch.object(proof.subprocess, "run", side_effect=gh), \
                patch.object(proof.time, "sleep") as sleep:
            self.assertEqual(proof.last_verified(REPO, "main", "verify.yml", forge.commits[0], remote=True),
                             forge.commits[1])
        sleep.assert_called_once_with(3)
        jobs = [path for path in requests if "/jobs?" in path]
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0], jobs[1])
        self.assertEqual(sum("/check-runs/" in path for path in requests), 1)

    def test_jobs_complete_all_pages_with_retry_before_authenticating_verdict(self):
        row = run()
        verified, check = objects(row)
        jobs = [{"id": i} for i in range(1, 123)] + [verified]
        job_path = f"repos/{REPO}/actions/runs/1/jobs?filter=latest&per_page=30&page="
        responses = [self.reply(200, dict(total_count=123, jobs=jobs[i:i + 30]))
                     for i in range(0, len(jobs), 30)]
        responses.insert(1, self.reply(502))  # Retry the same page, not the next one.
        responses.append(self.reply(200, check))
        with patch.object(proof.subprocess, "run", side_effect=responses) as gh, \
                patch.object(proof.time, "sleep") as sleep:
            self.assertEqual(proof.checked_verdict(row, REPO, "main", "verify.yml"), "success")
        sleep.assert_called_once_with(1)
        self.assertEqual([call.args[0][2] for call in gh.call_args_list],
                         [f"{job_path}{i}" for i in (1, 2, 2, 3, 4, 5)] + [
                             f"repos/{REPO}/check-runs/30"])

    def test_persistent_jobs_502_never_accepts_an_older_base(self):
        forge = Forge(count=4, verdicts={1: "success", 2: "success"})
        requests = []
        def gh(args, **kwargs):
            path = args[2]
            requests.append(path)
            return self.reply(502) if "/jobs?" in path else self.reply(200, forge(path))
        with patch.object(proof.subprocess, "run", side_effect=gh), \
                patch.object(proof.time, "sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "HTTP 502"):
                proof.last_verified(REPO, "main", "verify.yml", forge.commits[0], remote=True)
        self.assertEqual([call.args for call in sleep.call_args_list], [(1,), (2,), (4,)])
        self.assertEqual(len(requests), 7)  # Parent, check list, run list, four reads of the same jobs page.
        self.assertEqual(len(set(requests[-4:])), 1)
        self.assertIn("/jobs?", requests[-1])

    def test_other_retryable_statuses_and_transport_errors(self):
        for failure in (self.reply(429), self.reply(503), self.reply(504),
                        subprocess.TimeoutExpired("gh", 35),
                        subprocess.CompletedProcess([], 1, "", "Get: read tcp: connection reset by peer")):
            with self.subTest(failure=failure), \
                    patch.object(proof.subprocess, "run", side_effect=[failure, self.reply(200, {"ok": True})]) as gh, \
                    patch.object(proof.time, "sleep") as sleep:
                self.assertEqual(proof.api("path"), {"ok": True})
                self.assertEqual(gh.call_count, 2)
                sleep.assert_called_once_with(1)

    def test_non_retryable_response_or_server_delay_over_budget_is_refused(self):
        for failure in (self.reply(401), self.reply(403), self.reply(404),
                        self.reply(429, headers="Retry-After: 60\n"),
                        self.reply(503, headers="Retry-After: invalid\n"),
                        subprocess.CompletedProcess([], 1, "", "x509: certificate signed by unknown authority")):
            with self.subTest(failure=failure), \
                    patch.object(proof.subprocess, "run", return_value=failure) as gh, \
                    patch.object(proof.time, "sleep") as sleep:
                with self.assertRaises(ValueError):
                    proof.api("path")
                gh.assert_called_once()
                sleep.assert_not_called()

    def test_retry_after_accepts_an_http_date(self):
        with patch.object(proof.time, "time", return_value=0):
            self.assertEqual(proof.retry_delay("retry-after: Thu, 01 Jan 1970 00:00:05 GMT\n", 2), 5)

    def test_successful_http_response_with_invalid_json_is_not_retried(self):
        response = subprocess.CompletedProcess([], 0, "HTTP/2.0 200 OK\n\nnot json", "")
        with patch.object(proof.subprocess, "run", return_value=response) as gh:
            with self.assertRaises(json.JSONDecodeError):
                proof.api("path")
        gh.assert_called_once()



class BranchHistoryTest(unittest.TestCase):
    def read(self, forge):
        with patch.object(proof, "api", side_effect=forge):
            return proof.branch_history(REPO, "main", "verify.yml")

    def test_every_run_is_read_past_the_provider_cap(self):
        forge = Forge()
        self.assertEqual(len(self.read(forge)), 1235)
        self.assertEqual(len(forge.reads), 13)
        self.assertTrue(all("event=" not in p and "branch=" not in p and "status=" not in p for p in forge.reads))

    def test_a_filtered_read_of_the_same_history_could_never_be_complete(self):
        with patch.object(proof, "api", side_effect=Forge()), self.assertRaisesRegex(ValueError, "inconsistent"):
            proof.paged("repos/o/r/actions/workflows/verify.yml/runs?event=push&branch=main", "workflow_runs",
                        limit=proof.RUN_PAGE_LIMIT)

    def test_runs_elsewhere_are_dropped_here_as_the_filter_did(self):
        other = [run(9000, event="workflow_dispatch"), run(9001, head_branch="sylphx-verify/x"),
                 run(9002, event="pull_request", head_repository=None)]
        self.assertEqual({row["id"] for row in self.read(Forge(count=2, other=other))}, {1, 2})
        # The trunk's own dispatched diagnostic never looks like a push.
        self.assertEqual({row["event"] for row in self.read(Forge(count=2, other=other))}, {"push"})

    def test_a_row_that_cannot_be_placed_reaches_the_origin_check(self):
        for field in ("event", "head_branch"):
            with self.subTest(field=field):
                bad = run(9000)
                bad.pop(field)
                forge = Forge(count=2, other=[bad])
                self.assertIn(9000, {row["id"] for row in self.read(forge)})
                # It stays a candidate, so it can only ever be unknown proof.
                with patch.object(proof, "api", side_effect=forge):
                    self.assertIn(9000, {row["id"] for row in proof.push_runs(REPO, "main", "verify.yml")})

    def test_a_history_past_the_bound_is_an_error_not_a_partial_list(self):
        pages = [dict(total_count=proof.RUN_PAGE_LIMIT * 100 + 1,
                      workflow_runs=[run(i * 100 + n + 1) for n in range(100)]) for i in range(proof.RUN_PAGE_LIMIT)]
        with patch.object(proof, "api", side_effect=pages), self.assertRaisesRegex(ValueError, "exhausted"):
            proof.branch_history(REPO, "main", "verify.yml")


if __name__ == "__main__":
    unittest.main()
