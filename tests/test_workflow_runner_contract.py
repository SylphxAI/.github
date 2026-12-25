"""Exercise event and visibility handling through the workflow lint entry point."""
import json
import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from test_workflow_contract import contract


class RunnerContract(unittest.TestCase):
    def test_canonical_sizes_pass_and_retired_aliases_warn_in_report_only_and_block_in_enforce(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            folder = root / '.github/workflows'
            folder.mkdir(parents=True)
            path = folder / 'ci.yml'
            fixture = ('# optimistic-merge: advisory — Runner-policy fixture.\n'
                       'on: {event}\njobs:\n  build:\n    timeout-minutes: 5\n'
                       '    runs-on: {label}\n')
            with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'example/website'}, clear=True):
                for event in ('merge_group', 'push', 'release', 'workflow_dispatch', 'pull_request'):
                    sizes = ('small', 'standard', 'large', 'xlarge')
                    for size in (*sizes, 'merge'):
                        with self.subTest(event=event, size=size):
                            label = f'sylphx-linux-{size}'
                            path.write_text(fixture.format(event=event, label=label))
                            found = contract.scan_dir(root)
                            if (event == 'merge_group') == (size == 'merge'):
                                self.assertEqual(found, [])
                            else:
                                self.assertEqual(len(found), 1)
                                self.assertIn('private merge_group', found[0].problem)
                                self.assertTrue(found[0].blocking)
                                self.assertEqual(contract.exit_code(found, 'report-only'), 1)
                    retired = ('control', '2xlarge', 'large-main', 'poller-merge',
                               *(size + '-merge' for size in (*sizes, '2xlarge')))
                    for alias in retired:
                        with self.subTest(event=event, alias=alias):
                            label = f'sylphx-linux-{alias}'
                            path.write_text(fixture.format(event=event, label=label))
                            found = contract.scan_dir(root)
                            self.assertEqual(len(found), 1)
                            self.assertFalse(found[0].blocking)
                            self.assertIn(f'{event} runs-on selects retired build runner aliases', found[0].problem)
                            self.assertIn(label, found[0].problem)
                            self.assertEqual(contract.exit_code(found, 'report-only'), 0)
                            self.assertEqual(contract.exit_code(found, 'enforce'), 1)

    def test_public_merge_group_cannot_select_private_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            path = root / '.github/workflows/ci.yml'
            path.parent.mkdir(parents=True)
            event = root / 'event.json'
            event.write_text(json.dumps({'repository': {'private': False}}))
            env = {'GITHUB_REPOSITORY': 'example/website', 'GITHUB_EVENT_PATH': str(event)}
            with patch.dict(os.environ, env, clear=True):
                text = 'on: merge_group\njobs:\n  build:\n    timeout-minutes: 5\n    runs-on: ubuntu-latest\n'
                path.write_text(text)
                self.assertEqual(contract.scan_dir(root), [])
                path.write_text(text.replace('ubuntu-latest', 'sylphx-linux-merge'))
                found = contract.scan_dir(root)
                self.assertEqual(len(found), 1)
                self.assertTrue(found[0].blocking)
                self.assertIn('outside a private merge_group', found[0].problem)
