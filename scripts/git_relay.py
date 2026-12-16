#!/usr/bin/env python3
"""Run one Git operation through a repository-scoped loopback smart HTTP relay."""
import argparse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import time
import subprocess
import sys
import threading
from urllib.parse import urlsplit


class Server(ThreadingHTTPServer):
    def handle_error(self, *_):
        # Never log a traceback containing the upstream URL.
        pass


def serve(prefix, repo, write=False):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/(?:[A-Za-z0-9_-][A-Za-z0-9._-]*|[.]github)', repo):
        raise ValueError('expected owner/repo')
    upstream = urlsplit(prefix)
    if (upstream.scheme not in ('http', 'https') or not upstream.hostname or upstream.username
            or upstream.query or upstream.fragment or not upstream.path.endswith('/')):
        raise ValueError('invalid proxy prefix')
    connection = http.client.HTTPSConnection if upstream.scheme == 'https' else http.client.HTTPConnection
    path = '/github.com/' + repo + '.git'
    services = ['git-upload-pack'] + (['git-receive-pack'] if write else [])
    routes = {('GET', path + '/info/refs?service=' + s): s for s in services}
    routes.update({('POST', path + '/' + s): s for s in services})

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def forward(self):
            service = routes.get((self.command, self.path))
            if self.headers.get_all('Host') != [host] or not service or self.headers.get('Origin'):
                return self.send_error(403)
            if self.headers.get('Transfer-Encoding'):
                return self.send_error(411)
            length = int(self.headers.get('Content-Length', 0))
            if not 0 <= length <= 128 * 1024 * 1024:
                return self.send_error(413)
            headers = {'User-Agent': 'git/relay'}
            if self.headers.get('Git-Protocol') == 'version=2':
                headers['Git-Protocol'] = 'version=2'
            body = None
            kind = 'advertisement'
            if self.command == 'POST':
                kind = 'result'
                mime = 'application/x-' + service + '-request'
                if self.headers.get('Content-Type') != mime:
                    return self.send_error(415)
                headers['Content-Type'] = mime
                if self.headers.get('Content-Encoding') == 'gzip':
                    headers['Content-Encoding'] = 'gzip'
                body = self.rfile.read(length)
                if len(body) != length:
                    return self.send_error(400)
            # Retry read requests only before downstream headers. Never replay a push.
            attempts = 3 if service == 'git-upload-pack' else 1
            for attempt in range(attempts):
                conn = connection(upstream.hostname, upstream.port, timeout=240)
                started = False
                try:
                    conn.request(self.command, upstream.path + 'https:/' + self.path, body, headers)
                    response = conn.getresponse()
                    expected = 'application/x-' + service + '-' + kind
                    if response.status in (502, 503, 504):
                        raise OSError('transient upstream status')
                    if response.status != 200 or response.getheader('Content-Type') != expected:
                        return self.send_error(502)
                    started = True
                    self.send_response(200)
                    self.send_header('Content-Type', expected)
                    if response.length is not None:
                        self.send_header('Content-Length', str(response.length))
                    self.end_headers()
                    while chunk := response.read1(65536):
                        self.wfile.write(chunk)
                    if response.length:
                        raise http.client.IncompleteRead(b'')
                    return
                except (OSError, http.client.HTTPException):
                    if started:
                        print('git relay: interrupted response', file=sys.stderr)
                        return
                    if attempt + 1 == attempts:
                        return self.send_error(502)
                finally:
                    conn.close()
                time.sleep(2 ** attempt)

        do_GET = do_POST = forward

    server = Server(('127.0.0.1', 0), Handler)
    host = '127.0.0.1:' + str(server.server_port)
    return server, 'http://' + host + path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repository')
    parser.add_argument('operation', choices=['clone', 'fetch', 'push', 'ls-remote', 'snapshot', 'snapshot-push'])
    parser.add_argument('args', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.operation not in ('snapshot', 'snapshot-push') and args.args.count('URL') != 1:
        parser.error('use URL once in place of the repository URL')
    try:
        prefix = sys.stdin.readline().strip()
        server, local = serve(prefix, args.repository, args.operation == 'push')
    except ValueError:
        parser.error('invalid proxy or repository')
    public = 'https://github.com/' + args.repository + '.git'
    command = ['git', '-c', 'protocol.version=2', '-c', 'http.postBuffer=134217728',
               '-c', 'http.proxy=', '-c', 'url.' + local + '.insteadOf=' + public,
               args.operation, *(public if arg == 'URL' else arg for arg in args.args)]
    with server:
        from git_snapshot import Github, snapshot, publish, Path
        api = Github(prefix, args.repository)
        if args.operation == 'snapshot-push' and args.args:
            parser.error('snapshot-push takes no arguments')
        if args.operation == 'snapshot' and len(args.args) != 1:
            parser.error('snapshot requires a fresh destination')
        if any(a.startswith('--filter') for a in args.args):
            parser.error('partial clones are not supported')
        try:
            if args.operation == 'snapshot-push':
                publish(api, Path.cwd())
                return 0
            if args.operation == 'snapshot':
                snapshot(api, args.args[0])
                return 0
            # Explicit opt-in because a snapshot has different history and push semantics.
            if args.operation == 'clone' and args.args[:2] == ['--auto-snapshot', 'URL'] and len(args.args) == 3:
                info = api.request('')
                if info['size'] >= 256 * 1024:
                    if info['default_branch'] != 'main':
                        parser.error('snapshot requires main')
                    snapshot(api, args.args[2])
                    return 0
                command[command.index('--auto-snapshot')] = '--depth=1'
        except Exception as exc:
            message = str(exc) if type(exc) is ValueError and str(exc).startswith('GitHub API status ') else 'verification or transport failed'
            print('git snapshot:', message, file=sys.stderr)
            return 1
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            return subprocess.run(command, stdin=subprocess.DEVNULL,
                                  env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'}).returncode
        finally:
            server.shutdown()


if __name__ == '__main__':
    sys.exit(main())
