"""Contract and live workflow-hygiene checks for agent-native standards."""

import json
import pathlib
import re
import unittest

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "policy" / "agent-native-standards.json"
DOC_PATH = REPO_ROOT / "docs" / "standards" / "agent-native-standards.md"
AGENTS_PATH = REPO_ROOT / "AGENTS.md"


class AgentNativeStandardsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))

    def test_policy_covers_all_four_skills_and_core_registries(self):
        skill_ids = {s["id"] for s in self.policy["skills"]}
        self.assertEqual(
            skill_ids,
            {
                "agent-native-velocity",
                "agent-native-verification",
                "agent-native-immune-system",
                "frontier-transcendence",
            },
        )
        self.assertEqual(len(self.policy["velocity_laws"]), 6)
        self.assertEqual(len(self.policy["sacred_public_surfaces"]), 5)
        self.assertEqual(len(self.policy["red_team_lenses"]), 10)

        ver = self.policy["verification"]
        self.assertEqual(ver["anti_bloat_ratio"], "90/10")
        self.assertEqual(len(ver["permanent_test_buckets"]), 3)
        self.assertEqual([l["id"] for l in ver["layers"]], ["L1", "L2", "L3", "L4", "L5"])
        for layer in ver["layers"]:
            for domain in ("systems", "web_api_mobile", "ai_workflows"):
                self.assertTrue(layer[domain].strip(), f"{layer['id']} missing {domain}")
        self.assertEqual(ver["two_speed_ci"]["fast_merge_path_budget_minutes"], 3)

        expected_fm = {f"F{i}" for i in range(1, 13)} | {f"P{i}" for i in range(1, 6)}
        self.assertEqual(set(self.policy["failure_modes"]), expected_fm)
        self.assertEqual(len(self.policy["immune_governance"]["anti_overcorrection_damper"]), 4)
        self.assertEqual(len(self.policy["frontier_transcendence"]["scan_channels"]), 6)
        self.assertEqual(len(self.policy["frontier_transcendence"]["synthesis_parts"]), 3)

    def test_agents_and_docs_cross_links_resolve(self):
        owner_doc = REPO_ROOT / self.policy["owner_doc"]
        self.assertTrue(owner_doc.is_file(), f"missing {owner_doc}")
        for rel in self.policy["companion_standards"]:
            self.assertTrue((REPO_ROOT / rel).is_file(), f"missing companion {rel}")

        agents_text = AGENTS_PATH.read_text(encoding="utf-8")
        self.assertLessEqual(len(agents_text.splitlines()), 120)
        for token in (
            "docs/standards/agent-native-standards.md",
            "policy/agent-native-standards.json",
            "docs/standards/ci-5-gate-standard.md",
            "agent-native-velocity",
            "agent-native-verification",
            "agent-native-immune-system",
            "frontier-transcendence",
        ):
            self.assertIn(token, agents_text)

        doc_text = DOC_PATH.read_text(encoding="utf-8")
        for match in re.finditer(r"\]\(([^)#]+)", doc_text):
            target = match.group(1)
            if target.startswith(("http://", "https://")):
                continue
            resolved = (DOC_PATH.parent / target).resolve()
            self.assertTrue(resolved.exists(), f"broken link {target} in {DOC_PATH}")

    def test_pull_request_workflows_cancel_superseded_runs(self):
        checked = 0
        for folder in (".github/workflows", "workflow-templates"):
            for path in sorted((REPO_ROOT / folder).glob("*.yml")):
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                on = data.get("on", data.get(True, {}))
                has_pr = "pull_request" in (on or {}) if isinstance(on, dict) else on == "pull_request"
                if not has_pr:
                    continue
                checked += 1
                conc = data.get("concurrency")
                self.assertIsInstance(conc, dict, f"{path} missing concurrency")
                cancel = conc.get("cancel-in-progress")
                self.assertTrue(
                    cancel is True or (isinstance(cancel, str) and "pull_request" in cancel),
                    f"{path} lacks PR cancellation: {cancel!r}",
                )
        self.assertGreater(checked, 0)

    def test_no_unsanctioned_continue_on_error_steps(self):
        allowed = {
            (row["workflow"], row["job"], row["id"], row["uses"])
            for row in self.policy["workflow_hygiene"]["sanctioned_fail_safe_steps"]
        }
        seen = set()
        for path in sorted((REPO_ROOT / ".github/workflows").glob("*.yml")):
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            for jid, job in (data.get("jobs") or {}).items():
                if not isinstance(job, dict):
                    continue
                self.assertNotEqual(
                    job.get("continue-on-error"),
                    True,
                    f"job-level continue-on-error: true forbidden in {path.name}::{jid}",
                )
                for step in job.get("steps") or []:
                    if isinstance(step, dict) and step.get("continue-on-error") is True:
                        key = (path.name, jid, step.get("id"), step.get("uses"))
                        self.assertIn(key, allowed, f"unsanctioned continue-on-error step: {key}")
                        seen.add(key)
        stale = allowed - seen
        self.assertEqual(stale, set(), f"remove stale allowlist entries: {stale}")


if __name__ == "__main__":
    unittest.main()
