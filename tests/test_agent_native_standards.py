"""Contract and live workflow-hygiene checks for agent-native standards."""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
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

    def test_policy_covers_all_nine_skills_and_core_registries(self):
        self.assertEqual(self.policy["status"], "active")
        self.assertCountEqual(self.policy["organizations"], ["SylphxAI", "Cubeage", "EpiowAI", "OzyrixLtd"])
        skill_ids = [s["id"] for s in self.policy["skills"]]
        for skill in self.policy["skills"]:
            self.assertTrue(skill["trigger"].strip())
            self.assertLessEqual(set(skill.get("companion_skills", [])), set(skill_ids))
        self.assertCountEqual(
            skill_ids,
            {
                "agent-native-workflow",
                "first-principles-architecture",
                "day-1-concept",
                "blind-review",
                "mental-models",
                "agent-native-velocity",
                "agent-native-verification",
                "agent-native-immune-system",
                "frontier-transcendence",
            },
        )
        self.assertCountEqual(self.policy["velocity_laws"], [
            "ban_artificial_serialization_and_retreat_language", "sole_red_line_zero_data_loss_and_real_security",
            "speculative_n_way_tournament_selection", "never_wait_passively_on_broken_loops_or_queues",
            "same_commit_removal_and_continuous_subtraction", "live_physical_deltas_only",
        ])
        self.assertEqual(len(self.policy["sacred_public_surfaces"]), 5)
        self.assertEqual(len(self.policy["red_team_lenses"]), 10)

        ver = self.policy["verification"]
        self.assertEqual(ver["anti_bloat_ratio"], "90/10")
        self.assertCountEqual(ver["permanent_test_buckets"], [
            "external_conformance_and_rfc_golden_vectors", "fail_closed_security_custody_and_incident_locks",
            "core_end_to_end_business_journeys",
        ])
        self.assertEqual(ver["ephemeral_catching_tests"], "JiTTests")
        self.assertEqual([l["id"] for l in ver["layers"]], ["L1", "L2", "L3", "L4", "L5"])
        for layer in ver["layers"]:
            for domain in ("systems", "web_api_mobile", "ai_workflows"):
                self.assertTrue(layer[domain].strip(), f"{layer['id']} missing {domain}")
        speed = ver["two_speed_ci"]
        self.assertEqual((speed["fast_merge_path_operator"], speed["fast_merge_path_budget_minutes"]), ("<", 3))
        self.assertCountEqual(speed["fast_merge_path_properties"], [
            "deterministic_mechanical_gates", "build_once_cas_caching", "cancel_in_progress_on_pr",
            "fail_closed_no_silent_skips", "zero_blocking_llm_reviewers",
        ])
        self.assertCountEqual(speed["async_deep_fleet_properties"], [
            "non_blocking_beside_main", "multi_seed_dst_chaos", "differential_and_metamorphic_fuzzing",
            "ephemeral_jittests_and_mutation_sweeps", "shadow_traffic_and_cold_browser_probes",
        ])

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
        ):
            self.assertIn(token, agents_text)

        doc_text = DOC_PATH.read_text(encoding="utf-8")
        for skill in self.policy["skills"]:
            for text in (agents_text, doc_text):
                self.assertIn(f"`{skill['id']}`", text)
        for match in re.finditer(r"\]\(([^)#]+)", doc_text):
            target = match.group(1)
            if target.startswith(("http://", "https://")):
                continue
            resolved = (DOC_PATH.parent / target).resolve()
            self.assertTrue(resolved.exists(), f"broken link {target} in {DOC_PATH}")

    def test_full_lint_binds_callers_to_action_policy_and_rejects_tracked_scratch(self):
        lint = REPO_ROOT / ".github/actions/workflow-lint/contract.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "GIT_"))}
            subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
            scratch = root / "tests/jittests/catching.py"
            scratch.parent.mkdir(parents=True)
            scratch.touch()
            summary = root / "summary"
            env.update(GITHUB_STEP_SUMMARY=str(summary), CONTRACT_MODE="report-only", WORKFLOW_LINT_RULES="all")

            def run(owner):
                return subprocess.run([sys.executable, str(lint)], cwd=root, capture_output=True, text=True,
                                      env=dict(env, GITHUB_REPOSITORY=f"{owner}/consumer"))

            for owner in self.policy["organizations"]:
                result = run(owner)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                text = summary.read_text()
                for skill in self.policy["skills"]:
                    self.assertIn(skill["id"], text)
                summary.unlink()
            subprocess.run(["git", "add", "-f", str(scratch)], cwd=root, env=env, check=True)
            result = run("sylphxai")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("JiTTests/ is ephemeral", result.stderr)
            self.assertEqual(run("external").returncode, 0)
            env["WORKFLOW_LINT_RULES"] = "artifact-retention"
            self.assertEqual(run("SylphxAI").returncode, 0)

    def test_build_once_parallel_fan_out_and_zero_skip_verdicts(self):
        jobs = yaml.safe_load((REPO_ROOT / ".github/workflows/standard-ci.yml").read_text())["jobs"]
        caller = yaml.safe_load((REPO_ROOT / "workflow-templates/standard-ci.yml").read_text())["jobs"]
        gates = json.loads((REPO_ROOT / "policy/ci-5-gate-standard.json").read_text())["required_gate_jobs"]
        actions = "SylphxAI/.github/.github/actions/"
        static = {s.get("uses"): s for s in jobs["static-and-policy"]["steps"]}
        self.assertEqual(static[actions + "tree-verified-check@main"]["with"]["check-name"], "ci-ok")
        lint = static[actions + "workflow-lint@main"]
        self.assertEqual(lint["with"]["contract-mode"], "enforce")
        self.assertEqual(lint["with"].get("rules", "all"), "all")
        self.assertEqual(lint["if"], "steps.tree.outputs.short-circuit != 'true'")
        for job in ("formal-proofs", "real-contracts", "scale-and-chaos"):
            self.assertEqual(jobs[job]["needs"], ["static-and-policy"])
        self.assertCountEqual(jobs["e2e-and-live-truth"]["needs"], ["static-and-policy", "real-contracts"])
        for verdict, required in ((jobs["gates-ok"], gates), (caller["ci-ok"], ["gates"])):
            self.assertEqual(verdict["if"], "always()")
            self.assertCountEqual(verdict["needs"], required)
            step, = [s for s in verdict["steps"] if s.get("uses") == actions + "ci-ok@main"]
            self.assertNotIn("if", step)
            self.assertEqual(step["with"]["needs"], "${{ toJSON(needs) }}")
            self.assertCountEqual(step["with"]["required"].split(","), required)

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
