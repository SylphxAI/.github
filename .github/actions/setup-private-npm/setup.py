#!/usr/bin/env python3
"""Install scoped package credentials only in the runner's user config."""

import ipaddress
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit


def authority(url):
    if not re.fullmatch(r'https://[A-Za-z0-9.\[\]:-]+(?:/[A-Za-z0-9._~/-]*)?', url):
        raise ValueError
    parsed = urlsplit(url)
    host = parsed.hostname
    if not host or parsed.port == 0 or any(p in ('.', '..') for p in parsed.path.split('/')):
        raise ValueError
    if ':' in host:
        ipaddress.IPv6Address(host)
        host = f'[{host}]'
    elif re.fullmatch(r'[0-9.]+', host):
        ipaddress.IPv4Address(host)
    elif len(host) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                                   for label in host.split('.')):
        raise ValueError
    netloc = host if parsed.port is None else f'{host}:{parsed.port}'
    if parsed.netloc.lower() != netloc:
        raise ValueError
    return '//' + netloc + parsed.path.rstrip('/') + '/'


def update(path, entries):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError
    lines = path.read_bytes().splitlines(keepends=True) if path.exists() else []
    keys = {key.encode() for key in entries}
    data = b''.join(line for line in lines if line.partition(b'=')[0].strip() not in keys)
    if data and not data.endswith(b'\n'):
        data += b'\n'
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            os.fchmod(tmp.fileno(), 0o600)
            tmp.write(data)
            for key, value in entries.items():
                tmp.write(f'{key}={value}\n'.encode())
            tmp.flush()
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def main():
    scope = os.environ['PRIVATE_NPM_SCOPE']
    url = os.environ['PRIVATE_NPM_REGISTRY']
    token = os.environ['PRIVATE_NPM_TOKEN']
    if not token.isprintable() or not token.strip() or token != token.strip():
        raise ValueError
    if os.getenv('GITHUB_ACTIONS') == 'true':
        print('::add-mask::' + token.replace('%', '%25'), flush=True)
    if not re.fullmatch(r'@[a-z0-9][a-z0-9._-]*', scope):
        raise ValueError
    auth = authority(url) + ':_authToken'
    path = Path.home().resolve() / '.npmrc'
    workspace = Path(os.environ['GITHUB_WORKSPACE']).resolve()
    if workspace in path.parents or not str(path).isprintable():
        raise ValueError
    with open(os.environ['GITHUB_ENV'], 'a', encoding='utf-8') as env:
        update(path, {scope + ':registry': url, auth: token})
        env.write(f'NPM_CONFIG_USERCONFIG={path}\n')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, OSError, ValueError, RuntimeError):
        sys.exit('setup-private-npm: invalid inputs or unable to update user configuration')
