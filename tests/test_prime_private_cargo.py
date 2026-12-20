import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / '.github/actions/prime-private-cargo'
sys.path.insert(0, str(ACTION))
import prime

OIDC = dict(name='sylphx-private', index='sparse+https://raw.githubusercontent.com/SylphxAI/cargo-index/main/',
            repository='SylphxAI/cargo-index', **{'trust-policy': 'orgs/test/trust_policies/ci',
                                                 'ci-name': 'check', 'access-org': 'org_test'})
STATIC = dict(name='cube-private', index='sparse+https://raw.githubusercontent.com/Cubeage/cargo-index/main/')
CONFIG = b'{"auth-required":true,"dl":"https://api.github.com/archive"}'


class PrimePrivateCargo(unittest.TestCase):
    def test_hash_matches_cargo_cratesio_and_keel_canary(self):
        self.assertEqual(prime.index_dir('sparse+https://index.crates.io/'), 'index.crates.io-1949cf8c6b5b557f')
        self.assertEqual(prime.index_dir(OIDC['index']), 'raw.githubusercontent.com-44af1a0ed91b7ae7')
        self.assertEqual(prime.index_dir(STATIC['index']), 'raw.githubusercontent.com-6e080ac816171542')

    def test_mixed_modes_seed_distinct_paths_and_mask_before_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'cargo'
            out = Path(tmp) / 'github-env'
            logs = io.StringIO()

            def fetch(index, auth):
                self.assertIn(f'::add-mask::{auth}\n', logs.getvalue())
                self.assertIn(f'::add-mask::{auth.removeprefix("Bearer ")}\n', logs.getvalue())
                self.assertEqual(auth, 'Bearer ' + ('oidc_dummy' if index == OIDC['index'] else 'explicit_dummy'))
                return CONFIG

            with contextlib.redirect_stdout(logs), patch.object(prime, 'fetch', side_effect=fetch), \
                    patch.object(prime, 'exchange', return_value={'token': 'oidc_dummy'}) as broker:
                prime.main(dict(PRIVATE_CARGO_REGISTRIES=json.dumps([OIDC, STATIC]),
                                PRIVATE_CARGO_TOKENS='{"cube-private":"explicit_dummy"}',
                                CARGO_HOME=str(home), GITHUB_ENV=str(out)))
            broker.assert_called_once_with('https://api.sylphx.com', OIDC['trust-policy'], OIDC['repository'],
                                           {'contents': 'read'}, read_only=True, ci_name='check', access_org='org_test')
            for spec, prefix, token in [(OIDC, 'SYLPHX_PRIVATE', 'oidc_dummy'), (STATIC, 'CUBE_PRIVATE', 'explicit_dummy')]:
                self.assertEqual((home / 'registry/index' / prime.index_dir(spec['index']) / 'config.json').read_bytes(), CONFIG)
                self.assertIn(f'CARGO_REGISTRIES_{prefix}_INDEX={spec["index"]}\n', out.read_text())
                self.assertIn(f'CARGO_REGISTRIES_{prefix}_TOKEN=Bearer {token}\n', out.read_text())
                self.assertIn(f'CARGO_REGISTRIES_{prefix}_CREDENTIAL_PROVIDER=cargo:token\n', out.read_text())
            self.assertNotIn('CARGO_REGISTRY_GLOBAL_CREDENTIAL_PROVIDERS', out.read_text())
            self.assertTrue(all('dummy' not in p.read_text() for p in home.rglob('config.json')))

    def test_plan_rejects_bad_or_ambiguous_config_before_network(self):
        for registries, tokens, env in [
            ([], {}, {}), ([STATIC], {}, {}), ([STATIC], {'cube-private': 'x\nFOO=bad'}, {}),
            ([STATIC], {'cube-private': 'x', 'stray': 'y'}, {}),
            ([STATIC], {'cube-private': 'x'}, {'CARGO_REGISTRIES_CUBE_PRIVATE_TOKEN': 'existing'}),
            ([STATIC, {**OIDC, 'name': 'cube_private'}], {'cube-private': 'x'}, {}),
            ([OIDC], {'sylphx-private': 'x'}, {}), ([{**OIDC, 'index': STATIC['index']}], {}, {}),
            ([{**STATIC, 'index': 'sparse+https://host/name/../other/'}], {'cube-private': 'x'}, {}),
            ([{**STATIC, 'index': 'sparse+https://name@host/index/'}], {'cube-private': 'x'}, {}),
            ([{**STATIC, 'ci-name': 'no-policy'}], {'cube-private': 'x'}, {}),
        ]:
            with self.subTest(registries=registries), self.assertRaises(prime.SetupError):
                list(prime.plan(registries, tokens, env))

    def test_config_probe_sends_auth_without_redirects_and_requires_auth_config(self):
        with patch.object(prime, 'build_opener') as opener:
            open_url = opener.return_value.open
            open_url.return_value.__enter__.return_value.read.return_value = CONFIG
            self.assertEqual(prime.fetch(STATIC['index'], 'Bearer dummy'), CONFIG)
            self.assertIs(opener.call_args.args[0], prime.NoRedirect)
            self.assertIsNone(prime.NoRedirect().redirect_request())
            request = open_url.call_args.args[0]
            self.assertEqual(request.full_url, STATIC['index'].removeprefix('sparse+') + 'config.json')
            self.assertEqual(request.get_header('Authorization'), 'Bearer dummy')
            open_url.return_value.__enter__.return_value.read.return_value = b'{"dl":"https://example.test/"}'
            with self.assertRaisesRegex(prime.SetupError, 'auth-required'):
                prime.fetch(STATIC['index'], 'Bearer dummy')
            open_url.side_effect = HTTPError(request.full_url, 404, 'hidden', {}, None)
            with self.assertRaisesRegex(prime.SetupError, 'HTTP 404') as caught:
                prime.fetch(STATIC['index'], 'Bearer dummy')
            self.assertTrue(open_url.side_effect.closed)
            self.assertNotIn('hidden', str(caught.exception))

    def test_config_error_keeps_only_status_even_if_close_fails(self):
        class BrokenBody(io.BytesIO):
            def close(self):
                super().close()
                raise OSError('private close details')

        body = BrokenBody()
        with patch.object(prime, 'build_opener') as opener:
            opener.return_value.open.side_effect = HTTPError('https://host/path', 500, 'private reason', {}, body)
            with self.assertRaisesRegex(prime.SetupError, '^config.json fetch returned HTTP 500$'):
                prime.fetch(STATIC['index'], 'Bearer dummy')
        self.assertTrue(body.closed)

    def test_workflow_primes_legacy_and_list_before_keel_and_cargo(self):
        action = yaml.safe_load((ACTION / 'action.yml').read_text())
        self.assertEqual(set(action['inputs']), {'registries', 'tokens'})
        spec = yaml.safe_load((ROOT / '.github/workflows/rust-check.yml').read_text())
        steps = spec['jobs']['check']['steps']
        positions = {s.get('name'): i for i, s in enumerate(steps)}
        for name in ('Prime the legacy private sparse registry', 'Prime additional private sparse registries'):
            self.assertLess(positions['Private Cargo registry'], positions[name])
            self.assertLess(positions[name], positions['Install private Keel tools'])
            self.assertLess(positions[name], positions['cargo check'])
            self.assertTrue(steps[positions[name]]['uses'].endswith('/prime-private-cargo@main'))
