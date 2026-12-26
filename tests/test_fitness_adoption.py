import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

from scripts import check_fitness_adoption as cfa


class FakeFetcher:
    def __init__(self, tree: dict[str, dict[str, object]]) -> None:
        self._tree = tree

    def list_dir(self, org: str, repo: str, path: str) -> list[str]:
        repo_data = self._tree.get(repo, {})
        if path == ".github":
            return sorted(repo_data.get("dot_github", []))
        if path == ".github/workflows":
            return sorted(repo_data.get("workflows", {}).keys())
        return []

    def read_file(self, org: str, repo: str, path: str) -> str | None:
        if path.startswith(".github/workflows/"):
            return self._tree.get(repo, {}).get("workflows", {}).get(path.removeprefix(".github/workflows/"))
        return None


class FitnessAdoptionTests(unittest.TestCase):
    def test_target_repos_contains_exact_ten_org_repos(self) -> None:
        self.assertEqual(
            cfa.TARGET_REPOS,
            ("craton", "sylphx-data", "sylphx-fabric", "sylphx-vcs", "sylphx-cell",
             "sylphx-os", "sylphx", "anyagents", "growth", "ai-web"),
        )

    def test_detect_gates_ignores_comments_and_matches_both_shared_gates(self) -> None:
        wf = (
            "jobs:\n  check:\n    steps:\n"
            "      # - uses: SylphxAI/.github/.github/actions/policy-ratchet@main\n"
            "      - uses: SylphxAI/.github/.github/actions/policy-ratchet@deadbeef\n"
            "  baseline:\n"
            "    uses: SylphxAI/.github/.github/workflows/shared-baseline-check.yml@3bbd7afab21f454b3646cc7f1d8b8e637e146273\n"
        )
        self.assertEqual(cfa.detect_gates_in_workflow(wf), ["policy-ratchet", "shared-baseline-check"])
        self.assertEqual(
            cfa.detect_gates_in_workflow("# uses: SylphxAI/.github/.github/actions/policy-ratchet@main\n"), []
        )

    def test_inspect_org_and_format_report_deterministic_counts(self) -> None:
        fetcher = FakeFetcher({
            "sylphx-fabric": {
                "dot_github": ["file-size-ratchet.json", "workflows"],
                "workflows": {"ci.yml": "      - uses: SylphxAI/.github/.github/actions/policy-ratchet@main\n"},
            },
            "sylphx-os": {
                "dot_github": ["workflows"],
                "workflows": {"ci.yml": "      - uses: SylphxAI/.github/.github/actions/policy-ratchet@main\n"},
            },
            "anyagents": {
                "dot_github": ["workflows"],
                "workflows": {"ci.yml": "    uses: SylphxAI/.github/.github/workflows/shared-baseline-check.yml@3bbd7afab21f454b3646cc7f1d8b8e637e146273\n"},
            },
            "growth": {
                "dot_github": ["file-size-ratchet.json", "dual-path-banlist.json", "workflows"],
                "workflows": {"_checks.yml": "      - uses: SylphxAI/.github/.github/actions/policy-ratchet@main\n"},
            },
            "sylphx": {
                "dot_github": ["file-size-ratchet.json", "workflows"],
                "workflows": {"ci.yml": "      - uses: SylphxAI/.github/.github/actions/stack-conformance@main\n"},
            },
        })
        results = cfa.inspect_org(fetcher=fetcher)
        report = cfa.format_report(results)
        self.assertIn("Summary: 4/10 PASS (2/10 with workflow gate + .github/file-size-ratchet.json)", report)
        for name in ("sylphx-fabric", "sylphx-os", "anyagents", "growth"):
            self.assertIn(f"PASS  {name}", report)
        for name in ("sylphx", "craton"):
            self.assertIn(f"FAIL  {name}", report)
        self.assertEqual(sum(1 for r in cfa.inspect_org(fetcher=fetcher, require_ratchet_config=True) if r.passed), 2)

    def test_cli_json_and_strict_exit_code(self) -> None:
        fake = FakeFetcher({
            "craton": {
                "dot_github": ["file-size-ratchet.json", "workflows"],
                "workflows": {"verify.yml": "      - uses: SylphxAI/.github/.github/actions/policy-ratchet@main\n"},
            },
            "ai-web": {"dot_github": ["workflows"], "workflows": {"ci.yml": "name: CI\n"}},
        })
        with mock.patch.object(cfa, "GhApiFetcher", return_value=fake):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cfa.main(["--repos", "craton,ai-web", "--json", "--strict"])
            self.assertEqual(rc, 1)
            payload = json.loads(out.getvalue())
            self.assertEqual((payload["passed"], payload["total"]), (1, 2))

            out_ok = io.StringIO()
            with redirect_stdout(out_ok):
                rc_ok = cfa.main(["--repos", "craton", "--strict"])
            self.assertEqual(rc_ok, 0)
            self.assertIn("Summary: 1/1 PASS", out_ok.getvalue())


if __name__ == "__main__":
    unittest.main()
