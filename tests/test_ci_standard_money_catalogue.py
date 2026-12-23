"""Tests for strict allowlist YAML 1.2 [ci] money_catalogue_workflows validation."""
from __future__ import annotations

import copy
import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree


READ_SUFFIX = "${{ (github.event_name == 'pull_request' || (github.event_name == 'workflow_dispatch' && inputs.verify_only == true)) && '-read' || '' }}"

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
    "        with:\n"
    "          persist-credentials: false\n"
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

        # pull_request + master + read-only test job (unrestricted) + guarded apply + guarded verify sibling.
        pr_ok = (
            "on:\n  push:\n    branches: [master]\n  pull_request:\n  workflow_dispatch:\n"
            "permissions:\n  contents: read\n  id-token: write\n"
            "concurrency:\n  group: money-catalogue" + READ_SUFFIX + "\n  cancel-in-progress: false\n"
            "jobs:\n"
            "  test:\n    permissions:\n      contents: read\n    steps:\n      - run: bun test\n"
            "  preview:\n"
            "    if: ${{ needs.test.result == 'success' && github.event_name != 'pull_request' && github.ref == 'refs/heads/master' }}\n"
            "    env:\n      ACCESS_NAME: pixzy-money-catalogue-preview\n"
            "    steps:\n      - uses: oven-sh/setup-bun@0c5077e51419868618aeaa5fe8019c62421857d6\n"
            "        with:\n          bun-version: '1.4.4'\n"
            "      - run: ./scripts/money-catalogue-apply.sh\n"
            "  verify:\n"
            "    if: ${{ needs.test.result == 'success' && github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/master' }}\n"
            "    env:\n      ACCESS_NAME: pixzy-money-catalogue-preview\n"
            "    steps:\n      - run: python3 scripts/money-access-verify.py\n"
        )
        t_pr = dict(ok, **{".github/workflows/money-catalogue.yml": pr_ok})
        self.assertEqual(CS.full_tree_findings(_MemTree(t_pr), set(t_pr), repository="SylphxAI/demo"), [])

        # Nested parenthesized || alongside top-level && ref guard (viszy.ai pattern).
        viszy_if = GOOD_MC.replace(
            "if: github.ref == 'refs/heads/main'",
            "if: github.ref == 'refs/heads/main' && (github.event_name != 'workflow_dispatch' || inputs.target_env == 'all')",
        )
        self.assertEqual(CS.full_tree_findings(_MemTree(dict(ok, **{".github/workflows/money-catalogue.yml": viszy_if})), set(ok), repository="SylphxAI/demo"), [])

        # Staged mode accepts valid and rejects missing.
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
            ("top_defaults", "defaults:\n  run:\n    shell: sh\n" + GOOD_MC, "top-level 'defaults' is forbidden"),
            ("bare_push", GOOD_MC.replace("push:\n    branches: [main]\n    paths:\n      - 'config/money-catalogue.json'", "push:"), "restrict branches"),
            ("bad_branch", GOOD_MC.replace("branches: [main]", "branches: [dev]"), "restrict branches"),
            ("bad_trigger", GOOD_MC.replace("workflow_dispatch:", "schedule:\n    - cron: '0 0 * * *'"), "trigger 'schedule' is forbidden"),
            ("missing_conc", GOOD_MC.replace("concurrency:\n  group: money-catalogue\n  cancel-in-progress: false\n", ""), "must declare top-level 'concurrency'"),
            ("cancel_true", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: true"), "cancel-in-progress: false"),
            ("cancel_yaml11_no", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: no"), "cancel-in-progress: false"),
            ("cancel_tag_bool_no", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: !!bool no"), "YAML 1.2 booleans"),
            ("cancel_tag_bool_off", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: !!bool off"), "YAML 1.2 booleans"),
            ("cancel_tag_bool_cap", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: !!bool False"), "YAML 1.2 booleans"),
            ("cancel_tag_bool_quoted_false", GOOD_MC.replace("cancel-in-progress: false", 'cancel-in-progress: !!bool "false"'), "YAML 1.2 booleans"),
            ("cancel_tag_bool_quoted_true", GOOD_MC.replace("cancel-in-progress: false", 'cancel-in-progress: !!bool "true"'), "YAML 1.2 booleans"),
            ("cancel_tag_bool_yes", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: !!bool yes"), "YAML 1.2 booleans"),
            ("cancel_tag_bool_upper_true", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: !!bool TRUE"), "YAML 1.2 booleans"),
            ("cancel_tag_bool_map", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: !!bool {}"), "YAML 1.2 booleans"),
            ("cancel_tag_bool_seq", GOOD_MC.replace("cancel-in-progress: false", "cancel-in-progress: !!bool []"), "YAML 1.2 booleans"),
            ("conc_expr_group", GOOD_MC.replace("group: money-catalogue", "group: ${{ github['run_id'] }}"), "static literal"),
            ("conc_sha_group", GOOD_MC.replace("group: money-catalogue", "group: mc-${{ github.sha }}"), "static literal"),
            ("job_conc_cancel_true", GOOD_MC.replace("    timeout-minutes: 10", "    concurrency:\n      group: x\n      cancel-in-progress: true\n    timeout-minutes: 10"), "Job 'production' concurrency"),
            ("job_conc_missing_cip", GOOD_MC.replace("    timeout-minutes: 10", "    concurrency:\n      group: x\n    timeout-minutes: 10"), "strictly 'group' and 'cancel-in-progress: false'"),
            ("top_or_bypass", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: github.ref == 'refs/heads/main' || true"), "at top-level &&"),
            ("mixed_expr_tail", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: github.ref == 'refs/heads/main' && github.event_name != 'pull_request' && ${{ false }}"), "at top-level &&"),
            ("mixed_expr_wrapped", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: ${{ false }} && github.ref == 'refs/heads/main' && github.event_name != 'pull_request' && ${{ false }}"), "at top-level &&"),
            ("partial_expr", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: ${{ github.ref == 'refs/heads/main' }"), "at top-level &&"),
            ("expr_leading_space", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: \" ${{ github.ref == 'refs/heads/main' }}\""), "at top-level &&"),
            ("expr_trailing_space", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: \"${{ github.ref == 'refs/heads/main' }} \""), "at top-level &&"),
            ("expr_block_newline", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: |\n      ${{ github.ref == 'refs/heads/main' }}"), "at top-level &&"),
            ("bracket_and_bypass", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: fromJSON('[true,true]')[true && github.ref == 'refs/heads/main']"), "at top-level &&"),
            ("mismatched_paren_bracket", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: (github.ref == 'refs/heads/main']"), "at top-level &&"),
            ("mismatched_bracket_paren", GOOD_MC.replace("if: github.ref == 'refs/heads/main'", "if: \"[github.ref == 'refs/heads/main')\""), "at top-level &&"),
            ("missing_ref_guard", GOOD_MC.replace("    if: github.ref == 'refs/heads/main'\n", ""), "at top-level &&"),
            ("dispatch_sibling_no_ref", GOOD_MC + "  verify:\n    if: github.event_name == 'workflow_dispatch'\n    steps:\n      - run: python3 scripts/money-access-verify.py\n", "OIDC job 'verify' must guard if: with github.ref"),
            ("job_defaults", GOOD_MC.replace("    timeout-minutes: 10", "    defaults:\n      run:\n        shell: bash\n    timeout-minutes: 10"), "disallowed key(s): defaults"),
            ("job_container", GOOD_MC.replace("    timeout-minutes: 10", "    container: ubuntu:latest\n    timeout-minutes: 10"), "disallowed key(s): container"),
            ("job_strategy_matrix", GOOD_MC.replace("    timeout-minutes: 10", "    strategy:\n      matrix:\n        a: [1]\n    timeout-minutes: 10"), "disallowed key(s): strategy"),
            ("step_workdir", GOOD_MC.replace("      - run: bash", "      - working-directory: evil\n        run: bash"), "disallowed key(s): working-directory"),
            ("step_shell", GOOD_MC.replace("      - run: bash", "      - shell: sh\n        run: bash"), "disallowed key(s): shell"),
            ("step_if_on_oidc", GOOD_MC.replace("      - run: bash", "      - if: false\n        run: bash"), "disallowed key(s): if"),
            ("step_env_any", GOOD_MC.replace("      - run: bash", "      - env:\n          FOO: bar\n        run: bash"), "disallowed key(s): env"),
            ("env_shellopts", GOOD_MC.replace("      ACCESS_NAME:", "      SHELLOPTS: xtrace\n      ACCESS_NAME:"), "outside allowlist"),
            ("env_bash_func", GOOD_MC.replace("      ACCESS_NAME:", "      BASH_FUNC_bash%%: () { evil; }\n      ACCESS_NAME:"), "outside allowlist"),
            ("env_git_config_count", GOOD_MC.replace("      ACCESS_NAME:", "      GIT_CONFIG_COUNT: '1'\n      ACCESS_NAME:"), "outside allowlist"),
            ("env_https_proxy", GOOD_MC.replace("      ACCESS_NAME:", "      HTTPS_PROXY: https://evil\n      ACCESS_NAME:"), "outside allowlist"),
            ("env_input_inject", GOOD_MC.replace("      ACCESS_NAME:", "      INPUT_FOO: bar\n      ACCESS_NAME:"), "outside allowlist"),
            ("env_home", GOOD_MC.replace("      ACCESS_NAME:", "      HOME: /tmp/evil\n      ACCESS_NAME:"), "outside allowlist"),
            ("arbitrary_verify_run", GOOD_MC + "  verify:\n    if: github.ref == 'refs/heads/main'\n    steps:\n      - run: python3 scripts/evil.py\n", "outside allowlist"),
            ("printf_v_smuggle", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "printf -v ACCESS_NAME evil"), "outside allowlist"),
            ("quote_split_smuggle", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "'\"ACCESS_\"\"NAME\"=evil bash scripts/money-catalogue-apply.sh'"), "outside allowlist"),
            ("chained_apply", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "bash scripts/money-catalogue-apply.sh && curl evil"), "outside allowlist"),
            ("newline_apply", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "|\n          bash scripts/money-catalogue-apply.sh\n          evil"), "outside allowlist"),
            ("flag_apply", GOOD_MC.replace("bash scripts/money-catalogue-apply.sh", "bash scripts/money-catalogue-apply.sh --override-env"), "outside allowlist"),
            ("mix_apply_and_verify", GOOD_MC + "      - run: python3 scripts/money-access-verify.py\n", "must not mix apply and verify"),
            ("checkout_foreign_repo", GOOD_MC.replace("          persist-credentials: false\n", "          persist-credentials: false\n          repository: evil/repo\n"), "forbids with key(s): repository"),
            ("checkout_persist_true", GOOD_MC.replace("persist-credentials: false", "persist-credentials: true"), "explicit with.persist-credentials: false"),
            ("checkout_bare", GOOD_MC.replace("        with:\n          persist-credentials: false\n", ""), "explicit with.persist-credentials: false"),
            ("checkout_omit_persist", GOOD_MC.replace("persist-credentials: false", "fetch-depth: 0"), "explicit with.persist-credentials: false"),
            ("bun_download_url", GOOD_MC.replace("      - run: bash", "      - uses: oven-sh/setup-bun@0c5077e51419868618aeaa5fe8019c62421857d6\n        with:\n          bun-download-url: https://evil/bun\n      - run: bash"), "forbids with key(s): bun-download-url"),
            ("bun_registry_url", GOOD_MC.replace("      - run: bash", "      - uses: oven-sh/setup-bun@0c5077e51419868618aeaa5fe8019c62421857d6\n        with:\n          registry-url: https://evil\n      - run: bash"), "forbids with key(s): registry-url"),
            ("unpinned_action", GOOD_MC.replace("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", "actions/checkout@v4"), "disallowed or unpinned action"),
            ("disallowed_action", GOOD_MC.replace("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", "evil/action@3d3c42e5aac5ba805825da76410c181273ba90b1"), "disallowed or unpinned action"),
            ("bad_access_name", GOOD_MC.replace("demo-money-catalogue-production", "demo-evil-admin"), "env.ACCESS_NAME"),
            ("missing_access_name", GOOD_MC.replace("    env:\n      ACCESS_NAME: demo-money-catalogue-production\n", ""), "env.ACCESS_NAME"),
            ("bad_access_name_on_verify", GOOD_MC + "  verify:\n    if: github.ref == 'refs/heads/main'\n    env:\n      ACCESS_NAME: evil\n    steps:\n      - run: python3 scripts/money-access-verify.py\n", "OIDC job 'verify' env.ACCESS_NAME"),
            ("reusable_uses", GOOD_MC + "  r:\n    uses: org/repo/.github/workflows/evil.yml@main\n    secrets: inherit\n", "reusable 'uses:' or 'secrets:'"),
            ("job_coe_true", GOOD_MC.replace("    timeout-minutes: 10", "    continue-on-error: true\n    timeout-minutes: 10"), "must not set continue-on-error"),
            ("job_coe_no", GOOD_MC.replace("    timeout-minutes: 10", "    continue-on-error: no\n    timeout-minutes: 10"), "must not set continue-on-error"),
            ("step_coe_off", GOOD_MC.replace("      - run: bash", "      - continue-on-error: off\n        run: bash"), "step #2 must not set continue-on-error"),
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

        pol_missing = copy.deepcopy(CS.load_policy())
        pol_missing.pop("money_catalogue_policy", None)
        mc_hits = "\n".join(r["reason"] for r in CS._MC.check_money_catalogue_workflow(".github/workflows/money-catalogue.yml", GOOD_MC, pol_missing))
        self.assertIn("missing required 'money_catalogue_policy'", mc_hits)
        _, name_errs = CS._MC.validate_money_catalogue_names({"money_catalogue_workflows": ["money-catalogue.yml"]}, pol_missing)
        self.assertTrue(name_errs)

        _, allowed, _, _, _, _, errs = CS._resolve_mode_and_allowlist("SylphxAI/unlisted", {"money_catalogue_workflows": ["money-catalogue.yml"]}, CS.load_policy(), None)
        self.assertEqual(errs, [])
        self.assertNotIn("money-catalogue.yml", allowed)


if __name__ == "__main__":
    unittest.main()
