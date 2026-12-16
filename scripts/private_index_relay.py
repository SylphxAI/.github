#!/usr/bin/env python3
"""Serve a single verified private sparse index snapshot for one local command."""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading


NAME = re.compile(r'[a-z0-9][a-z0-9_-]*')
VERSION = re.compile(r'[0-9]+[.][0-9]+[.][0-9]+(?:[-+][0-9A-Za-z.+-]+)?')


def snapshot(root, owner, proxy):
    # Never clone with the capability in origin, write FETCH_HEAD or log Git errors.
    url = f'https://github.com/{owner}/cargo-index.git'
    for args in (['init', '-q', '-b', 'relay'],
                 ['-c', 'core.logAllRefUpdates=false', 'fetch', '-q', '--depth=1', '--no-tags', '--no-write-fetch-head',
                  proxy + url, 'refs/heads/main:refs/heads/main'],
                 ['checkout', '-q', '--detach', 'refs/heads/main']):
        if subprocess.run(['git', *args], cwd=root, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode:
            raise SystemExit('index snapshot failed; check the grant, Git transport and disk space')
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()


def location(name):
    n = len(name)
    prefix = str(n) if n < 3 else '3/' + name[0] if n == 3 else name[:2] + '/' + name[2:4]
    return prefix + '/' + name


def catalogue(root):
    rows, blobs = {}, {}
    for path in [*root.glob('*/*/*'), *root.glob('[12]/*')]:
        name = path.name
        if not NAME.fullmatch(name) or path.relative_to(root).as_posix() != location(name):
            continue
        if not path.is_file() or path.resolve() != path:
            raise ValueError('invalid index path')
        data = path.read_bytes()
        for line in data.splitlines():
            item = json.loads(line)
            ver, digest = item['vers'], item['cksum']
            if item['name'] != name or not VERSION.fullmatch(ver) or not re.fullmatch('[a-f0-9]{64}', digest):
                raise ValueError('invalid index row')
            key = f'/artifacts/{name}/{ver}/{name}-{ver}.crate'
            if key in blobs:
                raise ValueError('duplicate index row')
            blobs[key] = digest
        rows['/' + location(name)] = data
    if not blobs:
        raise ValueError('empty registry')
    return rows, blobs


def serve(root):
    root = root.resolve()
    rows, blobs = catalogue(root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.headers.get('Host') != host:
                return self.send_error(403)
            if self.path in rows:
                data = rows[self.path]
            elif self.path in blobs:
                path = root / self.path[1:]
                if path.resolve() != path or not path.is_file():
                    return self.send_error(404)
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != blobs[self.path]:
                    return self.send_error(502, 'archive checksum mismatch')
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('ETag', '"' + hashlib.sha256(data).hexdigest() + '"')
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    host = '127.0.0.1:' + str(server.server_port)
    rows['/config.json'] = json.dumps({'dl': 'http://' + host + '/artifacts/{crate}/{version}/{crate}-{version}.crate'}).encode()
    return server, host


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=Path, help='trusted existing cargo-index checkout instead of Vault stdin')
    parser.add_argument('command', nargs=argparse.REMAINDER, help='Cargo arguments after --')
    args = parser.parse_args()
    if not args.command or args.command[0] != '--' or len(args.command) < 2:
        parser.error('expected -- followed by Cargo arguments')
    with tempfile.TemporaryDirectory(prefix='private-index-') as tmp:
        root = args.snapshot or Path(tmp)
        if not args.snapshot:
            proxy = sys.stdin.readline().strip()
            if not proxy.startswith(('https://', 'http://')):
                raise SystemExit('expected a Vault proxy prefix on stdin')
            revision = snapshot(root, 'SylphxAI', proxy)
            del proxy
            print('Private index snapshot', revision, file=sys.stderr, flush=True)
        server, host = serve(root)
        with server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                options = ['source.sylphx-private.registry="sparse+https://raw.githubusercontent.com/SylphxAI/cargo-index/main/"',
                           'source.sylphx-private.replace-with="local-verified-snapshot"',
                           f'source.local-verified-snapshot.registry="sparse+http://{host}/"']
                return subprocess.run(['cargo', *(item for opt in options for item in ('--config', opt)),
                                       *args.command[1:]], stdin=subprocess.DEVNULL).returncode
            finally:
                server.shutdown()


if __name__ == '__main__':
    raise SystemExit(main())
