import pathlib
import unittest

import yaml


class ArchiveGate(unittest.TestCase):
    def test_only_builder_can_compile(self):
        root = pathlib.Path(__file__).resolve().parents[1] / '.github/actions'
        scripts = {}
        for name, mode in [('rust-archive', 'put'), ('rust-partition', 'get')]:
            source = (root / name / 'action.yml').read_text()
            self.assertNotRegex(source, r'(vars|secrets)\.')
            steps = yaml.safe_load(source)['runs']['steps']
            store, = [s for s in steps if '/run-store@' in s.get('uses', '')]
            self.assertEqual(store['with']['mode'], mode)
            scripts[name] = chr(10).join(s.get('run', '') for s in steps)
        self.assertEqual(scripts['rust-archive'].count('cargo nextest archive --locked'), 1)
        execute = scripts['rust-partition']
        self.assertIn('cargo nextest run --archive-file', execute)
        self.assertIn('--partition "hash:$PART"', execute)
        self.assertNotRegex(execute, r'cargo (build|test|clippy|check|nextest archive)')
