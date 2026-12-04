"""Contract tests for reusable .github/workflows/app-fast-ci.yml."""

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github/workflows/app-fast-ci.yml"


class AppFastCiWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.raw = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.doc = yaml.load(self.raw, Loader=yaml.BaseLoader)

    def test_reusable_control_plane_contract(self):
        call = self.doc["on"]["workflow_call"]
        inputs = call["inputs"]
        outputs = call["outputs"]
        self.assertEqual(inputs["global-patterns"]["default"], "")
        self.assertEqual(inputs["runner"]["default"], "sylphx-linux-control")
        self.assertEqual(inputs["workflow-lint-mode"]["default"], "enforce")
        for out_key in ("short-circuit", "matched-commit", "tree-sha", "base", "run", "changed"):
            self.assertIn(out_key, outputs)

        plan = self.doc["jobs"]["plan"]
        self.assertIn("sylphx-linux-control", plan["runs-on"])
        self.assertNotIn("sylphx-linux-standard", plan["runs-on"])
        self.assertNotIn("sylphx-linux-large", plan["runs-on"])
        self.assertNotIn("sylphx-linux-xlarge", plan["runs-on"])
        self.assertIn("timeout-minutes", plan)

        uses_refs = [step["uses"] for step in plan["steps"] if "uses" in step]
        for expected in (
            "SylphxAI/.github/.github/actions/tree-verified-check@main",
            "SylphxAI/.github/.github/actions/ci-range@main",
            "SylphxAI/.github/.github/actions/stack-conformance@main",
            "SylphxAI/.github/.github/actions/workflow-lint@main",
            "SylphxAI/.github/.github/actions/identifiers@main",
            "SylphxAI/.github/.github/actions/chat-senders@main",
        ):
            self.assertIn(expected, uses_refs)

    def test_passes_own_workflow_lint_contract(self):
        import importlib.util
        import sys

        spec = importlib.util.spec_from_file_location(
            "workflow_contract_app_fast", ROOT / ".github/actions/workflow-lint/contract.py"
        )
        contract = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(ROOT / ".github/actions/workflow-lint"))
        spec.loader.exec_module(contract)
        self.assertEqual(contract.scan_workflow(".github/workflows/app-fast-ci.yml", self.raw), [])


if __name__ == "__main__":
    unittest.main()
