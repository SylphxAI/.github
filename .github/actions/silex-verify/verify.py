#!/usr/bin/python3 -I
"""Prove and link Silex C ABI libraries using compiler-addressed sx-cas objects."""

import argparse
import concurrent.futures
import http.client
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

COMPILER = 'silexc'
BUILD = [COMPILER, 'build', 'module.sx', '--target', 'x86_64-linux', '--emit', 'staticlib', '--prove', '--tv']
LIMIT = 16 << 20


def ms(start):
    return (time.perf_counter_ns() - start) / 1e6


def exchange(path, upload):
    # No redirects or credentials in argv. Never hydrate paths from a server listing.
    endpoint = os.environ['SCCACHE_WEBDAV_ENDPOINT']
    url = urlsplit(endpoint)
    if endpoint == 'https://build-cache.sylphx.net/sccache':
        conn = http.client.HTTPSConnection(url.netloc, timeout=5)
    elif re.fullmatch(r'http://build-cache\.env-[0-9a-f]{32}\.svc\.cluster\.local/sccache', endpoint):
        conn = http.client.HTTPConnection(url.netloc, timeout=5)
    else:
        raise SystemExit('unexpected BuildCache endpoint')
    headers = {'Authorization': 'Bearer ' + os.environ['SCCACHE_WEBDAV_TOKEN']}
    method = 'PUT' if upload else 'GET'
    key = path.parent.name + path.name
    try:
        conn.request(method, f"{url.path.rstrip('/')}/sx-cas/v1/{key}", path.read_bytes() if upload else None, headers)
        response = conn.getresponse()
        scope = response.getheader('x-build-cache-scope')
        if scope not in ('protected', 'dev'):
            scope = None
        print(f'sx-cas {method} status={response.status} scope={scope} key={key}')
        if not upload and response.status == 200 and scope:
            data = response.read(LIMIT + 1)
            if 32 < len(data) <= LIMIT:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                return scope
    except (OSError, http.client.HTTPException) as exc:
        print(f'sx-cas {method} unavailable: {type(exc).__name__}')
    finally:
        conn.close()
    return None


def invoke(root, *args):
    return subprocess.run([*BUILD, *args], cwd=root, env={'PATH': os.environ['PATH']}, check=True,
                          stdout=subprocess.PIPE, text=True, timeout=120).stdout.strip()


def verify(args, root):
    shutil.copyfile(args.source, root / 'module.sx')
    start = time.perf_counter_ns()
    # These are compiler-revision, target and ABI-bound BLAKE3 function keys.
    keys = set(invoke(root, '--print-cas-keys').splitlines())
    if not keys or not all(re.fullmatch('[a-f0-9]{64}', key) for key in keys):
        raise SystemExit('invalid compiler function keys')
    paths = [root / 'cas/objects' / key[:2] / key[2:] for key in keys]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        scopes = list(pool.map(lambda p: exchange(p, False), paths))
        missing = [p for p, scope in zip(paths, scopes) if scope is None]
        restored = len(paths) - len(missing)
        print(f'sx-cas lookup_ms={ms(start):.2f}')
        compile_start = time.perf_counter_ns()
        result = invoke(root, '--cas-dir', 'cas', '-o', 'libmodule.a')
        elapsed = ms(compile_start)
        print(result)
        stats = dict(re.findall(r'\b(proved|cas_hits|cas_misses)=(\d+)', result))
        if not int(stats.get('proved', 0)) or not re.search(r'\btv=([1-9]\d*)/\1\(structural=0\)', result):
            raise SystemExit('incomplete proof or translation validation')
        # Dev cache writers are not release authorities. Require
        # parity with clean bytes in addition to the compiler's proof and TV.
        if 'dev' in scopes:
            (root / 'reference').mkdir()
            invoke(root, '-o', 'reference/libmodule.a')
            if (root / 'reference/libmodule.a').read_bytes() != (root / 'libmodule.a').read_bytes():
                raise SystemExit('sx-cas archive differs from clean build')
        total = ms(start)
        hits, misses = int(stats['cas_hits']), int(stats['cas_misses'])
        print(f'sx-cas restored={restored} hits={hits} misses={misses} '
              f'build_prove_tv_ms={elapsed:.2f} total_ms={total:.2f}')
        if args.require_hit and not (restored == len(paths) and hits and not misses and total < 1000):
            raise SystemExit('expected a remote full hit and sub-second build + proof')
        list(pool.map(lambda p: exchange(p, True), missing))
    args.out.mkdir(parents=True, exist_ok=True)
    for ext in ('a', 'h', 'rs'):
        shutil.copyfile(root / f'libmodule.{ext}', args.out / f'libmodule.{ext}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--require-hit', action='store_true')
    with tempfile.TemporaryDirectory() as work:
        verify(parser.parse_args(), Path(work))
