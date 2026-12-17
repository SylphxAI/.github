"""Fetch the lockfile with short-lived Broker grants. Never export tokens to later steps."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.request import Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'prime-private-cargo'))
import prime


def revoke(token):
    try:
        req = Request('https://api.github.com/installation/token', method='DELETE',
                      headers={'Authorization': 'Bearer ' + token})
        with build_opener(prime.NoRedirect).open(req, timeout=30) as reply:
            if reply.status != 204:
                raise prime.SetupError('Unexpected revoke status')
    except Exception:
        raise prime.SetupError('Failed to revoke registry grant') from None


def fetch(env):
    specs = json.loads(env['REGISTRIES'], object_pairs_hook=prime.unique_object)
    entries = list(prime.plan(specs, {}, env))  # No static tokens.
    with contextlib.ExitStack() as cleanup:
        for spec, prefix in entries:
            index = spec['index']
            token = prime.exchange('https://api.sylphx.com', spec['trust-policy'], spec['repository'],
                                   {'contents': 'read'}, read_only=True, ci_name=spec.get('ci-name', ''),
                                   access_org=spec.get('access-org', ''))['token']
            cleanup.callback(revoke, token)
            auth = 'Bearer ' + token
            prime.mask(auth)
            raw = prime.fetch(index, auth)
            download = json.loads(raw)['dl']
            if not download.startswith(index.removeprefix('sparse+')) or '..' in download.split('/'):
                raise prime.SetupError('Download URL outside the trusted index')
            prime.seed(Path(env['CARGO_HOME']), index, raw)
            env[prefix + '_INDEX'] = index
            env[prefix + '_TOKEN'] = auth
            env[prefix + '_CREDENTIAL_PROVIDER'] = 'cargo:token'
        subprocess.run(['cargo', 'fetch', '--locked'], env=env, check=True)


if __name__ == '__main__':
    try:
        fetch(os.environ.copy())
    except prime.SetupError as exc:
        sys.exit(f'::error::{exc}')
    except Exception:
        sys.exit('::error::Private registry exchange or locked fetch failed')
