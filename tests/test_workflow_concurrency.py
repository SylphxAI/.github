"""Unit tests for workflow_concurrency push deduplication and trunk-cancel ratchets."""
import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/actions/stack-conformance"))
import workflow_concurrency as wc

SPEC = importlib.util.spec_from_file_location("merge_lane", ROOT / "scripts/merge_lane.py")
ml = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ml)


def row(path, rule, reason, line=1):
    return {"path": path, "line": line, "rule": rule, "reason": reason}


class WorkflowConcurrencyTests(unittest.TestCase):
    def _debt(self, doc, path=".github/workflows/ci.yml"):
        debt = {}
        wc.collect_concurrency_debt(path, doc, ml, row, debt)
        return debt

    def test_blocks_github_sha_on_push(self):
        doc = {"on": {"push": {"branches": ["main"]}}, "concurrency": {"group": "arena-${{ github.sha }}", "cancel-in-progress": True}, "jobs": {"t": {"runs-on": "ubuntu-latest"}}}
        debt = self._debt(doc, ".github/workflows/arena.yml")
        self.assertIn((".github/workflows/arena.yml", wc.PER_RUN_PUSH_CONCURRENCY, "workflow"), debt)

    def test_blocks_fallback_run_id_on_push(self):
        doc = {"on": ["push", "pull_request"], "concurrency": {"group": "verify-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}"}, "jobs": {"t": {"runs-on": "ubuntu-latest"}}}
        debt = self._debt(doc)
        self.assertIn((".github/workflows/ci.yml", wc.PER_RUN_PUSH_CONCURRENCY, "workflow"), debt)

    def test_blocks_job_level_run_id_on_push(self):
        doc = {"on": "push", "jobs": {"pub": {"concurrency": "pub-${{ github.run_id }}", "runs-on": "ubuntu-latest"}}}
        debt = self._debt(doc)
        self.assertIn((".github/workflows/ci.yml", wc.PER_RUN_PUSH_CONCURRENCY, "job 'pub'"), debt)

    def test_allows_ref_keyed_push_concurrency(self):
        doc = {"on": {"push": {"branches": ["main"]}}, "concurrency": {"group": "verify-${{ github.ref }}", "cancel-in-progress": True}, "jobs": {"t": {"runs-on": "ubuntu-latest"}}}
        self.assertEqual(self._debt(doc), {})

    def test_allows_run_id_guarded_for_workflow_dispatch_only(self):
        doc = {"on": ["push", "workflow_dispatch"], "concurrency": {"group": "ci-${{ github.event_name == 'workflow_dispatch' && github.run_id || github.ref }}"}, "jobs": {"t": {"runs-on": "ubuntu-latest"}}}
        self.assertEqual(self._debt(doc), {})

    def test_allows_tags_only_push_and_non_push_events(self):
        tags_doc = {"on": {"push": {"tags": ["v*"]}}, "concurrency": {"group": "rel-${{ github.sha }}"}, "jobs": {"t": {"runs-on": "ubuntu-latest"}}}
        disp_doc = {"on": "workflow_dispatch", "concurrency": {"group": "manual-${{ github.run_id }}"}, "jobs": {"t": {"runs-on": "ubuntu-latest"}}}
        self.assertEqual(self._debt(tags_doc), {})
        self.assertEqual(self._debt(disp_doc), {})

    def test_preserves_trunk_cancel_ratchet(self):
        doc = {"on": {"push": {"branches": ["main"]}}, "concurrency": {"group": "release-${{ github.ref }}", "cancel-in-progress": True}, "jobs": {"release": {"runs-on": "ubuntu-latest"}}}
        debt = self._debt(doc, ".github/workflows/release.yml")
        self.assertIn((".github/workflows/release.yml", wc.TRUNK_CANCEL, "workflow"), debt)


if __name__ == "__main__":
    unittest.main()
