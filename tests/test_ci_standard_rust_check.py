"""Tests for strict positive-allowlist YAML 1.2 [ci] rust_check_workflows validation."""
from __future__ import annotations

import copy
import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree


LAST = "3bbd7afab21f454b3646cc7f1d8b8e637e146273"
GOOD_RC = (
    "name: Rust check\n"
    "on:\n"
    "  workflow_dispatch:\n"
    "    inputs:\n"
    "      ref:\n"
    "        description: Branch, tag, or commit\n"
    "        required: true\n"
    "        type: string\n"
    "      packages:\n"
    "        description: Space-separated package names\n"
    "        required: false\n"
    "        type: string\n"
    "        default: ''\n"
    "      tests:\n"
    "        description: Also check test targets\n"
    "        required: false\n"
    "        type: boolean\n"
    "        default: false\n"
    "      workspace:\n"
    "        description: Cargo workspace directory\n"
    "        required: false\n"
    "        type: string\n"
    "        default: '.'\n"
    "      request:\n"
    "        description: Request id\n"
    "        required: false\n"
    "        type: string\n"
    "        default: ''\n"
    "run-name: sylphx-check ${{ inputs.request }}\n"
    "permissions:\n"
    "  contents: read\n"
    "jobs:\n"
    "  check:\n"
    "    permissions:\n"
    "      contents: read\n"
    "      id-token: write\n"
    f"    uses: SylphxAI/.github/.github/workflows/rust-check.yml@{LAST}\n"
    "    with:\n"
    "      ref: ${{ inputs.ref }}\n"
    "      packages: ${{ inputs.packages }}\n"
    "      tests: ${{ inputs.tests }}\n"
    "      workspace: ${{ inputs.workspace }}\n"
)


class RustCheckWorkflowTests(unittest.TestCase):
    def test_valid_and_staged(self) -> None:
        ok = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/sylphx-check.yml": GOOD_RC,
            "sylphx.toml": (
                '[ci]\nstandard = "5-gate"\n'
                'rust_check_workflows = ["sylphx-check.yml"]\n'
                'formal = "none"\nformal_reason = "app"\n'
            ),
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(ok), set(ok), repository="SylphxAI/demo"), [])
        pinned = dict(ok, **{".github/workflows/sylphx-check.yml": GOOD_RC.replace(LAST, "a" * 40)})
        self.assertEqual(CS.full_tree_findings(_MemTree(pinned), set(pinned), repository="SylphxAI/demo"), [])
        no_oidc = dict(ok, **{".github/workflows/sylphx-check.yml": GOOD_RC.replace("      id-token: write\n", "")})
        self.assertEqual(CS.full_tree_findings(_MemTree(no_oidc), set(no_oidc), repository="SylphxAI/demo"), [])
        staged = dict(ok, **{"sylphx.toml": '[ci]\nrust_check_workflows = ["sylphx-check.yml"]\n'})
        self.assertEqual(CS._evaluate(_MemTree(staged), None, set(staged), set(), set(), repository="SylphxAI/demo", mode_override="staged"), [])
        missing = {k: v for k, v in staged.items() if k != ".github/workflows/sylphx-check.yml"}
        got = "\n".join(r["reason"] for r in CS._evaluate(_MemTree(missing), None, set(missing), set(), set(), repository="SylphxAI/demo", mode_override="staged"))
        self.assertIn("does not exist", got)

    def test_bypass_vectors_fail_closed(self) -> None:
        ok = {
            ".github/workflows/ci.yml": VALID_CI,
            "sylphx.toml": (
                '[ci]\nstandard = "5-gate"\n'
                'rust_check_workflows = ["sylphx-check.yml"]\n'
                'formal = "none"\nformal_reason = "app"\n'
            ),
        }
        cases = (
            ("top_env", "env:\n  FOO: bar\n" + GOOD_RC, "disallowed top-level key(s): env"),
            ("top_defaults", "defaults:\n  run:\n    shell: sh\n" + GOOD_RC, "disallowed top-level key(s): defaults"),
            ("top_name_expr", GOOD_RC.replace("name: Rust check", "name: check ${{ toJSON(vars) }}"), "top-level 'name' must be a static literal"),
            ("job_name_expr", GOOD_RC.replace("  check:\n", "  check:\n    name: check ${{ toJSON(vars) }}\n"), "Job 'check' name must be a static literal"),
            ("run_name_expr", GOOD_RC.replace("${{ inputs.request }}", "${{ inputs.ref }}"), "run-name must be static"),
            ("top_perms_oidc", GOOD_RC.replace("permissions:\n  contents: read\n", "permissions:\n  contents: read\n  id-token: write\n"), "top-level permissions must be strictly"),
            ("top_perms_write", GOOD_RC.replace("permissions:\n  contents: read\n", "permissions:\n  contents: write\n"), "top-level permissions must be strictly"),
            ("trigger_push", GOOD_RC.replace("on:\n  workflow_dispatch:\n", "on:\n  push:\n  workflow_dispatch:\n"), "trigger 'push' is forbidden"),
            ("empty_on", "name: Rust check\non: {}\nrun-name:" + GOOD_RC.split("run-name:", 1)[1], "must declare 'workflow_dispatch'"),
            ("true_top_key", "name: Rust check\ntrue:\n  workflow_dispatch:\nrun-name:" + GOOD_RC.split("run-name:", 1)[1], "disallowed top-level key(s)"),
            ("extra_input", GOOD_RC.replace("      request:", "      evil:\n        type: string\n      request:"), "forbids key(s): evil"),
            ("bad_input_type", GOOD_RC.replace("        type: boolean", "        type: choice"), "type boolean"),
            ("wrong_input_type_ref", GOOD_RC.replace("        required: true\n        type: string", "        required: true\n        type: boolean"), "type string"),
            ("default_yaml11_yes", GOOD_RC.replace("default: false", "default: yes"), "default must match type 'boolean'"),
            ("required_yaml11_yes", GOOD_RC.replace("required: true", "required: yes"), "required must be a YAML 1.2 boolean"),
            ("default_map", GOOD_RC.replace("default: false", "default: {}"), "default must match type 'boolean'"),
            ("desc_non_str", GOOD_RC.replace("description: Request id", "description: []"), "description must be a string"),
            ("yaml11_bool_default", GOOD_RC.replace("default: false", "default: !!bool no"), "YAML 1.2 booleans"),
            ("yaml_bool_map", GOOD_RC.replace("default: false", "default: !!bool {}"), "YAML 1.2 booleans"),
            ("extra_job", GOOD_RC + "  evil:\n    uses: SylphxAI/.github/.github/workflows/rust-check.yml@main\n", "strictly one job named 'check'"),
            ("wrong_job_name", GOOD_RC.replace("  check:", "  other:"), "strictly one job named 'check'"),
            ("job_steps", GOOD_RC + "    steps:\n      - run: echo evil\n", "disallowed key(s): steps"),
            ("job_secrets", GOOD_RC + "    secrets: inherit\n", "disallowed key(s): secrets"),
            ("job_env", GOOD_RC + "    env:\n      FOO: bar\n", "disallowed key(s): env"),
            ("job_perms_write", GOOD_RC.replace("      contents: read\n      id-token: write", "      contents: write\n      id-token: write"), "permissions must contain contents: read"),
            ("job_perms_missing_read", GOOD_RC.replace("      contents: read\n      id-token: write", "      id-token: write"), "permissions must contain contents: read"),
            ("foreign_uses", GOOD_RC.replace("SylphxAI/.github", "evil/repo"), "must delegate strictly"),
            ("retired_main", GOOD_RC.replace(LAST, "main"), "must delegate strictly"),
            ("tag_uses", GOOD_RC.replace(LAST, "v1"), "must delegate strictly"),
            ("extra_with", GOOD_RC + "      git-deps: evil/repo\n", "forbids key(s): git-deps"),
            ("literal_with_ref", GOOD_RC.replace("ref: ${{ inputs.ref }}", "ref: evil"), "with.ref must equal strictly"),
            ("expr_with_ws", GOOD_RC.replace("workspace: ${{ inputs.workspace }}", "workspace: ${{ inputs.ref }}"), "with.workspace must equal strictly"),
            ("dup_key", GOOD_RC + "  check:\n    uses: x\n", "Duplicate YAML mapping key"),
            ("anchor", GOOD_RC.replace("  check:", "  check: &c"), "YAML anchors are forbidden"),
        )
        for label, body, expect in cases:
            t = dict(ok, **{".github/workflows/sylphx-check.yml": body})
            got = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(t), set(t), repository="SylphxAI/demo"))
            self.assertIn(expect, got, f"{label}: got={got!r}")

    def test_names_cross_declare_missing_policy_and_unlisted(self) -> None:
        ok = {".github/workflows/ci.yml": VALID_CI, ".github/workflows/sylphx-check.yml": GOOD_RC}
        bad = dict(ok, **{"sylphx.toml": '[ci]\nstandard = "5-gate"\nrust_check_workflows = ["sylphx-check.yml", "sylphx-check.yml", "../sylphx-check.yml", "evil.yml"]\nmoney_catalogue_workflows = ["sylphx-check.yml"]\nformal = "none"\nformal_reason = "app"\n'})
        reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad), set(bad), repository="SylphxAI/demo"))
        for needle in ("Duplicate entry", "../sylphx-check.yml", "'evil.yml' violates", "cannot be cross-declared"):
            self.assertIn(needle, reasons)

        pol_missing = copy.deepcopy(CS.load_policy())
        pol_missing.pop("rust_check_policy", None)
        self.assertIn("missing required 'rust_check_policy'", "\n".join(r["reason"] for r in CS._RC.check_rust_check_workflow(".github/workflows/sylphx-check.yml", GOOD_RC, pol_missing)))
        self.assertTrue(CS._RC.validate_rust_check_names({"rust_check_workflows": ["sylphx-check.yml"]}, pol_missing)[1])

        _, allowed, _, _, _, _, errs = CS._resolve_mode_and_allowlist("SylphxAI/unlisted", {"rust_check_workflows": ["sylphx-check.yml"]}, CS.load_policy(), None)
        self.assertEqual(errs, [])
        self.assertNotIn("sylphx-check.yml", allowed)


if __name__ == "__main__":
    unittest.main()
