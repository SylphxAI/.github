"""Run the audit against real Git histories and exercise the workflow output contract."""
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest

import yaml

from scripts.merge_lane import expression


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/circuit_breaker_audit.py"
ACTION = ROOT / ".github/actions/circuit-breaker-audit/action.yml"
AS_OF = "2026-02-15T12:00:00Z"
WORKFLOW = ROOT / ".github/workflows/circuit-breaker-audit.yml"
TEST_BEARER = "fake-test-bearer"
RUN_ENV = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "SylphxAI/example",
           "GITHUB_RUN_ID": "123456"}


@contextmanager
def receiver(*statuses, location=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            calls.append((self.path, self.headers, json.loads(body)))
            status = statuses[min(len(calls) - 1, len(statuses) - 1)]
            # Imitate a server that echoes the credential even in the status reason.
            authorization = self.headers.get("Authorization", "")
            self.send_response(status, authorization if status >= 400 else None)
            if location:
                self.send_header("Location", location)
            self.end_headers()
            if status >= 400:
                self.wfile.write(authorization.encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            thread.join()


class WorkflowRouting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
        cls.jobs = cls.workflow["jobs"]

    def route(self, event, operation=None, *, cron="", repo=".github", branch="main",
              ref_type="branch", owner="SylphxAI", apply=False):
        if operation is None:
            trigger = "workflow_call" if repo != ".github" else event
            if trigger != "schedule":
                operation = self.workflow["on"][trigger]["inputs"]["operation"]["default"]
        context = {
            "github.workflow_ref": {f"{owner}/{repo}/.github/workflows/{WORKFLOW.name}@refs/heads/{branch}"},
            "github.event_name": {event}, "github.event.schedule": {cron},
            "github.repository_owner": {owner}, "github.event.repository.default_branch": {"main"},
            "github.ref_name": {branch}, "github.ref_type": {ref_type},
            "inputs.operation": {operation}, "inputs.apply": {apply},
        }

        def evaluate(condition):
            errors = []
            values = expression(condition, context, condition=True, errors=errors)
            self.assertEqual(errors, [])
            self.assertIn(values, ({True}, {False}))
            return values == {True}

        selected = [name for name, job in self.jobs.items() if evaluate(job["if"])]
        self.assertLessEqual(len(selected), 1)
        if selected == ["prune"] and evaluate(self.jobs["prune"]["env"]["APPLY_POLICY"]):
            return "prune-apply"
        return selected[0] if selected else None

    def test_schedules_and_dispatches_are_exclusive(self):
        scheduled = {"41 6 * * 1": "audit", "37 3 * * *": "prune-apply",
                     "23 4 * * 1": "reconcile", "17 3 * * 1": "check"}
        self.assertCountEqual([row["cron"] for row in self.workflow["on"]["schedule"]], scheduled)
        for cron, job in scheduled.items():
            self.assertEqual(self.route("schedule", cron=cron), job)
            self.assertEqual(self.route("schedule", repo="infra", cron=cron), "audit")
        manual = {"audit": "audit", "prune": "prune", "baseline": "reconcile",
                  "consumers": "check", "oracle": "oracle"}
        inputs = self.workflow["on"]["workflow_dispatch"]["inputs"]
        self.assertCountEqual(inputs["operation"]["options"], manual)
        self.assertEqual(self.route("workflow_dispatch"), "audit")
        for operation, job in manual.items():
            self.assertEqual(self.route("workflow_dispatch", operation), job)
            if operation in ("audit", "prune", "baseline"):
                self.assertIsNone(self.route("workflow_dispatch", operation, branch="topic"))
                self.assertIsNone(self.route("workflow_dispatch", operation, ref_type="tag"))
        self.assertEqual(self.route("workflow_dispatch", "prune", apply=True), "prune-apply")

    def test_inherited_events_never_select_maintenance_by_accident(self):
        for repo, minute in (("infra", 11), ("sylphx", 23), ("anyagents", 35)):
            self.assertEqual(self.route("schedule", repo=repo, cron=f"{minute} 6 * * *"), "audit")
            self.assertEqual(self.route("workflow_dispatch", repo=repo, branch="topic"), "audit")
        for op in ("baseline", "consumers"):
            self.assertIsNone(self.route("workflow_dispatch", op, repo="infra"))
        self.assertEqual(self.route("push", repo="infra", branch="topic"), "audit")
        self.assertEqual(self.route("push", "oracle", repo="infra"), "oracle")
        self.assertEqual(self.route("schedule", "prune", repo="infra", cron="37 3 * * *"), "prune")
        self.assertEqual(self.route("schedule", "prune", repo="infra", apply=True), "prune-apply")
        self.assertIsNone(self.route("pull_request", "prune", repo="infra", apply=True))
        self.assertIsNone(self.route("workflow_dispatch", "prune", repo="example", owner="other"))

    def test_read_only_callers_and_job_scoped_concurrency(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("concurrency", self.workflow)
        for job in self.jobs.values():
            self.assertNotIn("permissions", job)  # GitHub checks even skipped jobs
        groups = {"prune": "actions-cache-retention-${{ github.repository_id }}",
                  "reconcile": "repository-baseline", "check": "Public repository consumers"}
        for name, group in groups.items():
            self.assertEqual(self.jobs[name]["concurrency"], {"group": group, "cancel-in-progress": "false"})
        prune = self.jobs["prune"]
        self.assertEqual(prune["environment"], "actions-cache-retention")
        mint = prune["steps"][-2]["with"]
        self.assertNotIn("owner", mint)
        self.assertNotIn("repositories", mint)
        self.assertEqual(mint["permission-contents"], "read")
        self.assertEqual(mint["permission-pull-requests"], "read")
        for apply, grant in (("true", "write"), ("false", "read")):
            self.assertEqual(expression(mint["permission-actions"], {"env.APPLY_POLICY": {apply}}), {grant})
        self.assertEqual(prune["steps"][-1]["env"]["GH_TOKEN"], "${{ steps.cache-token.outputs.token }}")


class CircuitBreaker(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.init(self.repo)

    def git(self, repo, *args, date="2026-02-14T12:00:00Z"):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE,
            env={**os.environ, "GIT_AUTHOR_NAME": "Audit Test", "GIT_AUTHOR_EMAIL": "audit@example.invalid",
                 "GIT_COMMITTER_NAME": "Audit Test", "GIT_COMMITTER_EMAIL": "audit@example.invalid",
                 "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
        )

    def init(self, repo):
        repo.mkdir()
        self.git(repo, "init", "-q", "-b", "main")

    def commit(self, edits, date="2026-02-14T12:00:00Z", repo=None):
        repo = repo or self.repo
        for name, content in edits.items():
            path = repo / name
            if content is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", "fixture", date=date)

    def audit(self, *flags, repos=None, env=None):
        clean_env = {key: value for key, value in os.environ.items()
                     if key != "PROJECT_TARGETS_TOKEN" and key not in RUN_ENV}
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--as-of", AS_OF, *flags, *(map(str, repos or [self.repo]))],
            capture_output=True, text=True, env={**clean_env, **(env or {})}, timeout=20,
        )

    def test_window_boundaries_threshold_and_unmatched_paths(self):
        paths = ["policy/nested/rule.yml", ".github/actions/a/action.yml", ".github/workflows/ci.yml",
                 "test/ALLOWLIST.json", "NetworkPolicy.yml", "ValidatingAdmissionPolicy.yml", "cilium.yml",
                 "kyverno.yml", "firewall.yml", "guard.py", "ruleset.json", "scrubber.py", "ssrf.ts",
                 "security-gate.sh"]
        for i, day in enumerate(["2026-02-01T11:59:59Z", "2026-02-01T12:00:00Z", "2026-02-08T00:00:00Z",
                                 AS_OF, "2026-02-15T12:00:01Z"]):
            self.commit({name: str(i) for name in [*paths, "README.md"]} |
                        ({"policy/twice.yml": str(i)} if i in (0, 2, 3) else {}), day)
        result = self.audit("--fail-on-trip")
        self.assertEqual(result.returncode, 1, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["since"], "2026-02-01T12:00:00+00:00")
        self.assertEqual(data["repositories"][0]["trips"],
                         [{"path": path, "touches": 3} for path in sorted(paths)])
        self.assertEqual(self.metrics(data["repositories"][0]), (3, 3, 100.0))
        self.assertIn(" | 3 | 3 | 100.0% |", result.stderr)
        self.assertIn("3-Patch Circuit Breaker tripped — STOP patching, refactor root boundary!", result.stderr)
        self.assertEqual(self.audit().returncode, 0)
        for flags in [("--max-touches", "3"), ("--days", "1")]:
            clean = self.audit("--fail-on-trip", *flags)
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertFalse(json.loads(clean.stdout)["tripped"])

    @staticmethod
    def metrics(repo):
        return repo["total_commits"], repo["policy_commits"], repo["policy_commit_share_pct"]

    def test_zero_commits_in_window(self):
        self.commit({"policy/old": "a"}, "2026-01-01T00:00:00Z")
        result = self.audit("--max-policy-share", "0")
        self.assertEqual(result.returncode, 0, result.stderr)
        repo, = json.loads(result.stdout)["repositories"]
        self.assertEqual(self.metrics(repo), (0, 0, 0.0))
        self.assertFalse(repo["policy_share_exceeded"])
        self.assertIn(" | 0 | 0 | 0.0% |", result.stderr)

    def test_mixed_commits_count_once_even_for_multiple_policy_paths(self):
        self.commit({"policy/a": "a", ".github/workflows/b.yml": "b", "README.md": "notes"})
        self.commit({"README.md": "more notes"})
        self.git(self.repo, "commit", "--allow-empty", "-qm", "empty fixture")
        result = self.audit()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        repo, = report["repositories"]
        self.assertEqual(self.metrics(repo), (3, 1, 33.3))
        self.assertEqual(repo["matched_paths"], 2)
        self.assertEqual(repo["trips"], [])
        self.assertNotIn("max_policy_share", report)
        self.assertIn(" | 3 | 1 | 33.3% |", result.stderr)

    def test_policy_share_limit_is_independent_of_path_trips(self):
        self.commit({"policy/a": "a"})
        self.commit({"README.md": "notes"})
        self.commit({"README.md": "more notes"})
        for threshold, exceeded in [("33.3", True), ("33.4", False), ("100", False)]:
            for flags in ((), ("--fail-on-trip",)):
                with self.subTest(threshold=threshold, flags=flags):
                    result = self.audit("--max-policy-share", threshold, *flags)
                    self.assertEqual(result.returncode, int(bool(flags) and exceeded), result.stderr)
                    report = json.loads(result.stdout)
                    self.assertEqual(report["max_policy_share"], float(threshold))
                    self.assertFalse(report["tripped"])
                    self.assertEqual(report["repositories"][0]["policy_share_exceeded"], exceeded)
                    self.assertEqual("**(exceeded)**" in result.stderr, exceeded)
        self.commit({"policy/b": "b"})
        self.assertEqual(self.audit("--max-policy-share", "50", "--fail-on-trip").returncode, 0)

    def test_old_committer_date_does_not_hide_a_newer_dated_ancestor(self):
        self.commit({"policy/rule.yml": "a"})
        self.commit({"policy/rule.yml": "b"}, "2026-01-01T00:00:00Z")
        self.commit({"notes": "c"})
        clean = self.audit("--max-touches", "0")
        self.assertEqual(json.loads(clean.stdout)["repositories"][0]["trips"],
                         [{"path": "policy/rule.yml", "touches": 1}])

    def test_custom_filters_multiple_repos_and_escaped_markdown(self):
        other = self.root / "another repo"
        self.init(other)
        tricky = "\nops/<details>|\trule.YAML"
        self.commit({tricky: "a", "config/limit.txt": "b", "policy/not-selected": "c"})
        self.commit({"z-policy": "ignored", "config/limit.txt": "different repo"}, repo=other)
        summary = self.root / "summary.md"
        summary.write_text("Existing summary\n")
        result = self.audit("--glob", "*/*.yaml", "--regex", "^config/.*[.]txt$", "--max-touches", "0",
                            "--markdown", str(summary), repos=[self.repo, other, self.repo])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        left, right = json.loads(result.stdout)["repositories"]
        self.assertEqual((left["repo"], right["repo"]), (str(other), str(self.repo)))
        self.assertEqual(left["matched_paths"], 1)
        self.assertEqual([self.metrics(repo) for repo in (left, right)], [(1, 1, 100.0)] * 2)
        self.assertEqual([trip["path"] for trip in right["trips"]], [tricky, "config/limit.txt"])
        self.assertTrue(summary.read_text().startswith("Existing summary\n##"))
        self.assertIn(r"\nops/&lt;details&gt;&#124;\trule.YAML", summary.read_text())

    def test_merge_resolution_counts_once_but_inherited_paths_do_not(self):
        rule, other = "policy/rule.yml", "policy/inherited.yml"
        self.commit({rule: "root"})
        self.git(self.repo, "checkout", "-qb", "feature")
        self.commit({rule: "feature", other: "new"})
        self.git(self.repo, "checkout", "-q", "main")
        self.commit({rule: "main"})
        with self.assertRaises(subprocess.CalledProcessError):
            self.git(self.repo, "merge", "--no-edit", "feature")
        self.commit({rule: "resolve"})
        result = self.audit("--max-touches", "0")
        repo, = json.loads(result.stdout)["repositories"]
        self.assertEqual(repo["trips"], [{"path": other, "touches": 1}, {"path": rule, "touches": 4}])
        self.assertEqual(self.metrics(repo), (4, 4, 100.0))

    def test_rename_and_delete_count_on_each_path(self):
        old, new = "policy/old", "policy/new"
        self.commit({old: "a"})
        self.git(self.repo, "mv", old, new)
        self.git(self.repo, "commit", "-qm", "rename")
        self.commit({new: None})
        result = self.audit("--max-touches", "1")
        self.assertEqual(json.loads(result.stdout)["repositories"][0]["trips"],
                         [{"path": new, "touches": 2}, {"path": old, "touches": 2}])

    def test_invalid_input_and_shallow_clone_are_not_clean_audits(self):
        self.commit({"policy/rule.yml": "a"})
        shallow = self.root / "shallow"
        self.git(self.root, "clone", "-q", "--depth=1", self.repo.as_uri(), str(shallow))
        cases = [(("--regex", "["), [self.repo], "regex"),
                 (("--days", "0"), [self.repo], "positive"),
                 (("--max-touches", "-1"), [self.repo], "nonnegative"),
                 *[(("--max-policy-share", value), [self.repo], "between 0 and 100")
                   for value in ("nan", "inf", "-0.1", "101")],
                 ((), [self.repo, shallow], "shallow history"),
                 ((), [self.root], "Git audit failed")]
        for flags, repos, reason in cases:
            with self.subTest(flags=flags, repos=repos):
                result = self.audit(*flags, repos=repos)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn(reason, result.stderr)

    def test_target_push_posts_exact_target_with_github_run_provenance(self):
        self.commit({"policy/rule.yml": "a"})
        self.commit({"README.md": "notes"})
        before = time.time_ns() // 1_000_000
        with receiver(200) as (url, calls):
            result = self.audit("--target-api-url", url, "--target-project", "infra-cells",
                                "--max-policy-share", "35", env={**RUN_ENV, "PROJECT_TARGETS_TOKEN": TEST_BEARER})
            self.assertEqual(len(calls), 1)
            path, headers, body = calls[0]
        self.assertEqual(path, "/v1/projects/infra-cells/targets/policy_commit_share_pct")
        self.assertEqual(headers["Authorization"], "Bearer " + TEST_BEARER)
        self.assertEqual(headers["Content-Type"], "application/json")
        observed = body["observed_at_ms"]
        self.assertIs(type(observed), int)
        self.assertLessEqual(before, observed)
        self.assertLessEqual(observed, time.time_ns() // 1_000_000)
        self.assertEqual(body, {
            "name": "14d Policy Commit Share (SylphxAI/example)", "phase_id": None,
            "current_value": 50.0, "target_value": 35.0, "comparator": "<=", "unit": "%",
            "source_kind": "webhook", "source_url": "https://github.com/SylphxAI/example/actions/runs/123456",
            "observed_at_ms": observed,
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["target_push"], {"status": "sent", "http_status": 200})
        self.assertIn("Project target push: **sent** (HTTP 200)", result.stderr)

    def test_target_push_retries_transient_statuses_with_same_observation(self):
        self.commit({"policy/rule.yml": "a"})
        with receiver(503, 429, 201) as (url, calls):
            result = self.audit("--target-api-url", url.replace("127.0.0.1", "localhost"),
                                "--target-project", "infra-cells", "--target-key", "policy.weekly",
                                "--target-name", "Weekly policy share", "--max-policy-share", "100",
                                "--fail-on-trip", env={"PROJECT_TARGETS_TOKEN": TEST_BEARER})
            self.assertEqual(len(calls), 3)
            self.assertEqual([path for path, _, _ in calls], ["/v1/projects/infra-cells/targets/policy.weekly"] * 3)
            first = calls[0][2]
            self.assertEqual([body for _, _, body in calls], [first] * 3)
        self.assertEqual(first["name"], "Weekly policy share")
        self.assertIsNone(first["source_url"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["target_push"], {"status": "sent", "http_status": 201})

    def test_target_push_failures_redact_echoes_and_preserve_verdict(self):
        self.commit({"policy/rule.yml": "a"})
        summary = self.root / "summary.md"
        for status, expected_calls, enforcement in [(401, 1, False), (503, 3, True)]:
            with self.subTest(status=status), receiver(status) as (url, calls):
                summary.write_text("")
                result = self.audit("--target-api-url", url, "--target-project", "infra-cells",
                                    "--max-policy-share", "0", "--markdown", str(summary),
                                    *(["--fail-on-trip"] if enforcement else []),
                                    env={"PROJECT_TARGETS_TOKEN": TEST_BEARER})
                self.assertEqual(result.returncode, int(enforcement), result.stderr)
                self.assertEqual(len(calls), expected_calls)
                self.assertNotIn(TEST_BEARER, result.stdout + result.stderr + summary.read_text())
                self.assertEqual(json.loads(result.stdout)["target_push"],
                                 {"status": "failed", "http_status": status})
                self.assertIn(f"Project target push: **failed** (HTTP {status})", summary.read_text())

    def test_target_push_never_forwards_bearer_on_redirect(self):
        self.commit({"README.md": "notes"})
        with receiver(200) as (destination, forwarded), receiver(307, location=destination) as (url, incoming):
            result = self.audit("--target-api-url", url, "--target-project", "infra-cells",
                                "--max-policy-share", "35", env={"PROJECT_TARGETS_TOKEN": TEST_BEARER})
            self.assertEqual(len(incoming), 1)
            self.assertEqual(forwarded, [])
        self.assertEqual(json.loads(result.stdout)["target_push"], {"status": "failed", "http_status": 307})

    def test_target_push_rejects_non_tls_and_malformed_origins(self):
        self.commit({"README.md": "notes"})
        urls = ("ftp://127.0.0.1", "http://spiron.ai", "http://127.0.0.2", "https:///missing-host",
                f"https://{TEST_BEARER}@spiron.ai", "https://spiron.ai/prefix", "https://spiron.ai:wrong")
        for url in urls:
            with self.subTest(url=url):
                result = self.audit("--target-api-url", url, "--target-project", "infra-cells",
                                    "--max-policy-share", "35", env={"PROJECT_TARGETS_TOKEN": TEST_BEARER})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(TEST_BEARER, result.stdout + result.stderr)
                self.assertIn("expected an HTTPS origin", json.loads(result.stdout)["target_push"]["reason"])

    def test_target_push_noop_without_project_or_token(self):
        self.commit({"README.md": "notes"})
        baseline = self.audit("--max-policy-share", "0", "--fail-on-trip")
        project = ("--target-project", "infra-cells")
        with receiver(200) as (url, calls):
            for args, env in [((), {"PROJECT_TARGETS_TOKEN": TEST_BEARER}), (project, {}),
                              (project, {"PROJECT_TARGETS_TOKEN": ""})]:
                with self.subTest(args=args, token_is_set="PROJECT_TARGETS_TOKEN" in env):
                    result = self.audit("--target-api-url", url, "--max-policy-share", "0", "--fail-on-trip",
                                        *args, env=env)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (baseline.returncode, baseline.stdout, baseline.stderr))
            self.assertEqual(calls, [])

    def test_target_push_skips_without_numeric_goal_or_for_multiple_repositories(self):
        self.commit({"README.md": "notes"})
        other = self.root / "other"
        self.init(other)
        self.commit({"README.md": "other"}, repo=other)
        with receiver(200) as (url, calls):
            for flags, repos in [((), [self.repo]), (("--max-policy-share", "5"), [self.repo, other])]:
                result = self.audit("--target-api-url", url, "--target-project", "infra-cells", *flags,
                                    repos=repos, env={"PROJECT_TARGETS_TOKEN": TEST_BEARER})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["target_push"]["status"], "skipped")
            self.assertEqual(calls, [])

    def test_reusable_workflow_passes_secret_in_step_environment_only(self):
        workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
        contract = workflow["on"]["workflow_call"]
        self.assertEqual(contract["secrets"]["target-token"]["required"], "false")
        step = workflow["jobs"]["audit"]["steps"][-1]
        self.assertEqual(step["env"]["PROJECT_TARGETS_TOKEN"], "${{ secrets.target-token }}")
        for name in ("target-api-url", "target-project", "target-key", "target-name"):
            self.assertIn(name, contract["inputs"])
            self.assertEqual(step["with"][name], "${{ inputs." + name + " }}")
        self.assertNotIn("target-token", step["with"])
        action = yaml.load(ACTION.read_text(), Loader=yaml.BaseLoader)
        for source in (contract, action):
            self.assertEqual(source["inputs"]["target-api-url"]["default"], "https://spiron.ai")
            self.assertEqual(source["inputs"]["target-key"]["default"], "policy_commit_share_pct")

    def composite(self, inputs, summary, env=None):
        action = yaml.load(ACTION.read_text(), Loader=yaml.BaseLoader)
        step, = action["runs"]["steps"]
        defaults = {key: value["default"] for key, value in action["inputs"].items()}
        effective = {**defaults, "repository-path": "repo", **inputs}
        expanded = {key: effective[expression.removeprefix("${{ inputs.").removesuffix(" }}")]
                    for key, expression in step["env"].items()}
        return subprocess.run(
            [step["shell"], "-euo", "pipefail", "-c", step["run"]], cwd=self.root,
            env={**os.environ, "PROJECT_TARGETS_TOKEN": "", **(env or {}), **expanded,
                 "GITHUB_ACTION_PATH": str(ACTION.parent), "GITHUB_STEP_SUMMARY": str(summary)},
            capture_output=True, text=True, timeout=20,
        )

    def test_composite_publishes_target_using_step_environment(self):
        self.commit({"policy/rule.yml": "a"}, date=datetime.now(timezone.utc).isoformat())
        summary = self.root / "summary.md"
        with receiver(200) as (url, calls):
            result = self.composite({"max-policy-share": "5", "target-api-url": url, "target-project": "infra-cells",
                                     "target-key": "policy.ci", "target-name": "Policy share from CI"},
                                    summary, env={**RUN_ENV, "PROJECT_TARGETS_TOKEN": TEST_BEARER})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(calls), 1)
            path, headers, body = calls[0]
            self.assertEqual(path, "/v1/projects/infra-cells/targets/policy.ci")
            self.assertEqual(headers["Authorization"], "Bearer " + TEST_BEARER)
            self.assertEqual(body["name"], "Policy share from CI")
            self.assertEqual((body["current_value"], body["target_value"]), (100.0, 5.0))
        self.assertIn("Project target push: **sent** (HTTP 200)", summary.read_text())
        self.assertNotIn(TEST_BEARER, result.stdout + result.stderr + summary.read_text())

    def test_composite_audits_caller_checkout_with_default_and_extra_globs(self):
        # Execute the real action run step from a caller workspace, not the action checkout.
        now = datetime.now(timezone.utc).isoformat()
        extra = "config/a rule.txt"
        self.commit({"policy/a": "a"}, date=now)
        self.commit({extra: "a"}, date=now)
        self.commit({extra: "b"}, date=now)
        summary = self.root / "summary.md"
        share_limit = {"max-policy-share": "99"}
        for overrides, expected in [({}, 0), ({"fail-on-trip": "true"}, 1), (share_limit, 0),
                                    ({**share_limit, "fail-on-trip": "true"}, 1)]:
            summary.write_text("")
            with self.subTest(overrides=overrides):
                result = self.composite({"extra-globs": f"{extra}\r\n\nnever-match*", "max-touches": "1", **overrides},
                                        summary)
                self.assertEqual(result.returncode, expected, result.stderr)
                repo, = json.loads(result.stdout)["repositories"]
                self.assertEqual(self.metrics(repo), (3, 3, 100.0))
                self.assertEqual(repo["trips"], [{"path": extra, "touches": 2}])
                if "max-policy-share" in overrides:
                    self.assertTrue(repo["policy_share_exceeded"])
                    self.assertIn(" | 3 | 3 | 100.0% **(exceeded)** |", summary.read_text())
                else:
                    self.assertNotIn("policy_share_exceeded", repo)
                    self.assertIn(" | 3 | 3 | 100.0% |", summary.read_text())
