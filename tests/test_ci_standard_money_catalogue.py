"""Tests for strict [ci] money_catalogue_workflows validation."""
from __future__ import annotations

import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree


GOOD_MC = (
    "name: Money catalogue\n"
    "on:\n"
    "  push:\n"
    "    branches: [main]\n"
    "    paths:\n"
    "      - 'config/money-catalogue.json'\n"
    "  workflow_dispatch:\n"
    "permissions:\n"
    "  contents: read\n"
    "  id-token: write\n"
    "concurrency:\n"
    "  group: money-catalogue\n"
    "  cancel-in-progress: false\n"
    "jobs:\n"
    "  production:\n"
    "    if: github.ref == 'refs/heads/main'\n"
    "    runs-on: sylphx-linux-control\n"
    "    timeout-minutes: 10\n"
    "    env:\n"
    "      ACCESS_NAME: demo-money-catalogue-production\n"
    "    steps:\n"
    "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
    "      - run: bash scripts/money-catalogue-apply.sh\n"
)


class MoneyCatalogueWorkflowTests(unittest.TestCase):
    def test_money_catalogue_workflows_strict_oidc(self) -> None:
        ok = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/money-catalogue.yml": GOOD_MC,
            "sylphx.toml": (
                '[ci]\nstandard = "5-gate"\n'
                'money_catalogue_workflows = ["money-catalogue.yml"]\n'
                'formal = "none"\nformal_reason = "app"\n'
            ),
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(ok), set(ok), repository="SylphxAI/demo"), [])

        # pull_request + master + read-only test job + non-PR guarded apply job + verify dispatch sibling.
        pr_ok = (
            "on:\n  push:\n    branches: [master]\n  pull_request:\n  workflow_dispatch:\n"
            "permissions:\n  contents: read\n  id-token: write\n"
            "jobs:\n"
            "  test:\n    permissions:\n      contents: read\n    steps:\n      - run: bun test\n"
            "  preview:\n"
            "    if: ${{ needs.test.result == 'success' && github.event_name != 'pull_request' && github.ref == 'refs/heads/master' }}\n"
            "    env:\n      ACCESS_NAME: pixzy-money-catalogue-preview\n"
            "    steps:\n      - run: bash scripts/money-catalogue-apply.sh\n"
            "  verify:\n"
            "    if: ${{ needs.test.result == 'success' && github.event_name == 'workflow_dispatch' && inputs.verify_only == true }}\n"
            "    steps:\n      - run: python3 scripts/money-access-verify.py\n"
        )
        t_pr = dict(ok, **{".github/workflows/money-catalogue.yml": pr_ok})
        self.assertEqual(CS.full_tree_findings(_MemTree(t_pr), set(t_pr), repository="SylphxAI/demo"), [])

        # Nested parenthesized || alongside top-level && ref guard (viszy.ai pattern).
        viszy_if = GOOD_MC.replace(
            "if: github.ref == 'refs/heads/main'",
            "if: github.ref == 'refs/heads/main' && (github.event_name != 'workflow_dispatch' || inputs.target_env == 'all')",
        )
        t_viszy = dict(ok, **{".github/workflows/money-catalogue.yml": viszy_if})
        self.assertEqual(CS.full_tree_findings(_MemTree(t_viszy), set(t_viszy), repository="SylphxAI/demo"), [])

        for label, body, expect in (
            ("missing_top_perms", GOOD_MC.replace("permissions:\n  contents: read\n  id-token: write\n", ""), "must explicitly declare top-level 'permissions'"),
            ("contents_write", GOOD_MC.replace("contents: read", "contents: write"), "top-level permissions must be a subset"),
            ("write_all", GOOD_MC.replace("permissions:\n  contents: read\n  id-token: write", "permissions: write-all"), "top-level permissions must be a subset"),
            ("top_env", "env:\n  FOO: bar\n" + GOOD_MC, "top-level 'env' is forbidden"),
            ("bare_push", GOOD_MC.replace("push:\n    branches: [main]\n    paths:\n      - 'config/money-catalogue.json'", "push:"), "restrict branches"),
            ("bad_branch", GOOD_MC.replace("branches: [main]", "branches: [dev]"), "restrict branches"),
            ("bad_trigger", GOOD_MC.replace("workflow_dispatch:", "schedule:\n    - cron: '0 0 * * *'"), "trigger 'schedule' is forbidden"),
            ("cancel_true", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: true"), "cancel-in-progress: false"),
            ("top_or_bypass", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: github.ref == 'refs/heads/main' || true"), "at top-level &&"),
            ("missing_ref_guard", GOOD_MC.replace("    if: github.ref == 'refs/heads/main'\n", ""), "at top-level &&"),
            ("pr_without_excl", pr_ok.replace("github.event_name != 'pull_request' && ", ""), "github.event_name != 'pull_request'"),
            ("sibling_oidc_no_guard", GOOD_MC + "  evil:\n    steps:\n      - run: echo x\n", "OIDC job 'evil'"),
            ("bad_access_name", GOOD_MC.replace("demo-money-catalogue-production", "demo-evil-admin"), "env.ACCESS_NAME"),
            ("missing_access_name", GOOD_MC.replace("    env:\n      ACCESS_NAME: demo-money-catalogue-production\n", ""), "env.ACCESS_NAME"),
            ("no_apply_step", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "echo noop"), "must invoke scripts/money-catalogue-apply.sh"),
            ("falsy_apply_step", GOOD_MC.replace("      - run: bash scripts/money-catalogue-apply.sh", "      - if: false\n        run: bash scripts/money-catalogue-apply.sh"), "falsy if: guard"),
            ("reusable_uses", GOOD_MC + "  r:\n    uses: org/repo/.github/workflows/evil.yml@main\n    secrets: inherit\n", "reusable 'uses:' or 'secrets:'"),
            ("job_coe", GOOD_MC.replace("    timeout-minutes: 10", "    continue-on-error: true\n    timeout-minutes: 10"), "must not set continue-on-error"),
            ("step_coe", GOOD_MC.replace("      - run: bash", "      - continue-on-error: true\n        run: bash"), "step #2 must not set continue-on-error"),
            ("retired_merge", GOOD_MC.replace("sylphx-linux-control", "sylphx-linux-merge"), "retired '-merge' alias"),
            ("dup_key", GOOD_MC + "  production:\n    steps:\n      - run: echo dup\n", "Duplicate YAML mapping key"),
            ("no_oidc_on_apply", GOOD_MC.replace("  id-token: write\n", ""), "must hold id-token: write"),
        ):
            t = dict(ok, **{".github/workflows/money-catalogue.yml": body})
            got = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(t), set(t), repository="SylphxAI/demo"))
            self.assertIn(expect, got, f"{label}: got={got!r}")

        bad_names = dict(ok, **{"sylphx.toml": '[ci]\nstandard = "5-gate"\nmoney_catalogue_workflows = ["money-catalogue.yml", "money-catalogue.yml", "../money-catalogue.yml", "evil.yml"]\nformal = "none"\nformal_reason = "app"\n'})
        reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad_names), set(bad_names), repository="SylphxAI/demo"))
        for needle in ("Duplicate entry", "../money-catalogue.yml", "'evil.yml' violates"):
            self.assertIn(needle, reasons)

        # Unlisted mode must NOT allowlist money_catalogue_workflows.
        unlisted_cfg = {"money_catalogue_workflows": ["money-catalogue.yml"]}
        _, allowed, _, _, _, _, errs = CS._resolve_mode_and_allowlist("SylphxAI/unlisted", unlisted_cfg, CS.load_policy(), None)
        self.assertEqual(errs, [])
        self.assertNotIn("money-catalogue.yml", allowed)


if __name__ == "__main__":
    unittest.main()
