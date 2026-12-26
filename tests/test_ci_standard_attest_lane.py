"""Tests for reusable image-attest-lane.yml caller validation."""
from __future__ import annotations

import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree


class ImageAttestLaneWorkflowTests(unittest.TestCase):
    def test_reusable_image_attest_lane_allowlist_and_anti_smuggling(self) -> None:
        good_attest_lane = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/vcs-bench-tools.yml": (
                "name: Publish bench tools\n"
                "on: [workflow_dispatch]\n"
                "permissions: {}\n"
                "jobs:\n"
                "  image:\n"
                "    if: github.ref == 'refs/heads/main' && github.ref_protected\n"
                "    uses: SylphxAI/.github/.github/workflows/image-lane.yml@c901a140ff4927894d80b18c53efa841aec94d67\n"
                "    permissions:\n      contents: read\n      actions: read\n      packages: read\n      id-token: write\n"
                "  attest:\n"
                "    needs: [image]\n"
                "    uses: SylphxAI/.github/.github/workflows/image-attest-lane.yml@c901a140ff4927894d80b18c53efa841aec94d67\n"
                "    permissions:\n      contents: read\n      attestations: write\n      id-token: write\n"
                "    with:\n      image: registry.sylphx.com/sylphx/vcs-bench-tools\n      digest: ${{ needs.image.outputs.digest }}\n"
                "      verify-receipt: ${{ needs.image.outputs.verify_receipt }}\n"
                "      predicate-type: https://sylphx.com/attestations/vcs-bench-tools/v1\n"
            ),
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nimage_publish_workflows = ["vcs-bench-tools.yml"]\nformal = "none"\nformal_reason = "test"\n',
        }
        self.assertEqual(CS.full_tree_findings(_MemTree(good_attest_lane), set(good_attest_lane), repository="SylphxAI/infra"), [])

        path = ".github/workflows/vcs-bench-tools.yml"
        floating = dict(good_attest_lane)
        floating[path] = floating[path].replace("c901a140ff4927894d80b18c53efa841aec94d67", "main")
        self.assertTrue(CS.full_tree_findings(_MemTree(floating), set(floating), repository="SylphxAI/infra"))

        bad_attest_lane = {
            ".github/workflows/ci.yml": VALID_CI,
            ".github/workflows/vcs-bench-tools.yml": (
                "on: [workflow_dispatch]\n"
                "permissions: {}\n"
                "jobs:\n"
                "  image:\n"
                "    uses: SylphxAI/.github/.github/workflows/image-lane.yml@main\n"
                "  attest:\n"
                "    if: ${{ false }}\n"
                "    env:\n      BAD: 1\n"
                "    secrets: inherit\n"
                "    uses: SylphxAI/.github/.github/workflows/image-attest-lane.yml@3bbd7afab21f454b3646cc7f1d8b8e637e146273\n"
                "    permissions:\n      attestations: write\n      contents: write\n"
                "    steps:\n      - run: echo sneaky\n"
            ),
            "sylphx.toml": '[ci]\nstandard = "5-gate"\nimage_publish_workflows = ["vcs-bench-tools.yml"]\nformal = "none"\nformal_reason = "test"\n',
        }
        al_reasons = "\n".join(r["reason"] for r in CS.full_tree_findings(_MemTree(bad_attest_lane), set(bad_attest_lane), repository="SylphxAI/infra"))
        for needle in (
            "Attestation lane job 'attest' has disallowed key(s): env, secrets, steps.",
            "Attestation lane job 'attest' has disallowed if:",
            "Attestation lane job 'attest' permissions must be a subset",
            "must depend on an image-lane.yml caller job",
        ):
            self.assertIn(needle, al_reasons)
