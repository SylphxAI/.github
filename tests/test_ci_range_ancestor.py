"""Cumulative CI coverage for replacement pushes and authenticated older bases."""
import json
import os
import unittest
from unittest import mock

from ci_range_fixture import RangeFixture


class RangeProofTest(RangeFixture, unittest.TestCase):
    def test_named_range_aggregate_covers_replaced_push(self) -> None:
        # The middle push touches src. The newest commit only changes README.
        with mock.patch.dict(os.environ, RANGE_AGGREGATE="ci-ok", GH_AGGREGATE="ci-ok"):
            outputs, base = self.run_in_repo("push", lambda b: {}, verified="base", replaced_push=True)
        self.assertEqual(outputs["base"], base)
        self.assertEqual(outputs["changed"], "2")
        self.assertEqual(json.loads(outputs["run"]), {"lint": True, "test": True, "e2e": False})

    def test_range_aggregate_never_falls_back_to_another_name_or_suite(self) -> None:
        for expected, seen, suite in [("verified", "ci-ok", "8"), ("ci-ok", "verified", "8"),
                                      ("ci-ok", "ci-ok", "9")]:
            with self.subTest(expected=expected, seen=seen, suite=suite), mock.patch.dict(
                os.environ, RANGE_AGGREGATE=expected, GH_AGGREGATE=seen, GH_SUITE=suite,
            ):
                outputs, _ = self.run_in_repo("push", lambda b: {}, verified="base")
                self.assertEqual(outputs["base"], "")
                self.assertTrue(all(json.loads(outputs["run"]).values()))

    def test_authenticated_candidate_beyond_walk_limit(self):
        with mock.patch.dict(os.environ, RANGE_AGGREGATE="ci-ok", GH_AGGREGATE="ci-ok"):
            outputs, base = self.run_in_repo("push", lambda b: {}, verified="base", lanes="",
                                             ancestor="base", replaced_push=True, gap=201)
        self.assertEqual((outputs["base"], outputs["changed"]), (base, "2"))
        self.assertEqual(len(self.reads), 3)
        self.assertTrue(all("/commits/" not in path for path in self.reads))

    def test_candidate_cannot_be_head_or_merged_side_parent(self):
        for ancestor in ("head", "side", "x", "0" * 40, "HEAD~1"):
            with self.subTest(ancestor=ancestor):
                outputs, _ = self.run_in_repo("push", lambda b: {}, verified=ancestor,
                                              lanes="", ancestor=ancestor)
                self.assertEqual(outputs["base"], "")
                self.assertEqual(self.reads, [])

    def test_no_proof_for_candidate_never_substitutes_another_base(self):
        for verified, suite in [("base", "15"), ("unavailable", "8"), ("0" * 40, "8")]:
            with self.subTest(verified=verified, suite=suite), mock.patch.dict(os.environ, GH_SUITE=suite):
                outputs, _ = self.run_in_repo("push", lambda b: {}, verified=verified,
                                              lanes="", ancestor="base")
                self.assertEqual(outputs["base"], "")
                self.assertTrue(all("/commits/" not in path for path in self.reads))

    def test_explicit_candidate_cannot_skip_lanes(self):
        outputs, _ = self.run_in_repo("push", lambda b: {}, verified="base", ancestor="base")
        self.assertEqual(outputs["base"], "")
        self.assertTrue(all(json.loads(outputs["run"]).values()))
        self.assertEqual(self.reads, [])

    def test_candidate_rejects_different_aggregate_and_failed_attempt(self):
        for name, result in [("unrelated", "success"), ("verified", "failure"), ("verified", "cancelled")]:
            with self.subTest(name=name, result=result), mock.patch.dict(
                os.environ, GH_AGGREGATE=name, GH_RESULT=result,
            ):
                outputs, _ = self.run_in_repo("push", lambda b: {}, verified="base",
                                              lanes="", ancestor="base")
                self.assertEqual(outputs["base"], "")
                self.assertTrue(all("/commits/" not in path for path in self.reads))
