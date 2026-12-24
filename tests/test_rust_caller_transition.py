"""Only a reviewed, same-site Rust caller transition is eligible."""
import unittest
import test_workflow_contract as fixture
from test_workflow_contract import contract


class RustTransitionTest(unittest.TestCase):
    setUp = fixture.EnterprisePinTest.setUp
    git = fixture.EnterprisePinTest.git
    write = fixture.EnterprisePinTest.write
    commit = fixture.EnterprisePinTest.commit
    scan = fixture.EnterprisePinTest.scan
    sha = fixture.EnterprisePinTest.sha

    def test_existing_rust_cli_caller_can_freeze_only_at_reviewed_pin(self):
        def caller(target, job="check", file="sylphx-check.yml"):
            self.write(f"on: workflow_dispatch\njobs:\n  {job}:\n    uses: {target}\n",
                       ".github/workflows/" + file)

        caller(contract.RUST_CHECK + "main")
        base = self.commit()
        caller(contract.RUST_CHECK_PIN)
        self.assertEqual(self.scan(base), [])
        self.assertEqual(len(self.scan()), 1)
        caller(contract.RUST_CHECK + self.sha)
        self.assertEqual(len(self.scan(base)), 1)
        caller(contract.RUST_CHECK_PIN, job="other")
        self.assertEqual(len(self.scan(base)), 1)
        caller(contract.RUST_CHECK_PIN, file="other.yml")
        self.assertEqual(len(self.scan(base)), 2)
