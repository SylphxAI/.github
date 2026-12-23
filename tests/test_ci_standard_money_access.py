"""Gate 1 contracts for shared Money actions and Access refusals."""
import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree
from tests.test_ci_standard_money_catalogue import GOOD_MC, READ_SUFFIX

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


def findings(catalogue=CATALOGUE, refusal=REFUSAL, config=CONFIG, repository="SylphxAI/demo"):
    tree = {"sylphx.toml": config, ".github/workflows/ci.yml": VALID_CI}
    for key, text in (("money-catalogue", catalogue), ("money-access-refusal", refusal)):
        if text is not None:
            tree[f".github/workflows/{key}.yml"] = text
    return CS.full_tree_findings(_MemTree(tree), set(tree), repository=repository)


class MoneyAccessTests(unittest.TestCase):
    def test_repomap_exact_scopes(self):
        repo = "SylphxAI/repomap"
        scopes = "billing:read,billing:write"
        approval = scopes + ",billing:licence_keys.approve"

        def matrix(text):
            return (text.replace(approval, "${{ matrix.scopes }}")
                    .replace("            other_environment:", f"            scopes: {scopes}\n            other_environment:"))

        cat, refusal = matrix(CATALOGUE), matrix(REFUSAL)
        self.assertEqual(findings(cat, refusal, repository=repo), [])
        self.assertTrue(findings(cat, refusal))
        self.assertTrue(findings(repository=repo))
        for bad in (approval, "billing:read", scopes + ",billing:read", scopes + ",admin"):
            self.assertTrue(findings(cat.replace(scopes, bad, 1), refusal, repository=repo))
            self.assertTrue(findings(cat, refusal.replace(scopes, bad), repository=repo))

    def test_pixzy_master_is_repo_bound(self):
        repo = "SylphxAI/pixzy"
        cat, refusal = (text.replace("main", "master")
                        for text in (CATALOGUE, REFUSAL))
        self.assertEqual(findings(cat, refusal, repository=repo), [])
        self.assertTrue(findings(cat, refusal.replace("ubuntu-latest", "sylphx-linux-standard"), repository=repo))
        self.assertTrue(findings(cat, refusal))
        for bad in (refusal.replace("master", "main", 1), refusal.replace("master", "main"),
                    refusal.replace("EXPECTED_REF: refs/heads/master", "EXPECTED_REF: refs/heads/main"),
                    refusal.replace("uses: " + VERIFY, "run: python3 scripts/money-access-verify.py")):
            self.assertTrue(findings(cat, bad, repository=repo))

    def test_pixzy_wallet_jobs_match_refusal(self):
        refusal = REFUSAL.replace("main", "master")
        cat = CATALOGUE.split("  verify:")[0].replace("main", "master")
        cat = (cat.replace("  workflow_dispatch:", "  workflow_dispatch:\n    inputs:\n"
                           "      verify_only: {type: boolean, default: true}")
               .replace("group: money-catalogue", "group: money-catalogue" + READ_SUFFIX)
               .replace("master'", "master' && inputs.verify_only != true"))
        for stage, own, other in (("preview", "p", "q"), ("production", "q", "p")):
            cat += f"""  verify-{stage}:
    runs-on: sylphx-linux-standard
    if: github.ref == 'refs/heads/master' && github.event_name == 'workflow_dispatch' && inputs.verify_only == true
    env:
      ACCESS_NAME: demo-money-catalogue-{stage}
      EXPECTED_ENVIRONMENT: orgs/org_a/projects/prj_b/envs/env_{own}
      OTHER_ENVIRONMENT: orgs/org_a/projects/prj_b/envs/env_{other}
      EXPECTED_SCOPES: billing:read,billing:write,billing:licence_keys.approve
      EXPECTED_REF: refs/heads/master
      OTHER_REPOSITORY_DECLARATION: other-money-catalogue-preview
    steps:
      - run: python3 scripts/money-access-verify.py
"""
        repo = "SylphxAI/pixzy"
        self.assertEqual(findings(cat, refusal, repository=repo), [])
        for bad in (cat.replace("env_p", "env_z"), cat.replace("env_q", "env_z", 1),
                    cat.replace(",billing:licence_keys.approve", ""), cat.split("  verify-production:")[0]):
            self.assertTrue(findings(bad, refusal, repository=repo))

    def test_verify_only_lane(self):
        cat = (CATALOGUE.replace("  workflow_dispatch:", "  workflow_dispatch:\n    inputs:\n"
                                 "      verify_only: {type: boolean, default: true}")
               .replace("group: money-catalogue", "group: money-catalogue" + READ_SUFFIX)
               .replace(MAIN + "\n", MAIN + " && inputs.verify_only != true\n")
               .replace(MAIN + " && github.event_name", MAIN + " && inputs.verify_only == true && github.event_name"))
        self.assertEqual(findings(cat), [])
        for bad in (cat.replace("verify_only:", "Verify_Only:"), cat.replace(READ_SUFFIX, ""), cat.replace("'-read'", "''"), cat.replace("boolean", "string"),
                    cat.replace("!= true", "== true"), cat.replace("cancel-in-progress: false", "cancel-in-progress: true")):
            self.assertTrue(findings(bad))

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
