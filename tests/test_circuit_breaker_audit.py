"""Run the audit against real Git histories and exercise the workflow output contract."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/circuit_breaker_audit.py"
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
        self.assertIn("3-Patch Circuit Breaker tripped — STOP patching, refactor root boundary!", result.stderr)
        self.assertEqual(self.audit().returncode, 0)
        for flags in [("--max-touches", "3"), ("--days", "1")]:
            clean = self.audit("--fail-on-trip", *flags)
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertFalse(json.loads(clean.stdout)["tripped"])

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
        self.assertEqual(json.loads(result.stdout)["repositories"][0]["trips"],
                         [{"path": other, "touches": 1}, {"path": rule, "touches": 4}])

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
                 ((), [self.repo, shallow], "shallow history"),
                 ((), [self.root], "Git audit failed")]
        for flags, repos, reason in cases:
            with self.subTest(flags=flags, repos=repos):
                result = self.audit(*flags, repos=repos)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn(reason, result.stderr)
