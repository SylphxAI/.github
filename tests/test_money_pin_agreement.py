"""Exact Money workflows from SylphxAI/lockdocs#334 at a513c9b0af4914f91d1b21f777717971c791fd9f."""
from pathlib import Path
import unittest

from tests.test_ci_standard import CS, VALID_CI, _MemTree
from tests.test_ci_standard_money_access import CONFIG
from tests.test_ci_standard_money_catalogue import READ_SUFFIX
from tests.test_workflow_contract import contract

FIXTURE = Path(__file__).parent / "fixtures/lockdocs-334"
PIN = "@bcf083895f84b2ea69947511c9790698a6b4892b"


class MoneyPinAgreement(unittest.TestCase):
    def check_both(self, workflows, valid):
        lint = list(contract.enterprise_pin_findings(FIXTURE, workflows, {}, ""))
        tree = {"sylphx.toml": CONFIG, ".github/workflows/ci.yml": VALID_CI}
        tree.update({f".github/workflows/{name}": text for name, text in workflows.items()})
        standard = CS._evaluate(_MemTree(tree), None, set(tree), set(), set(),
                                repository="SylphxAI/lockdocs", mode_override="enforce")
        if valid:
            self.assertEqual(lint, [])
            self.assertEqual(standard, [])
        else:
            self.assertEqual(len(lint), 1)
            self.assertTrue(lint[0].blocking)
            self.assertTrue(standard)

    def test_each_call_independently(self):
        workflows = {p.name: p.read_text() for p in FIXTURE.glob("*.yml")}
        self.assertEqual(sum(text.count(PIN) for text in workflows.values()), 6)
        # Preserve the captured fixture and all six pins; migrate only the unsafe lock.
        name = "money-catalogue.yml"
        workflows[name] = workflows[name].replace("group: money-catalogue", "group: money-catalogue" + READ_SUFFIX)
        self.check_both(workflows, True)
        for name, text in workflows.items():
            parts = text.split(PIN)
            for i in range(1, len(parts)):
                for ref in ("", "@main", "@v1", PIN[:9], PIN.upper()):
                    with self.subTest(name=name, call=i, ref=ref):
                        changed = PIN.join(parts[:i]) + ref + PIN.join(parts[i:])
                        self.check_both({**workflows, name: changed}, False)

    def test_composite_exception_is_exact(self):
        for owner, action, ref, count in (
            ("SylphxAI", "money-access-verify", PIN, 0),
            ("SylphxAI", "money-access-verify", "@main", 1),
            ("SylphxAI", "money-access-verify-extra", PIN, 1),
            ("Cubeage", "money-access-verify", PIN, 1),
        ):
            target = f"{owner}/.github/.github/actions/{action}{ref}"
            text = f"runs:\n  using: composite\n  steps:\n    - uses: {target}\n"
            hits = contract.enterprise_pin_findings(FIXTURE, {}, {"action.yml": text}, "")
            self.assertEqual(len(list(hits)), count, target)
