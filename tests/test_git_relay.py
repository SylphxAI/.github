import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import threading
import unittest
from scripts import git_relay


class RelayTest(unittest.TestCase):
    def test_smart_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp, 'repo.git')
            sp.run(['git', 'init', '-q', '--bare', '-b', 'main', repo], check=True)
            sp.run(['git', '-C', repo, 'config', 'http.receivepack', 'true'], check=True)
            marker = 'vlh_' + 'dummy'
            base = '/' + marker + '/https://github.com/Test/repo.git'

            class Backend(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def handle_git(self):
                    if not self.path.startswith(base + '/'):
                        return self.send_error(404)
                    path, _, query = self.path[len(base):].partition('?')
                    length = self.headers.get('Content-Length', '0')
                    env = dict(os.environ, GIT_PROJECT_ROOT=tmp, GIT_HTTP_EXPORT_ALL='1',
                               PATH_INFO='/repo.git' + path, REQUEST_METHOD=self.command,
                               QUERY_STRING=query, CONTENT_LENGTH=length,
                               CONTENT_TYPE=self.headers.get('Content-Type', ''))
                    data = sp.check_output(['git', 'http-backend'], env=env,
                                           input=self.rfile.read(int(length)))
                    headers, body = data.split(b'\r\n\r\n', 1)
                    self.send_response(200)
                    self.flush_headers()
                    self.wfile.write(headers + b'\r\n\r\n' + body)

                do_GET = do_POST = handle_git

            with ThreadingHTTPServer(('127.0.0.1', 0), Backend) as backend:
                threading.Thread(target=backend.serve_forever, daemon=True).start()
                prefix = f'http://127.0.0.1:{backend.server_port}/{marker}/'
                work = Path(tmp, 'work')

                def run(*args):
                    proc = sp.run([sys.executable, git_relay.__file__, 'Test/repo', *args],
                                  cwd=work if work.exists() else tmp, text=True, input=prefix,
                                  capture_output=True, timeout=20)
                    self.assertNotIn(marker, proc.stderr + proc.stdout)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    for entry in (work / '.git').rglob('*'):
                        if entry.is_file():
                            self.assertNotIn(marker.encode(), entry.read_bytes(), str(entry))

                run('clone', 'URL', 'work')
                sp.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                        'commit', '-qm', 'one', '--allow-empty'], cwd=work, check=True)
                run('push', 'URL', 'HEAD:refs/heads/main')
                run('fetch', 'URL', 'main')
                self.assertEqual(sp.check_output(['git', 'rev-parse', 'FETCH_HEAD'], cwd=work),
                                 sp.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo))
                self.assertEqual(sp.check_output(['git', 'remote', 'get-url', 'origin'], cwd=work).strip(),
                                 b'https://github.com/Test/repo.git')
                backend.shutdown()

    def test_scoped_read_only(self):
        server, url = git_relay.serve('https://example.invalid/', 'Test/repo')
        with server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            host = url.split('/')[2]
            for path in ('/github.com/Test/other.git/info/refs?service=git-upload-pack',
                         '/github.com/Test/repo.git/info/refs?service=git-receive-pack', '/other'):
                conn = http.client.HTTPConnection(host, timeout=2)
                conn.request('GET', path)
                self.assertEqual(conn.getresponse().status, 403)
                conn.close()
            server.shutdown()

    def test_transient_upload_retry_v2_and_no_write_replay(self):
        calls = []

        class Backend(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                calls.append((self.headers.get('Git-Protocol'), self.rfile.read(int(self.headers['Content-Length']))))
                if len(calls) != 2:
                    return self.send_error(502)
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-git-upload-pack-result')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                for _ in range(256):
                    self.wfile.write(b'10000' + bytes([13, 10]) + b'x' * 65536 + bytes([13, 10]))
                self.wfile.write(b'0' + bytes([13, 10]) * 2)

        with ThreadingHTTPServer(('127.0.0.1', 0), Backend) as backend:
            threading.Thread(target=backend.serve_forever, daemon=True).start()
            prefix = f'http://127.0.0.1:{backend.server_port}/'
            server, url = git_relay.serve(prefix, 'Test/repo', write=True)
            with server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                for service, status in [('git-upload-pack', 200), ('git-receive-pack', 502)]:
                    conn = http.client.HTTPConnection(url.split('/')[2], timeout=5)
                    conn.request('POST', '/github.com/Test/repo.git/' + service, b'0000', {
                        'Content-Type': 'application/x-' + service + '-request', 'Git-Protocol': 'version=2'})
                    response = conn.getresponse()
                    self.assertEqual(response.status, status)
                    if status == 200:
                        self.assertEqual(len(response.read()), 16 * 1024 * 1024)
                    conn.close()
                server.shutdown()
            backend.shutdown()
        self.assertEqual(calls, [('version=2', b'0000')] * 3)
