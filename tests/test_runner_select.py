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
            event_name="pull_request"
        )
        self.assertFalse(priority)
        self.assertEqual(runners["control"], "sylphx-linux-control")
        self.assertEqual(runners["standard"], "sylphx-linux-standard")
        self.assertEqual(runners["large"], "sylphx-linux-large")

    def test_unknown_owner_keeps_canonical_labels_and_event_priority(self):
        events = {"merge_group": True, "push": True, "release": True, "workflow_dispatch": True,
                  "pull_request": False, "pull_request_target": False, "schedule": False}
        tiers = ("small", "standard", "large", "xlarge", "2xlarge")
        for event, expected in events.items():
            for visibility in ("private", "public", "internal"):
                with self.subTest(event=event, visibility=visibility):
                    priority, runners = RS.select_runners(event_name=event, visibility=visibility)
                    self.assertIs(priority, expected)
                    self.assertEqual(runners, {tier: "ubuntu-latest" if visibility == "public"
                                              else f"sylphx-linux-{tier}" for tier in ("control", *tiers)})

    def test_control_merge_capacity_is_limited_to_served_owners(self):
        orgs = RS.load_contract()["orgs"]
        self.assertEqual(
            {owner for owner, labels in orgs.items() if "sylphx-linux-control-merge" in labels},
            {"SylphxAI", "Cubeage", "EpiowAI", "OzyrixLtd"},
        )

    def test_only_merge_groups_use_served_same_size_labels(self):
        orgs = json.loads((ROOT / "policy/merge-runner-labels.json").read_text())["orgs"]
        for owner, labels in orgs.items():
            for event in ("merge_group", "pull_request", "pull_request_target", "schedule",
                          "push", "release", "workflow_dispatch"):
                for visibility in ("private", "internal", "public"):
                    with self.subTest(owner=owner, event=event, visibility=visibility):
                        priority, runners = RS.select_runners(
                            owner=owner.lower(), event_name=event, visibility=visibility)
                        self.assertEqual(priority, event in ("merge_group", "push", "release", "workflow_dispatch"))
                        for size in ("control", *RS.SIZES):
                            label = f"sylphx-linux-{size}"
                            if visibility == "public":
                                label = "ubuntu-latest"
                            elif event == "merge_group" and label + "-merge" in labels:
                                label += "-merge"
                            self.assertEqual(runners[size], label)

    def test_schedule_stays_non_priority(self):
        priority, runners = RS.select_runners(event_name="schedule")
        self.assertFalse(priority)
        self.assertEqual(runners["standard"], "sylphx-linux-standard")

    def test_public_repositories_always_resolve_ubuntu_latest(self):
        priority, runners = RS.select_runners(
            event_name="merge_group", visibility="public"
        )
        self.assertTrue(priority)
        self.assertEqual(set(runners.values()), {"ubuntu-latest"})

    def test_main_writes_github_output_contract_strictly_from_event_truth(self):
        cases = [
            ("push", "private", "true", "sylphx-linux"),
            ("release", "private", "true", "sylphx-linux"),
            ("workflow_dispatch", "private", "true", "sylphx-linux"),
            ("merge_group", "private", "true", "sylphx-linux"),
            ("pull_request", "private", "false", "sylphx-linux"),
            ("push", "public", "true", "ubuntu-latest"),
            ("merge_group", "public", "true", "ubuntu-latest"),
        ]
        for event_name, visibility, expected_priority, expected_prefix in cases:
            with self.subTest(event=event_name, visibility=visibility):
                with tempfile.TemporaryDirectory() as tmp:
                    out_file = Path(tmp) / "github_output"
                    env = {
                        "RUNNER_SELECT_OWNER": "SylphxAI",
                        "RUNNER_SELECT_EVENT": event_name,
                        "RUNNER_SELECT_VISIBILITY": visibility,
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
                    self.assertEqual(lines["priority"], expected_priority)
                    runners = json.loads(lines["runners"])
                    self.assertEqual(set(lines), {"priority", "control", "small", "standard", "large",
                                                  "xlarge", "runner-2xlarge", "runners"})
                    self.assertEqual(set(runners), {"control", *RS.SIZES})
                    for size, label in runners.items():
                        key = "runner-2xlarge" if size == "2xlarge" else size
                        suffix = "-merge" if event_name == "merge_group" else ""
                        expected = "ubuntu-latest" if visibility == "public" else f"{expected_prefix}-{size}{suffix}"
                        self.assertEqual(label, expected)
                        self.assertEqual(lines[key], label)



    def test_protected_main_routes_large_to_served_large_main_only(self):
        served_main = {"SylphxAI", "EpiowAI", "OzyrixLtd", "Cubeage"}
        orgs = (*json.loads((ROOT / "policy/merge-runner-labels.json").read_text())["orgs"], "unknown")
        for owner in orgs:
            for event in ("push", "workflow_dispatch", "pull_request", "pull_request_target", "schedule", "release", "merge_group"):
                for ref in ("refs/heads/main", "refs/heads/topic", "refs/tags/v1", ""):
                    for protected in (True, False):
                        for visibility in ("private", "internal", "public"):
                            with self.subTest(owner=owner, event=event, ref=ref, protected=protected, visibility=visibility):
                                _, runners = RS.select_runners(
                                    owner=owner.lower(),
                                    event_name=event,
                                    visibility=visibility,
                                    ref=ref,
                                    ref_protected=protected,
                                )
                                fast = event == "merge_group" or (event in ("push", "workflow_dispatch")
                                        and ref == "refs/heads/main" and protected)
                                self.assertEqual(runners["control"], "ubuntu-latest" if visibility == "public" else
                                                 "sylphx-linux-control-merge" if fast and owner in served_main else
                                                 "sylphx-linux-control")
                                if visibility == "public":
                                    self.assertEqual(runners["large"], "ubuntu-latest")
                                elif event == "merge_group" and "sylphx-linux-large-merge" in RS.served_merge_labels(owner):
                                    self.assertEqual(runners["large"], "sylphx-linux-large-merge")
                                elif (event in ("push", "workflow_dispatch")
                                      and ref == "refs/heads/main" and protected
                                      and owner in served_main):
                                    self.assertEqual(runners["large"], "sylphx-linux-large-main")
                                else:
                                    self.assertEqual(runners["large"], "sylphx-linux-large")
                                for other in ("control", "small", "standard", "xlarge", "2xlarge"):
                                    self.assertFalse(runners[other].endswith("-main"))

    def test_main_reads_ref_and_ref_protected_env_for_large_main(self):
        cases = [
            ("push", "refs/heads/main", "true", "SylphxAI", "private", "sylphx-linux-large-main"),
            ("workflow_dispatch", "refs/heads/main", "true", "Cubeage", "private", "sylphx-linux-large-main"),
            ("push", "refs/heads/main", "false", "SylphxAI", "private", "sylphx-linux-large"),
            ("push", "refs/heads/topic", "true", "SylphxAI", "private", "sylphx-linux-large"),
            ("push", "refs/heads/main", "true", "TseFamily", "private", "sylphx-linux-large"),
            ("push", "refs/heads/main", "true", "SylphxAI", "public", "ubuntu-latest"),
        ]
        for event_name, ref, ref_protected, owner, visibility, expected_large in cases:
            with self.subTest(event=event_name, ref=ref, protected=ref_protected, owner=owner, visibility=visibility):
                with tempfile.TemporaryDirectory() as tmp:
                    out_file = Path(tmp) / "github_output"
                    env = {
                        "RUNNER_SELECT_OWNER": owner,
                        "RUNNER_SELECT_EVENT": event_name,
                        "RUNNER_SELECT_VISIBILITY": visibility,
                        "RUNNER_SELECT_REF": ref,
                        "RUNNER_SELECT_REF_PROTECTED": ref_protected,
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
                    self.assertEqual(lines["large"], expected_large)
                    self.assertEqual(json.loads(lines["runners"])["large"], expected_large)


if __name__ == "__main__":
    unittest.main()
