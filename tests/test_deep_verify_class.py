"""Contract tests for optional class `deep_verify` (`deep-verify.yml`)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "ci_standard_dv", ROOT / ".github/actions/stack-conformance/ci_standard.py"
)
CS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CS)

sys.path.insert(0, str(ROOT / ".github/actions/workflow-lint"))
import contract as wf_contract  # noqa: E402

VALID_CI = """\
name: CI
on: [pull_request, merge_group, push]
concurrency:
  group: ${{ github.workflow }}-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
jobs:
  static-and-policy:
    runs-on: sylphx-linux-control
    timeout-minutes: 5
    steps: [{run: "echo ok"}]
  formal-proofs:
    needs: [static-and-policy]
    runs-on: sylphx-linux-standard
    timeout-minutes: 5
    steps: [{run: "echo ok"}]
  real-contracts:
    needs: [static-and-policy]
    runs-on: sylphx-linux-large
    timeout-minutes: 8
    steps: [{run: "echo ok"}]
  scale-and-chaos:
    needs: [static-and-policy]
    runs-on: sylphx-linux-large
    timeout-minutes: 6
    steps: [{run: "echo ok"}]
  e2e-and-live-truth:
    needs: [static-and-policy, real-contracts]
    runs-on: sylphx-linux-standard
    timeout-minutes: 8
    steps: [{run: "echo ok"}]
  ci-ok:
    if: always()
    needs: [static-and-policy, formal-proofs, real-contracts, scale-and-chaos, e2e-and-live-truth]
    runs-on: sylphx-linux-control
    timeout-minutes: 5
    steps: [{run: "echo ok"}]
"""

TEMPLATE_PATH = ROOT / "workflow-templates/deep-verify.yml"
TEMPLATE_TEXT = TEMPLATE_PATH.read_text(encoding="utf-8")


class _MemTree:
    def __init__(self, files: dict[str, str]):
        self.files = files

    def _prefetch(self, paths) -> None:
        return None

    def read(self, path: str, encoding_errors: str = "replace") -> str:
        return self.files.get(path, "")


def _tree(dv_text: str = TEMPLATE_TEXT, *, declare: bool = True) -> dict[str, str]:
    classes = 'classes = ["deep_verify"]\n' if declare else ""
    return {
        ".github/workflows/ci.yml": VALID_CI,
        ".github/workflows/deep-verify.yml": dv_text,
        "sylphx.toml": f'[ci]\nstandard = "5-gate"\n{classes}formal = "none"\nformal_reason = "test"\n',
    }


class DeepVerifyClassTests(unittest.TestCase):
    def test_template_parses_and_passes_workflow_lint_and_ci_standard(self) -> None:
        doc = yaml.safe_load(TEMPLATE_TEXT)
        self.assertEqual(doc["permissions"], {"contents": "read"})
        self.assertIn(doc["concurrency"]["cancel-in-progress"], (True, "${{ github.event_name == 'pull_request' }}"))
        self.assertEqual(wf_contract.scan_workflow("workflow-templates/deep-verify.yml", TEMPLATE_TEXT), [])
        tree = _tree()
        self.assertEqual(CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/infra"), [])

    def test_accepts_full_40_hex_commit_sha_pins(self) -> None:
        sha = "1" * 40
        pinned = TEMPLATE_TEXT.replace("async-deep-verify.yml@main", f"async-deep-verify.yml@{sha}").replace(
            "exam-room-guard@main", f"exam-room-guard@{sha}"
        )
        tree = _tree(pinned)
        self.assertEqual(CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/infra"), [])

    def test_undeclared_deep_verify_is_still_rejected(self) -> None:
        tree = _tree(declare=False)
        rows = CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/infra")
        self.assertTrue(any(r["rule"] == CS.RULE_WORKFLOW and r["path"] == ".github/workflows/deep-verify.yml" for r in rows))

    def test_rejects_wrong_ref_inline_run_write_perms_secrets_and_pr_target(self) -> None:
        cases = (
            ("wrong_ref_tag", TEMPLATE_TEXT.replace("async-deep-verify.yml@main", "async-deep-verify.yml@v1"), "must delegate strictly"),
            ("wrong_ref_short_sha", TEMPLATE_TEXT.replace("async-deep-verify.yml@main", "async-deep-verify.yml@deadbeef"), "must delegate strictly"),
            ("wrong_exam_ref", TEMPLATE_TEXT.replace("exam-room-guard@main", "exam-room-guard@v1"), "disallowed action"),
            ("missing_async", TEMPLATE_TEXT.replace("SylphxAI/.github/.github/workflows/async-deep-verify.yml@main", "SylphxAI/.github/.github/workflows/live-surface-oracle.yml@main"), "must delegate strictly"),
            ("inline_run", TEMPLATE_TEXT.replace("- uses: SylphxAI/.github/.github/actions/exam-room-guard@main", "- run: echo evil"), "disallowed key(s): run"),
            ("write_perm", TEMPLATE_TEXT.replace("contents: read", "contents: write", 1), "permissions must be strictly"),
            ("secrets_inherit", TEMPLATE_TEXT.replace("uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main", "uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main\n    secrets: inherit"), "never 'inherit'"),
            ("secrets_empty", TEMPLATE_TEXT.replace("uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main", "uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main\n    secrets: {}"), "never 'inherit'"),
            ("secrets_disallowed", TEMPLATE_TEXT.replace("uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main", "uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main\n    secrets:\n      NPM_TOKEN: ${{ secrets.NPM_TOKEN }}"), "secret 'NPM_TOKEN' is disallowed"),
            ("secrets_alias", TEMPLATE_TEXT.replace("uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main", "uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main\n    secrets:\n      SYLPHX_BUILDER_PRIVATE_KEY: ${{ secrets.NPM_TOKEN }}"), "must strictly forward ${{ secrets.SYLPHX_BUILDER_PRIVATE_KEY }}"),
            ("guard_job_secrets", TEMPLATE_TEXT.replace("  exam-room:\n", "  exam-room:\n    secrets: inherit\n"), "disallowed key(s): secrets"),
            ("pr_target", TEMPLATE_TEXT.replace("workflow_dispatch:", "pull_request_target:"), "trigger 'pull_request_target' is forbidden"),
            ("cancel_false", TEMPLATE_TEXT.replace("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", "cancel-in-progress: false"), "cancel-in-progress"),
            ("push_cancel_true", TEMPLATE_TEXT.replace("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", "cancel-in-progress: true"), "never true on trunk push"),
            ("checkout_creds", TEMPLATE_TEXT.replace("persist-credentials: false", "persist-credentials: true"), "persist-credentials: false"),
            ("yaml_anchor", TEMPLATE_TEXT.replace("deep:", "deep: &d"), "anchors are forbidden"),
        )
        for label, bad_text, needle in cases:
            with self.subTest(case=label):
                tree = _tree(bad_text)
                rows = CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/infra")
                reasons = "\n".join(r["reason"] for r in rows if r["path"] == ".github/workflows/deep-verify.yml")
                self.assertIn(needle, reasons, f"{label}: got {reasons!r}")

    def test_accepts_minimal_async_only_caller(self) -> None:
        minimal = (
            "name: Deep verify\n"
            "on:\n  workflow_dispatch:\n"
            "concurrency:\n  group: dv\n  cancel-in-progress: true\n"
            "permissions:\n  contents: read\n"
            "jobs:\n"
            "  deep:\n"
            "    uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main\n"
        )
        tree = _tree(minimal)
        self.assertEqual(CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/infra"), [])

    def test_accepts_allowlisted_private_cargo_secrets_identity_forwarded(self) -> None:
        for secret_name in ("SYLPHX_BUILDER_PRIVATE_KEY", "PRIVATE_CARGO_TOKEN"):
            with self.subTest(secret=secret_name):
                caller = (
                    "name: Deep verify\n"
                    "on:\n  workflow_dispatch:\n"
                    "concurrency:\n  group: dv\n  cancel-in-progress: true\n"
                    "permissions:\n  contents: read\n"
                    "jobs:\n"
                    "  deep:\n"
                    "    uses: SylphxAI/.github/.github/workflows/async-deep-verify.yml@main\n"
                    "    with:\n"
                    "      use-private-cargo: true\n"
                    "    secrets:\n"
                    f"      {secret_name}: ${{{{ secrets.{secret_name} }}}}\n"
                )
                tree = _tree(caller)
                self.assertEqual(CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/infra"), [])


if __name__ == "__main__":
    unittest.main()
