"""Run the audit against real Git histories and exercise the workflow output contract."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/circuit_breaker_audit.py"
ACTION = ROOT / ".github/actions/circuit-breaker-audit/action.yml"
AS_OF = "2026-02-15T12:00:00Z"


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

    def audit(self, *flags, repos=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--as-of", AS_OF, *flags, *(map(str, repos or [self.repo]))],
            capture_output=True, text=True,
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

    def test_composite_audits_caller_checkout_with_default_and_extra_globs(self):
        # Execute the real action run step from a caller workspace, not the action checkout.
        now = datetime.now(timezone.utc).isoformat()
        extra = "config/a rule.txt"
        self.commit({"policy/a": "a"}, date=now)
        self.commit({extra: "a"}, date=now)
        self.commit({extra: "b"}, date=now)
        action = yaml.load(ACTION.read_text(), Loader=yaml.BaseLoader)
        step, = action["runs"]["steps"]
        summary = self.root / "summary.md"
        share_limit = {"max-policy-share": "99"}
        for overrides, expected in [({}, 0), ({"fail-on-trip": "true"}, 1), (share_limit, 0),
                                    ({**share_limit, "fail-on-trip": "true"}, 1)]:
            summary.write_text("")
            with self.subTest(overrides=overrides):
                inputs = {key: value["default"] for key, value in action["inputs"].items()}
                inputs.update({"repository-path": "repo", "extra-globs": f"{extra}\r\n\nnever-match*", "max-touches": "1"})
                inputs.update(overrides)
                env = {key: inputs[expression.removeprefix("${{ inputs.").removesuffix(" }}")]
                       for key, expression in step["env"].items()}
                result = subprocess.run(
                    [step["shell"], "-euo", "pipefail", "-c", step["run"]], cwd=self.root,
                    env={**os.environ, **env, "GITHUB_ACTION_PATH": str(ACTION.parent),
                         "GITHUB_STEP_SUMMARY": str(summary)}, capture_output=True, text=True,
                )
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
