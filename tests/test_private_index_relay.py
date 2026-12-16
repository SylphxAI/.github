import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from scripts import private_index_relay as relay


class RelayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.index = self.root / 'ab/cd/abcd'
        self.index.parent.mkdir(parents=True)
        self.archive = self.root / 'artifacts/abcd/1.0.0/abcd-1.0.0.crate'
        self.archive.parent.mkdir(parents=True)
        self.archive.write_bytes(b'crate')
        self.index.write_text(json.dumps(dict(name='abcd', vers='1.0.0',
                                              cksum=hashlib.sha256(b'crate').hexdigest())))

    def start(self):
        server, self.host = relay.serve(self.root)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def request(self, path, host=None):
        conn = http.client.HTTPConnection(self.host, timeout=3)
        try:
            conn.request('GET', path, headers={'Host':host or self.host})
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_sparse_and_download(self):
        self.start()
        status, config = self.request('/config.json')
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(config)['dl'].startswith('http://' + self.host + '/artifacts/'))
        self.assertEqual(self.request('/ab/cd/abcd'), (200, self.index.read_bytes()))
        path = '/' + self.archive.relative_to(self.root).as_posix()
        self.assertEqual(self.request(path), (200, b'crate'))
        self.archive.write_bytes(b'tampered')
        self.assertEqual(self.request(path)[0], 502)

    def test_no_general_file_service(self):
        self.start()
        for path in ('/.git/config', '/../../config.json', '/artifacts/', '/ab/cd/abcd?other'):
            self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.request('/config.json', 'example.com')[0], 403)

    def test_symlink_and_duplicate(self):
        self.index.write_bytes(self.index.read_bytes() + bytes([10]) + self.index.read_bytes())
        with self.assertRaises(ValueError):
            relay.serve(self.root)
        self.index.unlink()
        self.index.symlink_to(self.archive)
        with self.assertRaises(ValueError):
            relay.serve(self.root)

    def test_no_proxy_in_git_metadata(self):
        proxy = self.root / 'example-capability'
        repo = proxy / 'https:/github.com/SylphxAI/cargo-index.git'
        repo.mkdir(parents=True)
        def git(*args):
            subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True)
        git('init', '-q', '-b', 'main')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '--allow-empty', '-m', 'test')
        dest = self.root / 'fresh'
        dest.mkdir()
        relay.snapshot(dest, 'SylphxAI', 'file://' + str(proxy) + '/')
        for path in (dest / '.git').rglob('*'):
            if path.is_file():
                self.assertNotIn(b'example-capability', path.read_bytes())
