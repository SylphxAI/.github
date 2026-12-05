import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "runner_select", ROOT / ".github/actions/runner-select/runner_select.py"
)
RS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RS)


class RunnerSelectTest(unittest.TestCase):
    def test_ordinary_pr_uses_plain_runners(self):
        priority, runners = RS.select_runners(
            event_name="pull_request", owner="SylphxAI"
        )
        self.assertFalse(priority)
        self.assertEqual(runners["control"], "sylphx-linux-control")
        self.assertEqual(runners["standard"], "sylphx-linux-standard")
        self.assertEqual(runners["large"], "sylphx-linux-large")

    def test_merge_group_and_trunk_events_select_served_merge_twins(self):
        for event in ("merge_group", "push", "release", "workflow_dispatch"):
            with self.subTest(event=event):
                priority, runners = RS.select_runners(event_name=event, owner="OzyrixLtd")
                self.assertTrue(priority)
                # OzyrixLtd provisions large-merge only
                self.assertEqual(runners["large"], "sylphx-linux-large-merge")
                self.assertEqual(runners["standard"], "sylphx-linux-standard")

    def test_schedule_stays_non_priority(self):
        priority, runners = RS.select_runners(event_name="schedule", owner="SylphxAI")
        self.assertFalse(priority)
        self.assertEqual(runners["standard"], "sylphx-linux-standard")

    def test_public_repositories_always_resolve_ubuntu_latest(self):
        priority, runners = RS.select_runners(
            event_name="merge_group", owner="SylphxAI", visibility="public"
        )
        self.assertTrue(priority)
        self.assertEqual(set(runners.values()), {"ubuntu-latest"})

    def test_main_writes_github_output_contract_strictly_from_event_truth(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "github_output"
            env = {
                "RUNNER_SELECT_EVENT": "merge_group",
                "RUNNER_SELECT_OWNER": "EpiowAI",
                "RUNNER_SELECT_VISIBILITY": "private",
                "GITHUB_OUTPUT": str(out_file),
            }
            old = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                self.assertEqual(RS.main(), 0)
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            lines = dict(line.split("=", 1) for line in out_file.read_text().splitlines())
            self.assertEqual(lines["priority"], "true")
            self.assertEqual(lines["control"], "sylphx-linux-control")
            self.assertEqual(lines["standard"], "sylphx-linux-standard-merge")
            self.assertEqual(lines["large"], "sylphx-linux-large-merge")
            self.assertEqual(json.loads(lines["runners"])["standard"], "sylphx-linux-standard-merge")
            self.assertEqual(lines["runner-2xlarge"], "sylphx-linux-2xlarge")
            self.assertNotIn("2xlarge", lines)
            self.assertEqual(json.loads(lines["runners"])["2xlarge"], lines["runner-2xlarge"])


if __name__ == "__main__":
    unittest.main()
