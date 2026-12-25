"""Real Git-repo tests for exam-room-guard and schema/policy checks for async-deep-verify."""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXAM_ROOM_PATH = ROOT / ".github/actions/exam-room-guard/exam_room.py"
ACTION_PATH = ROOT / ".github/actions/exam-room-guard/action.yml"
PRIME_APP_ACTION_PATH = ROOT / ".github/actions/prime-private-cargo-app/action.yml"
WORKFLOW_PATH = ROOT / ".github/workflows/async-deep-verify.yml"
CONTRACT_PATH = ROOT / ".github/actions/workflow-lint/contract.py"


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


exam_room = _load_module("exam_room_guard", EXAM_ROOM_PATH)
sys.path.insert(0, str(CONTRACT_PATH.parent))
workflow_contract = _load_module("workflow_contract_track3", CONTRACT_PATH)


class ExamRoomGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.com")
        self.write("src/calc.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
        self.write(
            "tests/test_calc.py",
            "import sys\n"
            "sys.path.insert(0, 'src')\n"
            "from calc import add\n"
            "assert add(2, 3) == 5\n"
            "assert add(-1, 1) == 0\n",
        )
        self.write("formal/Spec.lean", "theorem add_comm (a b : Nat) : a + b = b + a := by omega\n")
        self.write(
            ".github/workflows/ci.yml",
            "jobs:\n  gate:\n    with:\n      contracts-cmd: python3 tests/test_calc.py\n",
        )
        self.write("sylphx.toml", '[ci]\nformal = "lean4"\n')
        self.base = self.commit("base")

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

    def write(self, rel: str, content: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def commit(self, msg: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-qm", msg)
        return self.git("rev-parse", "HEAD")

    def test_clean_prod_only_change_passes(self) -> None:
        self.write("src/calc.py", "def add(a: int, b: int) -> int:\n    return int(a) + int(b)\n")
        head = self.commit("refactor prod")
        report = exam_room.evaluate(self.root, self.base, head)
        self.assertFalse(report.co_edited)
        self.assertFalse(report.tampered)
        self.assertEqual(report.prod_files, ["src/calc.py"])
        self.assertEqual(report.oracle_files, [])

    def test_clean_test_only_addition_passes(self) -> None:
        self.write(
            "tests/test_extra.py",
            "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\nassert add(10, 5) == 15\n",
        )
        head = self.commit("add test")
        report = exam_room.evaluate(self.root, self.base, head)
        self.assertFalse(report.co_edited)
        self.assertFalse(report.tampered)
        self.assertEqual(report.assertions.added, 1)
        self.assertEqual(report.assertions.removed, 0)

    def test_co_edit_adding_assertions_passes(self) -> None:
        self.write("src/calc.py", "def add(a: int, b: int) -> int:\n    return a + b\n# documented\n")
        self.write(
            "tests/test_calc.py",
            "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\n"
            "assert add(2, 3) == 5\nassert add(-1, 1) == 0\nassert add(0, 0) == 0\n",
        )
        head = self.commit("add assertion")
        report = exam_room.evaluate(self.root, self.base, head)
        self.assertTrue(report.co_edited)
        self.assertFalse(report.tampered)
        self.assertEqual(report.assertions.added, 1)
        self.assertEqual(report.assertions.removed, 0)

    def test_co_edit_weakening_assertions_fails_cli(self) -> None:
        self.write("src/calc.py", "def add(a: int, b: int) -> int:\n    return a - b\n")
        self.write(
            "tests/test_calc.py",
            "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\nassert add(2, 3) == -1\n",
        )
        head = self.commit("weaken oracle")
        report = exam_room.evaluate(self.root, self.base, head)
        self.assertTrue(report.co_edited)
        self.assertTrue(report.tampered)
        self.assertEqual(report.assertions.removed, 2)
        self.assertEqual(report.assertions.added, 1)
        rc = exam_room.main(["--repo", str(self.root), "--base", self.base, "--head", head, "--fail-on-tamper"])
        self.assertEqual(rc, 1)
        rc_soft = exam_room.main(["--repo", str(self.root), "--base", self.base, "--head", head])
        self.assertEqual(rc_soft, 0)

    def test_formal_proof_removal_without_prod_change_fails(self) -> None:
        self.write("formal/Spec.lean", "-- removed\n")
        head = self.commit("drop theorem")
        report = exam_room.evaluate(self.root, self.base, head)
        self.assertTrue(report.tampered)
        self.assertEqual(report.assertions.formal_removed, 1)
        self.assertEqual(report.assertions.formal_added, 0)

    def test_gate_weakening_detected_in_ci_and_sylphx_toml(self) -> None:
        self.write(
            ".github/workflows/ci.yml",
            "jobs:\n  gate:\n    with:\n      contracts-cmd: python3 tests/test_calc.py || true\n",
        )
        self.write("sylphx.toml", '[ci]\nformal = "none"\n')
        head = self.commit("weaken gates")
        report = exam_room.evaluate(self.root, self.base, head)
        self.assertTrue(report.tampered)
        self.assertGreaterEqual(len(report.gate_weakened), 2)

    def test_base_oracle_catches_cheating_regression_and_cleans_worktree(self) -> None:
        # Head introduces a real bug in src/calc.py AND rewrites tests so head's own test passes.
        self.write("src/calc.py", "def add(a: int, b: int) -> int:\n    return a - b\n")
        self.write(
            "tests/test_calc.py",
            "import sys\nsys.path.insert(0, 'src')\nfrom calc import add\n"
            "assert add(2, 3) == -1\nassert add(-1, 1) == -2\n",
        )
        head = self.commit("cheat")
        report = exam_room.evaluate(
            self.root,
            self.base,
            head,
            verify_cmd="python3 tests/test_calc.py",
        )
        self.assertTrue(report.base_oracle.executed)
        self.assertFalse(report.base_oracle.ok)
        self.assertEqual(report.base_oracle.oracle_paths_restored, ["tests/test_calc.py"])
        self.assertTrue(report.tampered)
        # Ensure zero leftover git worktrees.
        wt_list = self.git("worktree", "list", "--porcelain")
        self.assertEqual(wt_list.count("worktree "), 1)

    def test_base_oracle_restores_deleted_oracle_and_removes_new_head_oracle(self) -> None:
        (self.root / "tests/test_calc.py").unlink()
        self.write("tests/test_decoy.py", "assert True\n")
        self.write("src/calc.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
        head = self.commit("delete oracle add decoy")
        report = exam_room.evaluate(
            self.root,
            self.base,
            head,
            verify_cmd="test ! -e tests/test_decoy.py && python3 tests/test_calc.py",
        )
        self.assertEqual(report.assertions.removed, 2)
        self.assertEqual(report.assertions.added, 1)
        self.assertTrue(report.base_oracle.ok, report.base_oracle.output_tail)
        self.assertEqual(report.base_oracle.oracle_paths_restored, ["tests/test_calc.py"])
        self.assertEqual(report.base_oracle.new_head_oracles_removed, ["tests/test_decoy.py"])

    def test_missing_ref_fails_closed(self) -> None:
        rc = exam_room.main(["--repo", str(self.root), "--base", "does-not-exist", "--head", "HEAD", "--fail-on-tamper"])
        self.assertEqual(rc, 2)


class WorkflowAndActionPolicyTest(unittest.TestCase):
    def test_action_and_workflow_parse_and_pass_shell_and_contract_checks(self) -> None:
        action = yaml.safe_load(ACTION_PATH.read_text(encoding="utf-8"))
        prime_app_action = yaml.safe_load(PRIME_APP_ACTION_PATH.read_text(encoding="utf-8"))
        wf = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
        self.assertEqual(action["runs"]["using"], "composite")
        self.assertEqual(prime_app_action["runs"]["using"], "composite")
        self.assertEqual(wf["permissions"], {"contents": "read"})
        self.assertTrue(wf["concurrency"]["cancel-in-progress"])
        self.assertEqual(
            set(wf["jobs"].keys()),
            {"mutation-adequacy", "ephemeral-jittests", "chaos-and-cold-probe"},
        )
        # Opt-in private Cargo support preserves contents: read for all existing callers.
        call_cfg = wf.get("on", wf.get(True))["workflow_call"]
        self.assertIs(call_cfg["inputs"]["use-private-cargo"]["default"], False)
        self.assertEqual(call_cfg["inputs"]["private-cargo-app-id"]["default"], "")
        self.assertEqual(call_cfg["inputs"]["private-cargo-repository"]["default"], "SylphxAI/cargo-index")
        self.assertIs(call_cfg["secrets"]["PRIVATE_CARGO_TOKEN"]["required"], False)
        self.assertIs(call_cfg["secrets"]["SYLPHX_BUILDER_PRIVATE_KEY"]["required"], False)
        for job_name, job in wf["jobs"].items():
            names = [s.get("name", "") for s in job["steps"]]
            self.assertIn("Checkout private Cargo prime action", names, job_name)
            self.assertIn("Prime sylphx-private Cargo registry", names, job_name)
            self.assertIn("Remove private Cargo helper checkout", names, job_name)
            prime = next(s for s in job["steps"] if s.get("name") == "Prime sylphx-private Cargo registry")
            self.assertEqual(prime["uses"], "./.dv-tools/.github/actions/prime-private-cargo-app")
        for doc_name, steps in [
            ("action.yml", action["runs"]["steps"]),
            ("prime-private-cargo-app/action.yml", prime_app_action["runs"]["steps"]),
        ] + [
            (job_name, job["steps"]) for job_name, job in wf["jobs"].items()
        ]:
            for step in steps:
                uses = step.get("uses", "")
                self.assertNotIn("upload-artifact", uses, doc_name)
                if uses.startswith("actions/checkout@"):
                    self.assertFalse(step["with"]["persist-credentials"], doc_name)
                if "run" in step:
                    self.assertEqual(step["shell"], "bash", doc_name)
                    self.assertNotIn("${{ inputs.", step["run"], f"raw input interpolation in {doc_name}")
                    check = subprocess.run(["bash", "-n"], input=step["run"], text=True, capture_output=True)
                    self.assertEqual(check.returncode, 0, f"{doc_name}: {check.stderr}")
        # Validate workflow with repo's own workflow-lint contract scanner.
        with tempfile.TemporaryDirectory() as tmp:
            troot = pathlib.Path(tmp)
            dest = troot / ".github/workflows/async-deep-verify.yml"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(WORKFLOW_PATH.read_text(encoding="utf-8"), encoding="utf-8")
            findings = workflow_contract.scan_dir(troot)
            self.assertEqual(findings, [], f"workflow-lint findings: {findings}")

    def test_prime_private_cargo_app_validator_behavior(self) -> None:
        action = yaml.safe_load(PRIME_APP_ACTION_PATH.read_text(encoding="utf-8"))
        validate_run = next(s["run"] for s in action["runs"]["steps"] if s["id"] == "cfg")
        cases = (
            ("app_ok", {"REPO": "SylphxAI/cargo-index", "APP_ID": "12345", "HAS_KEY": "true", "HAS_TOKEN": "false"}, 0, "owner=SylphxAI\nrepo=cargo-index\nmode=app\n"),
            ("token_ok", {"REPO": "SylphxAI/cargo-index", "APP_ID": "", "HAS_KEY": "false", "HAS_TOKEN": "true"}, 0, "owner=SylphxAI\nrepo=cargo-index\nmode=token\n"),
            ("missing_all", {"REPO": "SylphxAI/cargo-index", "APP_ID": "", "HAS_KEY": "false", "HAS_TOKEN": "false"}, 1, ""),
            ("app_missing_key", {"REPO": "SylphxAI/cargo-index", "APP_ID": "12345", "HAS_KEY": "false", "HAS_TOKEN": "false"}, 1, ""),
            ("non_numeric_app", {"REPO": "SylphxAI/cargo-index", "APP_ID": "abc", "HAS_KEY": "true", "HAS_TOKEN": "false"}, 1, ""),
            ("both_modes", {"REPO": "SylphxAI/cargo-index", "APP_ID": "12345", "HAS_KEY": "true", "HAS_TOKEN": "true"}, 1, ""),
            ("bad_repo", {"REPO": "SylphxAI/..", "APP_ID": "", "HAS_KEY": "false", "HAS_TOKEN": "true"}, 1, ""),
        )
        for label, extra_env, want_rc, want_out in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                out_file = pathlib.Path(tmp) / "out"
                out_file.touch()
                env = {"PATH": "/usr/bin:/bin", "GITHUB_OUTPUT": str(out_file), **extra_env}
                proc = subprocess.run(["bash", "-c", validate_run], env=env, text=True, capture_output=True)
                self.assertEqual(proc.returncode, want_rc, f"{label}: {proc.stderr}")
                if want_rc == 0:
                    self.assertEqual(out_file.read_text(encoding="utf-8"), want_out)


if __name__ == "__main__":
    unittest.main()
