"""Exercise AMO opt-in through the complete workflow registry."""
import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree

PATH = ".github/workflows/amo-metadata.yml"
OPT_IN = 'amo_metadata_workflows = ["amo-metadata.yml"]'
# SylphxAI/karaoke@4ef23563441b .github/workflows/amo-metadata.yml
WORKFLOW = """\
name: Vozzy AMO metadata
on:
  workflow_dispatch:
    inputs:
      apply:
        description: Publish English metadata to AMO 3150041 (otherwise offline preview only)
        type: boolean
        required: true
        default: false
permissions:
  contents: read
concurrency: vozzy-amo-metadata
jobs:
  sync:
    if: github.ref == 'refs/heads/main'
    runs-on: sylphx-linux-standard
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1 # v7.1.0
        with:
          node-version: '22.23.5'
          package-manager-cache: false
      - run: node --test test/amo.test.js
      - run: node scripts/sync-amo.mjs --dry-run
      - if: inputs.apply
        run: node scripts/sync-amo.mjs --apply
        env:
          AMO_JWT_ISSUER: ${{ secrets.AMO_JWT_ISSUER }}
          AMO_JWT_SECRET: ${{ secrets.AMO_JWT_SECRET }}
"""


def findings(workflow=WORKFLOW, declaration=OPT_IN):
    tree = {
        ".github/workflows/ci.yml": VALID_CI,
        "sylphx.toml": '[ci]\nstandard = "5-gate"\nformal = "none"\nformal_reason = "app"\n' + declaration + "\n",
    }
    if workflow is not None:
        tree[PATH] = workflow
    return CS.full_tree_findings(_MemTree(tree), set(tree), repository="SylphxAI/karaoke")


class AmoMetadataTests(unittest.TestCase):
    def test_real_karaoke_workflow(self):
        self.assertEqual(findings(), [])
        self.assertEqual(findings(WORKFLOW.replace("inputs.apply", "inputs.apply == true").replace(
            "timeout-minutes: 5", "timeout-minutes: 1")), [])

    def test_explicit_single_file_only(self):
        self.assertEqual(findings(None, ""), [])
        self.assertEqual(findings(None, "amo_metadata_workflows = []"), [])
        self.assertTrue(findings(None))
        for declaration in (
            "", "amo_metadata_workflows = []", 'amo_metadata_workflows = "amo-metadata.yml"',
            OPT_IN.replace("amo-", "../amo-"), OPT_IN.replace("amo-", "other-"),
            OPT_IN.replace("]", ', "amo-metadata.yml"]'), OPT_IN + "\n" + OPT_IN.replace("amo_metadata", "indexnow"),
        ):
            with self.subTest(declaration=declaration):
                self.assertTrue(findings(declaration=declaration))

    def reject(self, mutations):
        for old, new in mutations:
            with self.subTest(old=old, new=new):
                self.assertIn(old, WORKFLOW)
                hits = findings(WORKFLOW.replace(old, new))
                self.assertTrue(any(hit["path"] == PATH and hit["rule"] == "ci-standard-no-adhoc-workflow"
                                    for hit in hits), hits)

    def test_dispatch_and_job_boundaries(self):
        self.reject([
            ("on:\n", "on:\n  push:\n"), ("workflow_dispatch:", "pull_request:"),
            ("required: true", "required: false"), ("type: boolean", "type: string"),
            ("default: false", "default: true"), ("default: false", "default: 0"),
            ("default: false", "default: 'false'"), ("default: false", "default: off"),
            ("default: false", "default: true\n        default: false"),
            ("contents: read", "contents: write"), ("contents: read", "contents: read\n  id-token: write"),
            ("concurrency: vozzy-amo-metadata", ""), ("vozzy-amo-metadata", "${{ github.ref }}"),
            ("jobs:", "jobs:\n  extra: {}"), ("refs/heads/main", "refs/heads/dev"),
            ("if: github.ref == 'refs/heads/main'", ""), ("main'", "main' || true"),
            ("sylphx-linux-standard", "ubuntu-latest"), ("timeout-minutes: 5", "timeout-minutes: 6"),
            ("timeout-minutes: 5", "timeout-minutes: true"), ("timeout-minutes: 5", "timeout-minutes: 0"),
            ("steps:", "permissions: write-all\n    steps:"),
        ])

    def test_pins_commands_and_secret_scope(self):
        leak = "env: {EXTRA: '${{ secrets.AMO_JWT_SECRET }}'}"
        self.reject([
            ("checkout@3d3c", "checkout@"), ("setup-node@949f", "setup-node@main #"),
            ("persist-credentials: false", "persist-credentials: true"),
            ("package-manager-cache: false", "package-manager-cache: true"),
            ("22.23.5", "latest"), ("node-version:", "cache: npm\n          node-version:"),
            ("jobs:", leak + "\njobs:"), ("steps:", leak + "\n    steps:"),
            ("- run: node --test", "- " + leak + "\n        run: node --test"),
            ("secrets.AMO_JWT_SECRET", "secrets.OTHER"), ("AMO_JWT_ISSUER:", "OTHER:"),
            ("- run: node --test", "- run: echo extra\n      - run: node --test"),
            ("node --test test/amo.test.js", "echo test"), ("--dry-run", "--apply"),
            ("--apply", "--apply && echo extra"), ("inputs.apply", "always()"),
            ("inputs.apply", "inputs.apply || true"), ("if: inputs.apply\n        ", ""),
        ])
