"""Exercise the shared scanner with private, renamed and reversed owner edges."""
import unittest
from test_stack_conformance import sc


class CratonEdges(unittest.TestCase):
    def test_owner_map_is_bound_to_checker_provenance(self):
        from test_stack_conformance import ROOT
        with sc.Tree(str(ROOT), "HEAD") as tree:
            self.assertIn(sc.adoption.PREFIX + "craton_dag.py", sc.adoption.source_profile(tree)["sources"])

    def test_internal_edges(self):
        for parent, child, allowed in [
            ('core', 'code', False), ('code', 'core', True), ('code', 'num', False),
            ('index', 'code', True), ('flow', 'code', True), ('space', 'index', True),
            ('index', 'space', False), ('prob', 'flow', False), ('num', 'code', True),
            ('num', 'extra', False), ('verify', 'flow', False), ('crypto', 'num', True),
        ]:
            with self.subTest(parent=parent, child=child):
                manifest = (f'[package]\nname="craton-{parent}"\npublish=false\n[dependencies]\n'
                            f'owner = {{package="craton-{child}", path="../craton-{child}"}}\n')
                findings = list(sc.platform_ratchets.craton_findings(
                    f'crates/craton-{parent}/Cargo.toml', manifest, set(), sc.architecture))
                self.assertEqual(not findings, allowed, findings)
