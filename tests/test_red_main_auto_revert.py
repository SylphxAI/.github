import importlib.util
import unittest

from red_main_programs import PROGRAMS

spec = importlib.util.spec_from_file_location('auto_revert', PROGRAMS / 'auto_revert.py')
auto_revert = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auto_revert)


class AutoRevertTest(unittest.TestCase):
    def test_native_and_squashed_reverts(self):
        for message in ('Revert "change"\n', 'revert: add feature (a1b2c3d) (#123)\n',
                        'Revert changes (#123)\n', 'Restore previous release\n\nThis reverts commit abcdef0.\n'):
            with self.subTest(message=message):
                self.assertEqual(auto_revert.inspect(message), ['revert'])

    def test_attribution_comes_only_from_git_trailer_block(self):
        self.assertEqual(auto_revert.inspect(
            'Prevent revert loops\n\nSpiron-Task: body example\n\nActual commit text.\n\n'
            'spiron-agent: Alex（架構與標準）\nSpiron-Task: tsk_123\nReviewed-by: someone\n'),
            ['candidate', 'Spiron-Agent: Alex（架構與標準）', 'Spiron-Task: tsk_123'])

    def test_no_trailers(self):
        self.assertEqual(auto_revert.inspect('Add feature\n'), ['candidate'])
