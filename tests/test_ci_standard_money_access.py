"""Gate 1 contracts for shared Money actions and Access refusals."""
import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree
from tests.test_ci_standard_money_catalogue import GOOD_MC

PIN = "8a12a51cba9de9703f9b328256d6dbd94dcc1217"
BASE = "SylphxAI/.github/.github/actions/"
APPLY = BASE + "money-catalogue-apply@" + PIN
VERIFY = BASE + "money-access-verify@" + PIN
MAIN = "github.ref == 'refs/heads/main'"
CONFIG = '''[ci]
standard = "5-gate"
formal = "none"
formal_reason = "app"
money_catalogue_workflows = ["money-catalogue.yml"]
money_access_refusal_workflows = ["money-access-refusal.yml"]
'''
REFUSAL = """on: {workflow_dispatch: null}
permissions: {}
jobs:
  verify:
    if: github.ref == 'refs/heads/main' && github.event_name == 'workflow_dispatch'
    runs-on: ubuntu-latest
    permissions: {id-token: write}
    strategy:
      fail-fast: false
      matrix:
        include:
          - declaration: demo-money-catalogue-preview
            environment: orgs/org_a/projects/prj_b/envs/env_p
            other_environment: orgs/org_a/projects/prj_b/envs/env_q
          - declaration: demo-money-catalogue-production
            environment: orgs/org_a/projects/prj_b/envs/env_q
            other_environment: orgs/org_a/projects/prj_b/envs/env_p
    env:
      EXPECT_REFUSAL: 'true'
      ACCESS_NAME: ${{ matrix.declaration }}
      EXPECTED_ENVIRONMENT: ${{ matrix.environment }}
      OTHER_ENVIRONMENT: ${{ matrix.other_environment }}
      EXPECTED_SCOPES: billing:read,billing:write,billing:licence_keys.approve
      EXPECTED_REF: refs/heads/main
      OTHER_REPOSITORY_DECLARATION: other-money-catalogue-preview
    steps:
      - uses: """ + VERIFY + "\n"
SHARED = GOOD_MC.replace("run: bash scripts/money-catalogue-apply.sh", "uses: " + APPLY)
PRODUCTION = SHARED.split("jobs:\n")[1]
CATALOGUE = (SHARED + PRODUCTION.replace("production", "preview")
             + REFUSAL.split("jobs:\n")[1].replace("      EXPECT_REFUSAL: 'true'\n", ""))


def findings(catalogue=CATALOGUE, refusal=REFUSAL, config=CONFIG):
    tree = {"sylphx.toml": config, ".github/workflows/ci.yml": VALID_CI}
    for key, text in (("money-catalogue", catalogue), ("money-access-refusal", refusal)):
        if text is not None:
            tree[f".github/workflows/{key}.yml"] = text
    return CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/demo")


class MoneyAccessTests(unittest.TestCase):
    def test_private_refusal_uses_small_not_retired_control(self):
        self.assertEqual(findings(refusal=REFUSAL.replace("ubuntu-latest", "sylphx-linux-small")), [])
        self.assertTrue(findings(refusal=REFUSAL.replace("ubuntu-latest", "sylphx-linux-control")))

    def test_paired_and_independent_opt_in(self):
        self.assertEqual(findings(), [])
        catalogue_only = CONFIG.split("money_access_refusal")[0]
        self.assertEqual(findings(SHARED, None, catalogue_only), [])
        self.assertEqual(findings(None, REFUSAL, CONFIG.replace('money_catalogue_workflows = ["money-catalogue.yml"]', '')), [])
        self.assertTrue(findings(config=catalogue_only))
        self.assertTrue(findings(refusal=None))
        for name in ("../money-access-refusal.yml", "other.yml", 'money-access-refusal.yml", "money-access-refusal.yml', 'money-catalogue.yml'):
            self.assertTrue(findings(config=CONFIG.replace("money-access-refusal.yml", name)))

    def test_refusal_only_accepts_guarded_verify(self):
        for old, new in (
            ("workflow_dispatch: null", "push: null"),
            ("workflow_dispatch: null", "workflow_dispatch: null, pull_request: null"),
            (MAIN, "true"), (MAIN, MAIN + " || true"), (MAIN, MAIN.replace('main', 'master')),
            ("      EXPECT_REFUSAL: 'true'\n", ""), ("'true'", "'false'"),
            (VERIFY, APPLY), (VERIFY, VERIFY + "\n        with: {test-only: 'true'}"),
            (VERIFY, VERIFY + "\n      - run: echo unsafe"), (PIN, "main"), (BASE, "fork/"),
            ("matrix.environment", "matrix.other_environment"), ("env_p", "env_q"),
            ("other-money", "demo-money"), ("fail-fast: false", "fail-fast: 0"),
            ("permissions: {}", "permissions: write-all"), ("steps:", "steps: []\n    steps:"),
        ):
            with self.subTest(old=old, new=new):
                self.assertTrue(findings(refusal=REFUSAL.replace(old, new)))

    def test_bindings_are_shared_not_just_internally_consistent(self):
        for old, new in (("demo-money", "different-money"), ("env_p", "env_z"), ("other-money", "third-money")):
            with self.subTest(old=old):
                hits = findings(refusal=REFUSAL.replace(old, new))
                self.assertIn("bindings must match", str(hits))

    def test_protected_shared_apply_is_not_an_offline_test(self):
        for old, new in (
            (APPLY, VERIFY), (APPLY, APPLY + "\n        with: {test-only: 'true'}"),
            (APPLY, APPLY + "\n      - uses: " + VERIFY), (BASE, "fork/"),
            (PIN, "v1"), (PIN, PIN[:-1]), (MAIN, "true"), ("id-token: write", "contents: read"),
            ("demo-money-catalogue-production", "demo-money-catalogue-preview"),
            ("env_p", "env_q"), (VERIFY, VERIFY.replace(PIN, "main")),
        ):
            with self.subTest(old=old, new=new):
                self.assertTrue(findings(catalogue=CATALOGUE.replace(old, new, 1)))
