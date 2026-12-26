"""Exercise R3 across the action, the stack ratchet and the fleet audit."""
import hashlib
import unittest
from unittest.mock import patch

from test_audit_optimistic_merge import conformant, run_rows
from test_delivery_ratchets import R
from test_workflow_contract import contract
import trunk_verify

REPO = 'EpiowAI/epiow'
PATH = '.github/workflows/verify.yml'
PUSH = "${{ github.event_name == 'push' }}"
# Synthetic substitute for the private job bodies; no private workflow in CI.
VERIFY = """name: Verify
on:
  push:
    branches: [main]
  workflow_dispatch:
concurrency:
  group: verify-${{ github.event_name == 'push' && github.ref || format('dispatch-{0}', github.ref) }}
  cancel-in-progress: ${{ github.event_name == 'push' }}
permissions:
  contents: read
  actions: read
  checks: read
jobs:
  plan:
    runs-on: sylphx-linux-control
    timeout-minutes: 10
    outputs:
      run: ${{ steps.range.outputs.run }}
    steps:
      - uses: actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09
      - id: range
        uses: SylphxAI/.github/.github/actions/ci-range@main
        with:
          lanes: 'rust: crates/*'
  test:
    needs: plan
    if: fromJSON(needs.plan.outputs.run).rust
    runs-on: sylphx-linux-standard
    timeout-minutes: 10
    steps:
      - run: echo test
  verified:
    needs: [plan, test]
    if: always() && !cancelled()
    runs-on: sylphx-linux-control
    timeout-minutes: 5
    steps:
      - uses: SylphxAI/.github/.github/actions/ci-ok@main
        with:
          needs: ${{ toJSON(needs) }}
          required: plan
"""


class SupersedableVerifyTest(unittest.TestCase):
    def check_policy(self, text, allowed):
        lint = contract.scan_workflow(PATH, text, repository=REPO)
        self.assertEqual(any('cancels active main' in f.problem for f in lint), not allowed)
        debt = R.workflow_debt({PATH: text}, repository=REPO)
        self.assertEqual(any(k[1] == R.TRUNK_CANCEL for k in debt), not allowed)
        facts = conformant('EpiowAI', 'epiow')
        facts['files']['verify.yml'] = text
        self.assertEqual(run_rows(facts)['R3']['status'], 'PASS' if allowed else 'FAIL')

    def test_unreviewed_even_with_ci_range_and_verified(self):
        self.check_policy(VERIFY, False)
        self.check_policy(VERIFY.replace(PUSH, 'false'), True)

    def test_exact_cutover_profiles(self):
        # Normalized private Verify bodies, not the synthetic fixtures below.
        self.assertEqual(trunk_verify.CUMULATIVE_VERIFY_DIGESTS, {
            '8b75865a729ebfb444146d0af62a018add0c9fa2e8db218d767da69370c1e1a2',
            '71c696a4f520f9128efa15706e9d970d633cde05288598cafb2a3824b5e79fde',
            '3fc426467d1ef0850745c2a7b5041fd706d4de14028ff2b2ba4c3cb9ed23d16e',
            '412282caa9fd2b7e258469fae4f1d2a327a2519f57db1f32c7462be813938d23',
        })

    def test_reviewed_push_only_and_drift(self):
        # Stack loads the policy by file path rather than package import.
        bodies = (VERIFY, VERIFY.replace('ci-ok@main', 'needs-pass@main'))
        digests = frozenset(hashlib.sha256(body.encode()).hexdigest() for body in bodies)
        with patch.object(trunk_verify, 'CUMULATIVE_VERIFY_DIGESTS', digests), \
             patch.object(R.trunk, 'CUMULATIVE_VERIFY_DIGESTS', digests):
            for body in bodies:
                self.check_policy(body, True)
                self.check_policy(body.replace('echo test', 'make deploy'), False)
            self.check_policy(VERIFY.replace('on:\n', '# Updated introduction\non:\n'), True)
            for old, new in [('ci-range@main', 'other@main'), ('contents: read', 'contents: write'),
                             ('ci-ok@main', 'ci-ok@other'), ('Verify', 'Publish'), ('[plan, test]', '[plan]'),
                             ('dispatch-{0}', '{0}'), (PUSH, 'true'), (PUSH, '${{ inputs.cancel }}')]:
                with self.subTest(change=new):
                    self.check_policy(VERIFY.replace(old, new), False)
            for repo, path in [('', PATH), ('EpiowAI/other', PATH), (REPO, '.github/workflows/ci.yml')]:
                lint = contract.scan_workflow(path, VERIFY, repository=repo)
                self.assertTrue(any('cancels active main' in f.problem for f in lint))
