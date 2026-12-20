#!/usr/bin/env python3
"""Seed private sparse indexes before Cargo's unauthenticated config probe."""

import contextlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '_shared'))
from broker import exchange, mask

MASK64 = (1 << 64) - 1
FIELDS = {'name', 'index', 'trust-policy', 'repository', 'ci-name', 'access-org'}


def index_dir(index):
    # Cargo short_name -> SourceId::hash -> StableSipHasher128 (SipHash-1-3).
    # SparseRegistry is discriminant 3 (small isize hashes as one byte);
    # CanonicalUrl strips a non-root trailing slash. Rust terminates str hashes with 0xff.
    parsed = urlsplit(index)
    canonical = index if parsed.path == '/' else index[:-1]
    data = b'\x03' + canonical.encode('ascii') + b'\xff'
    v = [0x736f6d6570736575, 0x646f72616e646f6d ^ 0xee,
         0x6c7967656e657261, 0x7465646279746573]

    def rotate(x, n):
        return ((x << n) | (x >> (64 - n))) & MASK64

    def rounds(n):
        for _ in range(n):
            v[0] = (v[0] + v[1]) & MASK64
            v[1] = rotate(v[1], 13) ^ v[0]
            v[0] = rotate(v[0], 32)
            v[2] = (v[2] + v[3]) & MASK64
            v[3] = rotate(v[3], 16) ^ v[2]
            v[0] = (v[0] + v[3]) & MASK64
            v[3] = rotate(v[3], 21) ^ v[0]
            v[2] = (v[2] + v[1]) & MASK64
            v[1] = rotate(v[1], 17) ^ v[2]
            v[2] = rotate(v[2], 32)

    padded = data + bytes(7 - len(data) % 8) + bytes([len(data) % 256])
    for i in range(0, len(padded), 8):
        word = int.from_bytes(padded[i:i + 8], 'little')
        v[3] ^= word
        rounds(1)
        v[0] ^= word
    v[2] ^= 0xee
    rounds(3)
    low = v[0] ^ v[1] ^ v[2] ^ v[3]
    v[1] ^= 0xdd
    rounds(3)
    high = v[0] ^ v[1] ^ v[2] ^ v[3]
    digest = ((3 * low + high) & MASK64).to_bytes(8, 'little').hex()
    return f'{parsed.hostname}-{digest}'


class SetupError(Exception):
    pass


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise SetupError('Duplicate JSON object key')
        result[key] = value
    return result


def plan(registries, tokens, env):
    if not isinstance(registries, list) or not registries:
        raise SetupError('registries must be a nonempty JSON array')
    if not isinstance(tokens, dict):
        raise SetupError('tokens must be a JSON object')
    seen, indexes, explicit = set(), set(), set()
    for spec in registries:
        if (not isinstance(spec, dict) or set(spec) - FIELDS
                or not all(isinstance(value, str) for value in spec.values())):
            raise SetupError('Invalid registry definition')
        name, index = spec.get('name', ''), spec.get('index', '')
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', name) or name.lower() == 'crates-io':
            raise SetupError('Expected a named alternative Cargo registry')
        # Accept canonical DNS HTTPS URLs. Reject userinfo, escapes, queries,
        # traversal and noncanonical paths rather than hashing a different URL
        # from the one Cargo uses or sending a token to an ambiguous endpoint.
        match = re.fullmatch(r'sparse\+https://([a-z0-9]+(?:[.-][a-z0-9]+)*)(?::([1-9][0-9]{0,4}))?/([A-Za-z0-9._~/-]*)', index)
        if (not match or not index.endswith('/') or '//' in match[3]
                or match[3].startswith('/') or {'.', '..'} & set(match[3].split('/'))
                or (match[2] and (int(match[2]) > 65535 or match[2] == '443'))):
            raise SetupError(f'{name}: index must be a canonical sparse+https URL ending in /')
        prefix = 'CARGO_REGISTRIES_' + name.upper().replace('-', '_')
        if prefix in seen or index in indexes or prefix + '_TOKEN' in env:
            raise SetupError(f'{name}: registry name or index is already configured')
        seen.add(prefix)
        indexes.add(index)
        policy = spec.get('trust-policy', '')
        if policy:
            repo = spec.get('repository', '')
            if (not re.fullmatch(r'[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}', repo)
                    or repo.split('/')[1] in ('.', '..')
                    or not index.startswith(f'sparse+https://raw.githubusercontent.com/{repo}/')):
                raise SetupError(f'{name}: Broker index must be on GitHub Raw in its exact grant repository')
            if name in tokens:
                raise SetupError(f'{name}: choose either Broker or an explicit token')
        else:
            if any(spec.get(key) for key in ('repository', 'ci-name', 'access-org')):
                raise SetupError(f'{name}: Broker fields require trust-policy')
            if not isinstance(tokens.get(name), str) or not re.fullmatch(r'[A-Za-z0-9._~+/=-]+', tokens[name]):
                raise SetupError(f'{name}: expected a raw read-only token')
            explicit.add(name)
        yield spec, prefix
    if explicit != tokens.keys():
        raise SetupError('tokens contains an unconfigured registry name')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # Never pass Authorization to redirected endpoints.
        return None


def fetch(index, auth):
    """Report only the status for the standalone action."""
    try:
        return read_config(index, auth)
    except HTTPError as exc:
        with contextlib.suppress(Exception):
            exc.close()
        raise SetupError(f'config.json fetch returned HTTP {exc.code}') from None


def read_config(index, auth):
    """The caller owns HTTP errors and must close them after diagnostics."""
    request = Request(index.removeprefix('sparse+') + 'config.json', headers={'Authorization': auth})
    with build_opener(NoRedirect).open(request, timeout=30) as reply:
        raw = reply.read(65537)
    if len(raw) > 65536:
        raise SetupError('config.json exceeds 64 KiB')
    config = json.loads(raw, object_pairs_hook=unique_object)
    if (not isinstance(config, dict) or config.get('auth-required') is not True
            or not isinstance(config.get('dl'), str) or not config['dl'].startswith('https://')):
        raise SetupError('config.json must declare auth-required: true and an HTTPS download URL')
    return raw


def seed(home, index, raw):
    dest = home / 'registry' / 'index' / index_dir(index) / 'config.json'
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(raw)
            file.close()
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)


def main(env):
    specs = json.loads(env['PRIVATE_CARGO_REGISTRIES'], object_pairs_hook=unique_object)
    tokens = json.loads(env['PRIVATE_CARGO_TOKENS'], object_pairs_hook=unique_object)
    entries = list(plan(specs, tokens, env))
    home = Path(env.get('CARGO_HOME') or Path.home() / '.cargo')
    exports = []
    for spec, prefix in entries:
        name, index = spec['name'], spec['index']
        try:
            if spec.get('trust-policy'):
                token = exchange('https://api.sylphx.com', spec['trust-policy'], spec['repository'],
                                 {'contents': 'read'}, read_only=True, ci_name=spec.get('ci-name', ''),
                                 access_org=spec.get('access-org', ''))['token']
            else:
                token = tokens[name]
            auth = 'Bearer ' + token
            mask(token)
            mask(auth)
            seed(home, index, fetch(index, auth))
        except SetupError as exc:
            raise SetupError(f'{name}: {exc}') from None
        except Exception:
            # Never log urllib/Broker internals, which may contain secrets.
            raise SetupError(f'{name}: could not obtain a read token or seed config.json') from None
        exports.extend((f'{prefix}_INDEX={index}', f'{prefix}_TOKEN={auth}',
                        f'{prefix}_CREDENTIAL_PROVIDER=cargo:token'))
    # Per-registry providers take precedence; preserve caller global providers.
    with open(env['GITHUB_ENV'], 'a', encoding='utf-8') as out:
        out.write('\n'.join(exports) + '\n')


if __name__ == '__main__':
    try:
        main(os.environ)
    except SetupError as exc:
        sys.exit(f'::error::{exc}')
    except (OSError, ValueError, KeyError):
        sys.exit('::error::Invalid private Cargo inputs or environment file')
