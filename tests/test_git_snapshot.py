import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from scripts.git_snapshot import git, oid, publish, snapshot


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name, 'repo')
        self.data = b'abcd' * (3 * 1024 * 1024)
        self.sha = oid('blob', self.data)
        self.tree = oid('tree', b'100755 file' + bytes(1) + bytes.fromhex(self.sha))
        self.head = 'f' * 40
        self.ref = {'object': {'sha': self.head}}
        self.base = dict(sha=self.head, tree=dict(sha=self.tree))
        self.listing = dict(sha=self.tree, truncated=False, tree=[dict(
            path='file', mode='100755', type='blob', sha=self.sha)])
        self.api = Mock()

    def test_bad_content_and_resume(self):
        self.api.request.side_effect = [self.ref, self.base, self.listing, b'wrong']
        with self.assertRaises(ValueError):
            snapshot(self.api, self.dest)
        self.assertFalse(self.dest.exists())
        self.api.request.side_effect = [self.ref, self.base, self.listing, self.data]
        snapshot(self.api, self.dest)
        self.assertEqual((self.dest / 'file').read_bytes(), self.data)
        self.assertEqual(git(self.dest, 'remote'), '')
        self.assertEqual(git(self.dest, 'status', '--porcelain'), '')
        self.assertEqual(git(self.dest, 'rev-parse', 'HEAD^{tree}'), self.tree)
        (self.dest / 'file').write_bytes(b'changed')
        git(self.dest, '-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '-am', 'change')
        tree = git(self.dest, 'rev-parse', 'HEAD^{tree}')
        sha = 'a' * 40
        remote = dict(sha=sha, tree=dict(sha=tree), parents=[dict(sha=self.head)])
        replies = [self.ref, self.base, dict(sha=oid('blob', b'changed')), dict(sha=tree), remote]
        moved = dict(object=dict(sha=sha))
        self.api.request.side_effect = [*replies, moved]
        with self.assertRaises(ValueError):
            publish(self.api, self.dest)
        self.assertFalse(any('PATCH' in call.args for call in self.api.request.call_args_list))
        self.api.request.side_effect = [*replies, self.ref, moved, moved]
        publish(self.api, self.dest)
        self.api.request.assert_any_call('/git/refs/heads/main', dict(sha=sha, force=False), 'PATCH')

    def test_truncation_and_traversal(self):
        for listing in (dict(self.listing, truncated=True), dict(self.listing, tree=[
                dict(self.listing['tree'][0], path='../file')])):
            self.api.request.side_effect = [self.ref, self.base, listing]
            with self.assertRaises(ValueError):
                snapshot(self.api, self.dest)
            self.assertFalse(self.dest.exists())
