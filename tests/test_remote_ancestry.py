"""Remote red-main walks use exact first-parent links within unordered commit pages."""
import unittest
from unittest.mock import patch

from tests.test_post_main_proof import Forge, REPO, proof

HEAD, MAIN, SIDE, ROOT = (c * 40 for c in "abcd")


def row(sha, *parents):
    return {"sha": sha, "parents": [{"sha": parent} for parent in parents]}


class RemoteAncestryTest(unittest.TestCase):
    def test_walk_ignores_side_branch_and_resumes_at_first_missing_parent(self):
        first = [row(SIDE, ROOT), row(HEAD, MAIN, SIDE), row(ROOT)]
        second = [row(MAIN, ROOT), row(ROOT)]
        with patch.object(proof, "api", side_effect=[first, second]) as read:
            self.assertEqual(list(proof.remote_ancestors(REPO, HEAD)), [MAIN, ROOT])
        self.assertEqual([call.args[0].split("&")[0] for call in read.call_args_list],
                         [f"repos/{REPO}/commits?sha={sha}" for sha in (HEAD, MAIN)])

    def test_bad_chain_is_unavailable_instead_of_an_older_base(self):
        for page in (
            [], [row(SIDE)], [row(HEAD), row(HEAD, MAIN)], [row(HEAD, HEAD)],
            [row(HEAD, MAIN), row(MAIN, HEAD)], [row(HEAD, "bad")],
            [{"sha": HEAD}], [{"sha": HEAD, "parents": None}], {"sha": HEAD},
        ):
            with self.subTest(page=page), patch.object(proof, "api", return_value=page):
                with self.assertRaises(ValueError):
                    list(proof.remote_ancestors(REPO, HEAD))

    def test_long_red_trunk_batches_only_the_immutable_parent_graph(self):
        depth = proof.REMOTE_WALK_LIMIT
        forge = Forge(verdicts={depth: "success"})
        with patch.object(proof, "api", side_effect=forge):
            base = proof.last_verified(REPO, "main", "verify.yml", forge.commits[0], remote=True)
        self.assertEqual(base, forge.commits[depth])
        self.assertEqual(sum("/commits?" in path for path in forge.reads), 5)
        self.assertEqual(sum("/check-runs?" in path for path in forge.reads), depth)
        self.assertEqual(sum("/actions/workflows/" in path for path in forge.reads), 1)
        self.assertEqual(sum("/jobs?" in path for path in forge.reads), 1)
        self.assertEqual(sum("/check-runs/" in path for path in forge.reads), 1)
