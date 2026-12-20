import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


SPEC = importlib.util.spec_from_file_location(
    'rust_fetch', Path(__file__).resolve().parents[1] / '.github/actions/rust-ci/fetch.py')
fetcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetcher)
URL = 'https://raw.githubusercontent.com/example/index/main/'
GRANT = 'opaqueGrantCanary'
# Assemble synthetic credentials at runtime, including URL userinfo.
USERINFO = ':'.join(('user', 'passCanary'))
LEAKS = ' '.join((
    'opaqueRequestCanary', 'opaqueGithubCanary', GRANT,
    'Bearer headerCanary', 'Basic baseCanary',
    '.'.join(('eyJjwtCanary', 'payload', 'signature')),
    '_'.join(('ghp', 'gitCanary')), '_'.join(('github', 'pat', 'patCanary')),
    '_'.join(('syl', 'ci', 'accessCanary')),
    f"https://{':'.join(('x-access-token', 'userCanary'))}@host/path?queryCanary",
))


def failure(status):
    body = json.dumps({'code': 'denied', 'message': 'policy mismatch ' + LEAKS,
                       'other': 'unknownCanary'}).encode()
    return HTTPError(f'https://{USERINFO}@host/path/' + GRANT + '?queryCanary#fragmentCanary',
                     status, 'reasonCanary', {}, io.BytesIO(body))


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.env = {'REGISTRIES': json.dumps([{'name': 'demo', 'index': 'sparse+' + URL,
                    'repository': 'example/index', 'trust-policy': 'orgs/demo/trust_policies/read'}]),
                    'GITHUB_TOKEN': 'opaqueGithubCanary', 'CARGO_HOME': '/unused'}
        self.enterContext(patch.dict(os.environ, {'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'opaqueRequestCanary',
                                                'ACTIONS_ID_TOKEN_REQUEST_URL': 'https://oidc/path?queryCanary'}))
        self.revoke = self.enterContext(patch.object(fetcher, 'revoke'))

    def check(self, stage, kind, expected):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(Exception) as caught:
            fetcher.fetch(self.env.copy())
        if stage == 'grant_revoke':
            self.assertIs(caught.exception, self.revoke.side_effect)
        self.assertEqual(out.getvalue(), '')
        log = err.getvalue()
        self.assertNotIn('Canary', log)
        self.assertIn(f'stage={stage} exception={kind}', log)
        self.assertIn(expected, log)
        return log

    def test_broker_curl_refusals(self):
        for status in (403, 500):
            response = json.dumps({'code': 'forbidden', 'message': 'opaqueAccessCanary ' + LEAKS})
            with patch.object(fetcher.broker, 'access', return_value='opaqueAccessCanary'), \
                    patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess(
                        [], 0, response + '\n' + str(status))):
                log = self.check('broker_exchange', 'ExchangeError', f'status={status}')
                self.assertIn('url=api.sylphx.com/v1/orgs/demo/trust_policies/read:exchangeReadToken', log)
                self.assertIn('code=forbidden', log)
        self.revoke.assert_not_called()

    def test_oidc_and_access(self):
        for stage, replies in [('oidc_request', []), ('access_issuance', ['{"value":"oidcCanary"}\n200'])]:
            replies.append('{"message":"oidcCanary opaqueRequestCanary"}\n403')
            with patch.object(subprocess, 'run', side_effect=[subprocess.CompletedProcess([], 0, raw)
                                                             for raw in replies]):
                self.check(stage, 'ExchangeError', 'status=403')

    def test_index_http_error(self):
        with patch.object(fetcher.prime, 'exchange', return_value={'token': GRANT}), \
                patch.object(fetcher.prime, 'build_opener') as opener:
            opener.return_value.open.side_effect = failure(401)
            log = self.check('fetch_index', 'HTTPError', 'status=401 url=host/path/[REDACTED]')
            self.assertIn('code=denied message=policy mismatch', log)
            self.assertTrue(opener.return_value.open.side_effect.closed)
            self.revoke.assert_called_once_with(GRANT)

    def cargo(self, error):
        self.enterContext(patch.object(fetcher.prime, 'exchange', return_value={'token': GRANT}))
        self.enterContext(patch.object(fetcher.prime, 'read_config', return_value=json.dumps({'dl': URL})))
        self.enterContext(patch.object(fetcher.prime, 'seed'))
        return self.enterContext(patch.object(subprocess, 'run', side_effect=error))

    def test_cargo(self):
        raw = ('oldCanary\n' + 'x\n' * 6 + 'a' * 1000 + ' ' + LEAKS + '\nlocked mismatch').encode()
        cargo = self.cargo(subprocess.CalledProcessError(101, [], stderr=raw))
        log = self.check('cargo_fetch', 'CalledProcessError', 'exit=101')
        self.assertIn('locked mismatch', log)
        self.assertLessEqual(len(log.partition('stderr=')[2].strip()), 600)
        self.assertEqual(cargo.call_args.kwargs['stderr'], subprocess.PIPE)
        self.assertEqual(cargo.call_args.kwargs['stdout'], subprocess.DEVNULL)
        self.revoke.assert_called_once_with(GRANT)

    def test_revoke_after_cargo_failure(self):
        self.cargo(RuntimeError('opaqueCanary'))
        self.revoke.side_effect = failure(500)
        log = self.check('grant_revoke', 'HTTPError', 'status=500')
        self.assertIn('stage=cargo_fetch exception=RuntimeError', log)

    def test_readiness(self):
        replies = ['{"value":"oidcCanary"}', '{"api_key":"accessCanary"}']
        error = fetcher.broker.ReadinessError('opaqueCanary', status=503, code='unavailable')
        with patch.object(subprocess, 'run', side_effect=[subprocess.CompletedProcess([], 0, raw + '\n200')
                                                         for raw in replies]), \
                patch.object(fetcher.broker, 'issued_subject', return_value=('orgs/demo', 'subject')), \
                patch.object(fetcher.broker, 'wait_for_identity', side_effect=error):
            log = self.check('access_readiness', 'ReadinessError', 'status=503')
            self.assertIn('url=api.sylphx.com/v1/whoami code=unavailable', log)

    def test_malformed_body_and_revoke_only(self):
        self.cargo(None)
        self.revoke.side_effect = HTTPError('https://host/path?queryCanary', 502, 'reasonCanary', {},
                                           io.BytesIO(b'<html>opaqueCanary</html>'))
        log = self.check('grant_revoke', 'HTTPError', 'status=502 url=host/path')
        self.assertEqual(len(log.splitlines()), 1)
        self.assertTrue(self.revoke.side_effect.closed)

    def test_failed_response_read_and_close_preserve_the_original_error(self):
        class BrokenBody(io.BytesIO):
            def read(self, *args):
                raise OSError("readCanary")

            def close(self):
                super().close()
                raise OSError("closeCanary")

        body = BrokenBody()
        self.cargo(None)
        self.revoke.side_effect = HTTPError('https://host/path', 503, 'reasonCanary', {}, body)
        log = self.check('grant_revoke', 'HTTPError', 'status=503 url=host/path')
        self.assertTrue(body.closed)
        self.assertEqual(len(log.splitlines()), 1)

    def test_all_grants_revoked_in_reverse_order(self):
        self.cargo(subprocess.CalledProcessError(1, [], stderr=b'opaqueGrantCanary secondCanary'))
        fetcher.prime.exchange.side_effect = [{'token': GRANT}, {'token': 'secondCanary'}]
        entries = json.loads(self.env['REGISTRIES'])
        entries.append(dict(entries[0], name='extra', index='sparse+' + URL + 'extra/'))
        self.env['REGISTRIES'] = json.dumps(entries)
        fetcher.prime.read_config.side_effect = [json.dumps({'dl': URL}), json.dumps({'dl': URL + 'extra/'})]
        self.revoke.side_effect = [failure(403), None]
        log = self.check('cargo_fetch', 'CalledProcessError', 'exit=1')
        self.assertIn('stage=grant_revoke', log)
        self.assertEqual([call.args[0] for call in self.revoke.call_args_list], ['secondCanary', GRANT])

    def test_token_families_and_encoded_values(self):
        diagnostics = fetcher.Diagnostics(self.env)
        for prefix in ('ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'github_pat_', 'syl_ci_',
                       'sylphx_', 'eyJ', 'Basic ', 'Bearer ', 'x-access-token:'):
            self.assertNotIn('Canary', diagnostics.clean(prefix + 'Canary'))
        self.assertNotIn('Canary', diagnostics.clean('opaque%47ithubCanary'))
        self.assertNotIn('Canary', diagnostics.clean('Bearer\nCanary\na\nb\nc\nd\ne', tail=True))
