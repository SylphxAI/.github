"""Tests for strict positive-allowlist YAML 1.2 [ci] indexnow_workflows and shared indexnow.yml."""
from __future__ import annotations

import copy
from pathlib import Path
import unittest
import yaml

from tests.test_ci_standard import CS, VALID_CI, _MemTree

ROOT = Path(__file__).resolve().parents[1]

GOOD_IX = (
    "name: IndexNow Production\n"
    "on:\n"
    "  check_run:\n"
    "    types: [completed]\n"
    "  workflow_dispatch:\n"
    "    inputs:\n"
    "      sha:\n"
    "        description: Full Production deployment SHA\n"
    "        required: true\n"
    "        type: string\n"
    "permissions:\n"
    "  contents: read\n"
    "jobs:\n"
    "  submit:\n"
    "    concurrency:\n      group: indexnow-production\n      cancel-in-progress: false\n"
    "    name: Submit production sitemap\n"
    "    if: github.ref == 'refs/heads/main' && (github.event_name == 'workflow_dispatch' || "
    "(github.event_name == 'check_run' && github.event.check_run.app.id == 1299545 && "
    "github.event.check_run.conclusion == 'success' && startsWith(github.event.check_run.name, 'sylphx/deploy (') && "
    "contains(github.event.check_run.name, '/Production · ')))\n"
    "    permissions:\n"
    "      contents: read\n"
    "      checks: read\n"
    "    uses: SylphxAI/.github/.github/workflows/indexnow.yml@main\n"
    "    with:\n"
    "      sha: ${{ github.event.check_run.head_sha || inputs.sha }}\n"
)


class IndexNowWorkflowTests(unittest.TestCase):
    def test_reusable_workflow_contract(self) -> None:
        wf = ROOT / ".github/workflows/indexnow.yml"
        doc = yaml.safe_load(wf.read_text(encoding="utf-8"))
        self.assertEqual(doc["permissions"], {})
        on_cfg = doc.get("on", doc.get(True))
        self.assertEqual(list(on_cfg), ["workflow_call"])
        self.assertEqual(on_cfg["workflow_call"]["inputs"]["sha"]["required"], True)
        job = doc["jobs"]["submit"]
        self.assertEqual(job["permissions"], {"contents": "read", "checks": "read"})
        self.assertIn("1299545", job["if"])
        self.assertIn("inputs.sha == github.event.check_run.head_sha", job["if"])
        self.assertRegex(job["steps"][0]["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        self.assertIs(job["steps"][0]["with"]["persist-credentials"], False)
        run_cmd = job["steps"][1]["run"]
        self.assertIn("^[0-9a-f]{40}$", run_cmd)
        self.assertIn("LC_ALL=C", run_cmd)
        self.assertIn("compare/${GITHUB_REF_NAME}...${DEPLOYED_SHA}", run_cmd)

    def test_valid_and_staged(self) -> None:
        ok = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/indexnow.yml": GOOD_IX,
            "sylphx.toml": (
                '[ci]\nstandard = "5-gate"\n'
                'indexnow_workflows = ["indexnow.yml"]\n'
                'formal = "none"\nformal_reason = "app"\n'
            ),
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(ok), set(ok), repository="SylphxAI/demo"), [])
        pinned = dict(ok, **{".github/workflows/indexnow.yml": GOOD_IX.replace("@main", "@" + "b" * 40)})
        self.assertEqual(CS.full_tree_findings(_MemTree(pinned), set(pinned), repository="SylphxAI/demo"), [])
        wd_only = (
            "name: IndexNow\non:\n  workflow_dispatch:\n    inputs:\n      sha:\n        required: true\n        type: string\n"
            "permissions:\n  contents: read\n"
            "jobs:\n  submit:\n    concurrency: {group: indexnow, cancel-in-progress: false}\n    if: github.ref == 'refs/heads/master'\n    permissions:\n      contents: read\n      checks: read\n"
            "    uses: SylphxAI/.github/.github/workflows/indexnow.yml@main\n    with:\n      sha: ${{ inputs.sha }}\n"
        )
        self.assertEqual(CS.full_tree_findings(_MemTree(dict(ok, **{".github/workflows/indexnow.yml": wd_only})), set(ok), repository="SylphxAI/demo"), [])
        staged = dict(ok, **{"sylphx.toml": '[ci]\nindexnow_workflows = ["indexnow.yml"]\n'})
        self.assertEqual(CS._evaluate(_MemTree(staged), None, set(staged), set(), set(), repository="SylphxAI/demo", mode_override="staged"), [])
        missing = {k: v for k, v in staged.items() if k != ".github/workflows/indexnow.yml"}
        got = "\n".join(r["reason"] for r in CS._evaluate(_MemTree(missing), None, set(missing), set(), set(), repository="SylphxAI/demo", mode_override="staged"))
        self.assertIn("does not exist", got)

    def test_bypass_vectors_fail_closed(self) -> None:
        ok = {
            ".github/workflows/ci.yml": VALID_CI,
            "sylphx.toml": (
                '[ci]\nstandard = "5-gate"\n'
                'indexnow_workflows = ["indexnow.yml"]\n'
                'formal = "none"\nformal_reason = "app"\n'
            ),
        }
        cases = (
            ("top_env", "env:\n  FOO: bar\n" + GOOD_IX, "disallowed top-level key(s): env"),
            ("top_name_expr", GOOD_IX.replace("name: IndexNow Production", "name: x ${{ toJSON(vars) }}"), "top-level 'name' must be a static literal"),
            ("top_perms_checks", GOOD_IX.replace("  contents: read\n", "  contents: read\n  checks: read\n", 1), "top-level permissions must be strictly"),
            ("missing_conc", GOOD_IX.replace("    concurrency:\n      group: indexnow-production\n      cancel-in-progress: false\n", ""), "concurrency must be a mapping"),
            ("top_lock", "concurrency: {group: indexnow, cancel-in-progress: false}\n" + GOOD_IX, "disallowed top-level key(s): concurrency"),
            ("conc_expr", GOOD_IX.replace("group: indexnow-production", "group: ix-${{ github.sha }}"), "static literal"),
            ("conc_cancel_true", GOOD_IX.replace("cancel-in-progress: false", "cancel-in-progress: true"), "cancel-in-progress: false"),
            ("failed_check", GOOD_IX.replace("success", "failure"), "filter successful"),
            ("bad_trigger", GOOD_IX.replace("  check_run:\n    types: [completed]\n", "  pull_request:\n"), "trigger 'pull_request' is forbidden"),
            ("bad_cr_types", GOOD_IX.replace("types: [completed]", "types: [created]"), "types: [completed]"),
            ("optional_sha", GOOD_IX.replace("required: true", "required: false"), "required string input 'sha'"),
            ("yaml11_required", GOOD_IX.replace("required: true", "required: yes"), "required string input 'sha'"),
            ("extra_job", GOOD_IX + "  unit:\n    runs-on: sylphx-linux-control\n    steps:\n      - run: echo x\n", "strictly one job named 'submit'"),
            ("job_steps", GOOD_IX + "    steps:\n      - run: echo evil\n", "disallowed key(s): steps"),
            ("job_name_expr", GOOD_IX.replace("Submit production sitemap", "x ${{ toJSON(github) }}"), "Job 'submit' name must be a static literal"),
            ("job_perms_oidc", GOOD_IX.replace("      checks: read", "      checks: read\n      id-token: write"), "permissions must be strictly"),
            ("foreign_uses", GOOD_IX.replace("SylphxAI/.github/.github/workflows/indexnow.yml@main", "evil/repo/.github/workflows/indexnow.yml@main"), "must delegate strictly"),
            ("tag_uses", GOOD_IX.replace("@main", "@v1"), "must delegate strictly"),
            ("if_or_bypass", GOOD_IX.replace("if: github.ref == 'refs/heads/main'", "if: github.ref == 'refs/heads/main' || true"), "at top-level &&"),
            ("if_outer_space", GOOD_IX.replace(next(line.strip() for line in GOOD_IX.splitlines() if "if: github.ref" in line), "if: \" ${{ github.ref == 'refs/heads/main' }}\""), "at top-level &&"),
            ("if_bracket_and", GOOD_IX.replace("if: github.ref == 'refs/heads/main'", "if: fromJSON('[true]')[true && github.ref == 'refs/heads/main']"), "at top-level &&"),
            ("bad_with_sha", GOOD_IX.replace("${{ github.event.check_run.head_sha || inputs.sha }}", "evil"), "with must be strictly"),
            ("dup_key", GOOD_IX + "  submit:\n    uses: x\n", "Duplicate YAML mapping key"),
            ("anchor", GOOD_IX.replace("  submit:", "  submit: &s"), "YAML anchors are forbidden"),
        )
        for label, body, expect in cases:
            t = dict(ok, **{".github/workflows/indexnow.yml": body})
            got = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(t), set(t), repository="SylphxAI/demo"))
            self.assertIn(expect, got, f"{label}: got={got!r}")

    def test_names_cross_declare_missing_policy_and_unlisted(self) -> None:
        ok = {".github/workflows/ci.yml": VALID_CI, ".github/workflows/indexnow.yml": GOOD_IX}
        bad = dict(ok, **{"sylphx.toml": '[ci]\nstandard = "5-gate"\nindexnow_workflows = ["indexnow.yml", "indexnow.yml", "../indexnow.yml", "evil.yml"]\nimage_publish_workflows = ["indexnow.yml"]\nrust_check_workflows = ["indexnow.yml"]\nformal = "none"\nformal_reason = "app"\n'})
        reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad), set(bad), repository="SylphxAI/demo"))
        for needle in ("Duplicate entry", "../indexnow.yml", "'evil.yml' violates", "cannot be cross-declared in image_publish_workflows and indexnow_workflows", "cannot be cross-declared in rust_check_workflows and indexnow_workflows"):
            self.assertIn(needle, reasons)

        pol_missing = copy.deepcopy(CS.load_policy())
        pol_missing.pop("indexnow_policy", None)
        self.assertIn("missing required 'indexnow_policy'", "\n".join(r["reason"] for r in CS._IX.check_indexnow_workflow(".github/workflows/indexnow.yml", GOOD_IX, pol_missing)))
        self.assertTrue(CS._IX.validate_indexnow_names({"indexnow_workflows": ["indexnow.yml"]}, pol_missing)[1])

        _, allowed, _, _, _, _, errs = CS._resolve_mode_and_allowlist("SylphxAI/unlisted", {"indexnow_workflows": ["indexnow.yml"]}, CS.load_policy(), None)
        self.assertEqual(errs, [])
        self.assertNotIn("indexnow.yml", allowed)


if __name__ == "__main__":
    unittest.main()
