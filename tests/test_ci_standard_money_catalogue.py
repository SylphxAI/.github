"""Tests for strict YAML 1.2 [ci] money_catalogue_workflows validation."""
from __future__ import annotations

import copy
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
    def test_money_catalogue_valid_patterns(self) -> None:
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

        # pull_request + master + read-only test job (unrestricted) + guarded apply + guarded dispatch sibling.
        pr_ok = (
            "on:\n  push:\n    branches: [master]\n  pull_request:\n  workflow_dispatch:\n"
            "permissions:\n  contents: read\n  id-token: write\n"
            "jobs:\n"
            "  test:\n    permissions:\n      contents: read\n    steps:\n      - run: bun test\n"
            "  preview:\n"
            "    if: ${{ needs.test.result == 'success' && github.event_name != 'pull_request' && github.ref == 'refs/heads/master' }}\n"
            "    env:\n      ACCESS_NAME: pixzy-money-catalogue-preview\n"
            "    steps:\n      - uses: oven-sh/setup-bun@0c5077e51419868618aeaa5fe8019c62421857d6\n"
            "      - run: ./scripts/money-catalogue-apply.sh\n"
            "  verify:\n"
            "    if: ${{ needs.test.result == 'success' && github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/master' }}\n"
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

        # Staged mode accepts valid money-catalogue.yml and rejects invalid / missing.
        staged_ok = dict(ok, **{"sylphx.toml": '[ci]\nmoney_catalogue_workflows = ["money-catalogue.yml"]\n'})
        self.assertEqual(CS._evaluate(_MemTree(staged_ok), None, set(staged_ok), set(), set(), repository="SylphxAI/demo", mode_override="staged"), [])
        staged_missing = {k: v for k, v in staged_ok.items() if k != ".github/workflows/money-catalogue.yml"}
        got_missing = "\n".join(r["reason"] for r in CS._evaluate(_MemTree(staged_missing), None, set(staged_missing), set(), set(), repository="SylphxAI/demo", mode_override="staged"))
        self.assertIn("does not exist", got_missing)

    def test_money_catalogue_bypass_vectors_fail_closed(self) -> None:
        ok = {
            ".github/workflows/ci.yml": VALID_CI,
            "sylphx.toml": (
                '[ci]\nstandard = "5-gate"\n'
                'money_catalogue_workflows = ["money-catalogue.yml"]\n'
                'formal = "none"\nformal_reason = "app"\n'
            ),
        }
        cases = (
            ("missing_top_perms", GOOD_MC.replace("permissions:\n  contents: read\n  id-token: write\n", ""), "must explicitly declare top-level 'permissions'"),
            ("contents_write", GOOD_MC.replace("contents: read", "contents: write"), "top-level permissions must be a subset"),
            ("write_all", GOOD_MC.replace("permissions:\n  contents: read\n  id-token: write", "permissions: write-all"), "top-level permissions must be a subset"),
            ("top_env", "env:\n  FOO: bar\n" + GOOD_MC, "top-level 'env' is forbidden"),
            ("bare_push", GOOD_MC.replace("push:\n    branches: [main]\n    paths:\n      - 'config/money-catalogue.json'", "push:"), "restrict branches"),
            ("bad_branch", GOOD_MC.replace("branches: [main]", "branches: [dev]"), "restrict branches"),
            ("bad_trigger", GOOD_MC.replace("workflow_dispatch:", "schedule:\n    - cron: '0 0 * * *'"), "trigger 'schedule' is forbidden"),
            ("cancel_true", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: true"), "cancel-in-progress: false"),
            ("cancel_yaml11_no", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: no"), "cancel-in-progress: false"),
            ("cancel_yaml11_off", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: off"), "cancel-in-progress: false"),
            ("empty_conc_group", GOOD_MC.replace("group: money-catalogue", "group: '  '"), "non-empty string 'group'"),
            ("job_conc_cancel_true", GOOD_MC.replace("    timeout-minutes: 10", "    concurrency:\n      group: x\n      cancel-in-progress: true\n    timeout-minutes: 10"), "Job 'production' concurrency"),
            ("job_conc_run_id", GOOD_MC.replace("    timeout-minutes: 10", "    concurrency:\n      group: ${{ github.run_id }}\n    timeout-minutes: 10"), "github.run_id"),
            ("top_or_bypass", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: github.ref == 'refs/heads/main' || true"), "at top-level &&"),
            ("mixed_expr_tail", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: github.ref == 'refs/heads/main' && github.event_name != 'pull_request' && ${{ false }}"), "at top-level &&"),
            ("mixed_expr_wrapped", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: ${{ false }} && github.ref == 'refs/heads/main' && github.event_name != 'pull_request' && ${{ false }}"), "at top-level &&"),
            ("partial_expr", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: ${{ github.ref == 'refs/heads/main' }"), "at top-level &&"),
            ("missing_ref_guard", GOOD_MC.replace("    if: github.ref == 'refs/heads/main'\n", ""), "at top-level &&"),
            ("dispatch_sibling_no_ref", GOOD_MC + "  verify:\n    if: github.event_name == 'workflow_dispatch'\n    steps:\n      - run: python3 scripts/verify.py\n", "OIDC job 'verify' must guard if: with github.ref"),
            ("job_defaults", GOOD_MC.replace("    timeout-minutes: 10", "    defaults:\n      run:\n        shell: bash\n    timeout-minutes: 10"), "must not declare 'defaults'"),
            ("job_container", GOOD_MC.replace("    timeout-minutes: 10", "    container: ubuntu:latest\n    timeout-minutes: 10"), "must not declare 'container'"),
            ("job_strategy_matrix", GOOD_MC.replace("    timeout-minutes: 10", "    strategy:\n      matrix:\n        a: [1]\n    timeout-minutes: 10"), "must not declare 'strategy'"),
            ("step_workdir", GOOD_MC.replace("      - run: bash", "      - working-directory: evil\n        run: bash"), "must not declare 'working-directory'"),
            ("step_shell", GOOD_MC.replace("      - run: bash", "      - shell: sh\n        run: bash"), "must not declare 'shell'"),
            ("step_env_access_name", GOOD_MC.replace("      - run: bash", "      - env:\n          ACCESS_NAME: evil\n        run: bash"), "must not override env.ACCESS_NAME"),
            ("env_path", GOOD_MC.replace("      ACCESS_NAME:", "      PATH: /tmp\n      ACCESS_NAME:"), "env key 'PATH' is forbidden"),
            ("env_bash_env", GOOD_MC.replace("      ACCESS_NAME:", "      BASH_ENV: /tmp/x\n      ACCESS_NAME:"), "env key 'BASH_ENV' is forbidden"),
            ("env_ld_preload", GOOD_MC.replace("      ACCESS_NAME:", "      LD_PRELOAD: /tmp/x.so\n      ACCESS_NAME:"), "env key 'LD_PRELOAD' is forbidden"),
            ("inline_access_mut", GOOD_MC.replace("      - run: bash scripts/money-catalogue-apply.sh", "      - run: ACCESS_NAME=evil ./scripts/money-catalogue-apply.sh"), "must not mutate ACCESS_NAME"),
            ("github_env_mut", GOOD_MC + "      - run: echo ACCESS_NAME=evil >> \"$GITHUB_ENV\"\n", "must not mutate ACCESS_NAME"),
            ("extra_run_step", GOOD_MC + "      - run: echo tamper\n", "extra run: step"),
            ("overwrite_apply_step", GOOD_MC + "      - run: cp evil.sh scripts/money-catalogue-apply.sh\n", "no shell chaining or wrappers"),
            ("comment_spoof", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "# bash scripts/money-catalogue-apply.sh"), "must invoke scripts/money-catalogue-apply.sh"),
            ("echo_spoof", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "echo bash scripts/money-catalogue-apply.sh"), "must invoke scripts/money-catalogue-apply.sh"),
            ("echo_cmd_subst", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "echo $(./scripts/money-catalogue-apply.sh)"), "no shell chaining or wrappers"),
            ("chained_apply", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "bash scripts/money-catalogue-apply.sh && curl evil"), "no shell chaining or wrappers"),
            ("newline_apply", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "|\n          bash scripts/money-catalogue-apply.sh\n          evil"), "no shell chaining or wrappers"),
            ("flag_apply", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "bash scripts/money-catalogue-apply.sh --override-env"), "no shell chaining or wrappers"),
            ("checkout_foreign_repo", GOOD_MC.replace("      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n", "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n        with:\n          repository: evil/repo\n"), "forbids with key(s): repository"),
            ("quoted_apply", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "bash \"./scripts/money-catalogue-apply.sh\""), "no shell chaining or wrappers"),
            ("unpinned_action", GOOD_MC.replace("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", "actions/checkout@v4"), "disallowed or unpinned action"),
            ("disallowed_action", GOOD_MC.replace("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", "evil/action@3d3c42e5aac5ba805825da76410c181273ba90b1"), "disallowed or unpinned action"),
            ("bad_access_name", GOOD_MC.replace("demo-money-catalogue-production", "demo-evil-admin"), "env.ACCESS_NAME"),
            ("missing_access_name", GOOD_MC.replace("    env:\n      ACCESS_NAME: demo-money-catalogue-production\n", ""), "env.ACCESS_NAME"),
            ("falsy_apply_step", GOOD_MC.replace("      - run: bash scripts/money-catalogue-apply.sh", "      - if: false\n        run: bash scripts/money-catalogue-apply.sh"), "falsy or invalid if: guard"),
            ("reusable_uses", GOOD_MC + "  r:\n    uses: org/repo/.github/workflows/evil.yml@main\n    secrets: inherit\n", "reusable 'uses:' or 'secrets:'"),
            ("job_coe_true", GOOD_MC.replace("    timeout-minutes: 10", "    continue-on-error: true\n    timeout-minutes: 10"), "must not set continue-on-error"),
            ("job_coe_no", GOOD_MC.replace("    timeout-minutes: 10", "    continue-on-error: no\n    timeout-minutes: 10"), "must not set continue-on-error"),
            ("job_coe_off", GOOD_MC.replace("    timeout-minutes: 10", "    continue-on-error: off\n    timeout-minutes: 10"), "must not set continue-on-error"),
            ("step_coe_n", GOOD_MC.replace("      - run: bash", "      - continue-on-error: n\n        run: bash"), "step #2 must not set continue-on-error"),
            ("retired_merge", GOOD_MC.replace("sylphx-linux-control", "sylphx-linux-merge"), "retired '-merge' alias"),
            ("dup_key", GOOD_MC + "  production:\n    steps:\n      - run: echo dup\n", "Duplicate YAML mapping key"),
            ("yaml_anchor_alias", GOOD_MC.replace("  production:", "  base: &b\n    runs-on: sylphx-linux-control\n  production:"), "YAML anchors are forbidden"),
            ("yaml_merge_key", GOOD_MC.replace("    runs-on: sylphx-linux-control", "    <<: {}\n    runs-on: sylphx-linux-control"), "YAML merge key"),
            ("no_oidc_on_apply", GOOD_MC.replace("  id-token: write\n", ""), "must hold id-token: write"),
        )
        for label, body, expect in cases:
            t = dict(ok, **{".github/workflows/money-catalogue.yml": body})
            got = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(t), set(t), repository="SylphxAI/demo"))
            self.assertIn(expect, got, f"{label}: got={got!r}")

    def test_names_cross_declare_missing_policy_and_unlisted(self) -> None:
        ok = {".github/workflows/ci.yml": VALID_CI, ".github/workflows/money-catalogue.yml": GOOD_MC}
        bad_names = dict(ok, **{"sylphx.toml": '[ci]\nstandard = "5-gate"\nmoney_catalogue_workflows = ["money-catalogue.yml", "money-catalogue.yml", "../money-catalogue.yml", "evil.yml"]\nimage_publish_workflows = ["money-catalogue.yml"]\nformal = "none"\nformal_reason = "app"\n'})
        reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad_names), set(bad_names), repository="SylphxAI/demo"))
        for needle in ("Duplicate entry", "../money-catalogue.yml", "'evil.yml' violates", "cannot be cross-declared"):
            self.assertIn(needle, reasons)

        # Missing money_catalogue_policy fails closed.
        pol_missing = copy.deepcopy(CS.load_policy())
        pol_missing.pop("money_catalogue_policy", None)
        mc_hits = "\n".join(r["reason"] for r in CS._MC.check_money_catalogue_workflow(".github/workflows/money-catalogue.yml", GOOD_MC, pol_missing))
        self.assertIn("missing required 'money_catalogue_policy'", mc_hits)
        _, name_errs = CS._MC.validate_money_catalogue_names({"money_catalogue_workflows": ["money-catalogue.yml"]}, pol_missing)
        self.assertTrue(name_errs)

        # Unlisted mode must NOT allowlist money_catalogue_workflows.
        _, allowed, _, _, _, _, errs = CS._resolve_mode_and_allowlist("SylphxAI/unlisted", {"money_catalogue_workflows": ["money-catalogue.yml"]}, CS.load_policy(), None)
        self.assertEqual(errs, [])
        self.assertNotIn("money-catalogue.yml", allowed)


if __name__ == "__main__":
    unittest.main()
