import datetime
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

SHARED = Path(__file__).resolve().parents[1] / '.github/actions/_shared'
SPEC = importlib.util.spec_from_file_location('broker', SHARED / 'broker.py')
broker = importlib.util.module_from_spec(SPEC)
with patch.object(sys, 'path', [str(SHARED), *sys.path]):
    SPEC.loader.exec_module(broker)


class BrokerExchangeTests(unittest.TestCase):
    api = 'https://broker.example'
    policy = 'orgs/example/trust_policies/test'
    repo = 'example/index'
    slug = 'sylphx-ai'
    token = 'ghs_test_secret'
    permissions = {'contents': 'write'}

    def reply(self, body, status=200):
        return subprocess.CompletedProcess([], 0, f'{json.dumps(body)}\n{status}', 'secret stderr')

    def exchange(self, github_reply):
        grant = self.reply(dict(
            token=self.token, issuer='github-apps/1299545', connection='orgs/example/connections/c',
            token_exchange=self.policy + '/token_exchanges/x', repositories=[self.repo],
            permissions=self.permissions, expire_time=(datetime.datetime.now(datetime.timezone.utc)
                                                      + datetime.timedelta(minutes=5)).isoformat(),
        ))
        with patch.object(broker, 'mask'), patch.object(broker.subprocess, 'run', side_effect=[grant, github_reply]) as run:
            result = broker.exchange(self.api, self.policy, self.repo, self.permissions, key='access-key', app_slug=self.slug)
        return result, run.call_args_list

    def test_slug_lookup_is_authenticated_pinned_get_without_redirects(self):
        result, calls = self.exchange(self.reply({'slug': self.slug, 'id': 1299545}))
        self.assertEqual(result['app-slug'], self.slug)
        self.assertEqual(len(calls), 2)
        args = calls[1].args[0]
        self.assertEqual(args[:2], ['curl', '-q'])
        self.assertEqual(args[args.index('--url') + 1], 'https://api.github.com/apps/sylphx-ai')
        for forbidden in ('-L', '--location', '--location-trusted', '--request', self.token):
            self.assertNotIn(forbidden, args)
        self.assertEqual(calls[1].kwargs['input'], f'header = "Authorization: Bearer {self.token}"\n')
        self.assertNotIn(self.token, calls[0].kwargs['input'])

    def test_wrong_slug_or_id_is_rejected(self):
        for app in ({'slug': 'other', 'id': 1299545}, {'slug': self.slug, 'id': 123}):
            with self.subTest(app=app), self.assertRaisesRegex(broker.ExchangeError, '^GitHub App slug lookup:'):
                self.exchange(self.reply(app))

    def test_slug_refusal_or_redirect_is_safe(self):
        for status in (302, 403):
            reply = subprocess.CompletedProcess([], 0, f'not JSON: reflected {self.token}\n{status}', self.token)
            with self.subTest(status=status), self.assertRaises(broker.ExchangeError) as caught:
                self.exchange(reply)
            self.assertEqual(str(caught.exception), f'GitHub App slug lookup: HTTP {status}')

    def test_access_and_broker_refusals_do_not_leak_or_retry(self):
        for stage, status in (('Access token issuance', 403), ('Broker exchange', 401)):
            with self.subTest(stage=stage), patch.object(broker.subprocess, 'run', return_value=self.reply(
                    {'code': f'unknown {self.token}', 'token': self.token}, status)) as run:
                with self.assertRaises(broker.ExchangeError) as caught:
                    broker.request(self.api, stage=stage, body={'token': self.token}, allow_propagation=status == 401)
                self.assertEqual(str(caught.exception), f'{stage}: HTTP {status}')
                run.assert_called_once()

    def test_access_issuance_retries_transient_curl_exits_and_succeeds(self):
        for exit_code in (6, 7, 28, 35, 52, 56, 92):
            failure = subprocess.CompletedProcess([], exit_code, f'partial {self.token}\n000', f'secret stderr {self.token}')
            success = self.reply({'api_key': 'syl_ci_key'})
            with self.subTest(exit_code=exit_code), \
                    patch.object(broker.subprocess, 'run', side_effect=[failure, failure, success]) as run, \
                    patch.object(broker.time, 'sleep') as sleep:
                result = broker.request(self.api, stage='Access token issuance', body={'token': self.token})
            self.assertEqual(result, {'api_key': 'syl_ci_key'})
            self.assertEqual(run.call_count, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
            for call in run.call_args_list:
                args = call.args[0]
                self.assertEqual(args[args.index('--max-time') + 1], '20')
                self.assertEqual(call.kwargs['timeout'], 25)
                self.assertEqual(call.kwargs['input'], run.call_args_list[0].kwargs['input'])
        with patch.object(broker.subprocess, 'run', side_effect=[
            subprocess.TimeoutExpired(['curl', self.token], 25),
            self.reply({'api_key': 'syl_ci_key'}),
        ]) as run, patch.object(broker.time, 'sleep') as sleep:
            result = broker.request(self.api, stage='Access token issuance', body={'token': self.token})
        self.assertEqual(result, {'api_key': 'syl_ci_key'})
        self.assertEqual(run.call_count, 2)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1])

    def test_access_issuance_exhausted_transient_exits_fail_closed_with_sanitized_code(self):
        for exit_code in (6, 7, 28, 35, 52, 56, 92):
            failure = subprocess.CompletedProcess([], exit_code, f'reflected {self.token}\n000', f'secret stderr {self.token}')
            with self.subTest(exit_code=exit_code), \
                    patch.object(broker.subprocess, 'run', return_value=failure) as run, \
                    patch.object(broker.time, 'sleep') as sleep:
                with self.assertRaises(broker.ExchangeError) as caught:
                    broker.request(self.api, stage='Access token issuance', body={'token': self.token})
            self.assertEqual(run.call_count, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
            self.assertEqual(str(caught.exception), f'Access token issuance: transport failure (curl_exit={exit_code})')
            self.assertNotIn(self.token, str(caught.exception))
            self.assertNotIn('secret stderr', str(caught.exception))
        with patch.object(broker.subprocess, 'run', side_effect=subprocess.TimeoutExpired(['curl', self.token], 25)) as run, \
                patch.object(broker.time, 'sleep') as sleep:
            with self.assertRaises(broker.ExchangeError) as caught:
                broker.request(self.api, stage='Access token issuance', body={'token': self.token})
        self.assertEqual(run.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        self.assertEqual(str(caught.exception), 'Access token issuance: transport failure (timeout)')
        self.assertNotIn(self.token, str(caught.exception))

    def test_non_transient_exits_and_http_4xx_never_retry_on_access_issuance(self):
        for exit_code in (1, 3, 22, 47, 60, 63):
            failure = subprocess.CompletedProcess([], exit_code, f'reflected {self.token}\n000', f'secret stderr {self.token}')
            with self.subTest(exit_code=exit_code), \
                    patch.object(broker.subprocess, 'run', return_value=failure) as run, \
                    patch.object(broker.time, 'sleep') as sleep:
                with self.assertRaises(broker.ExchangeError) as caught:
                    broker.request(self.api, stage='Access token issuance', body={'token': self.token})
            run.assert_called_once()
            sleep.assert_not_called()
            self.assertEqual(str(caught.exception), f'Access token issuance: transport failure (curl_exit={exit_code})')
            self.assertNotIn(self.token, str(caught.exception))
            self.assertNotIn('secret stderr', str(caught.exception))
        for status, exit_code in ((401, 0), (403, 0), (401, 28), (403, 56)):
            refusal = subprocess.CompletedProcess([], exit_code, f'reflected {self.token}\n{status}', f'secret stderr {self.token}')
            with self.subTest(status=status, exit_code=exit_code), \
                    patch.object(broker.subprocess, 'run', return_value=refusal) as run, \
                    patch.object(broker.time, 'sleep') as sleep:
                with self.assertRaises(broker.ExchangeError) as caught:
                    broker.request(self.api, stage='Access token issuance', body={'token': self.token})
            run.assert_called_once()
            sleep.assert_not_called()
            self.assertEqual(str(caught.exception), f'Access token issuance: HTTP {status}')
            self.assertNotIn(self.token, str(caught.exception))
            self.assertNotIn('secret stderr', str(caught.exception))
        for exc in (OSError(self.token), UnicodeError(self.token)):
            with self.subTest(exc=type(exc).__name__), \
                    patch.object(broker.subprocess, 'run', side_effect=exc) as run, \
                    patch.object(broker.time, 'sleep') as sleep:
                with self.assertRaises(broker.ExchangeError) as caught:
                    broker.request(self.api, stage='Access token issuance', body={'token': self.token})
            run.assert_called_once()
            sleep.assert_not_called()
            self.assertEqual(str(caught.exception), 'Access token issuance: transport failure')
            self.assertNotIn(self.token, str(caught.exception))

    def test_non_issuance_stages_never_retry_transient_curl_exits(self):
        for stage, allow_propagation in (
            ('GitHub OIDC request', False),
            ('Broker exchange', False),
            ('Broker exchange', True),
            ('GitHub App slug lookup', False),
        ):
            for exit_code in (7, 28, 35, 56):
                failure = subprocess.CompletedProcess([], exit_code, f'reflected {self.token}\n000', f'secret stderr {self.token}')
                with self.subTest(stage=stage, allow_propagation=allow_propagation, exit_code=exit_code), \
                        patch.object(broker.subprocess, 'run', return_value=failure) as run, \
                        patch.object(broker.time, 'sleep') as sleep:
                    with self.assertRaises(broker.ExchangeError) as caught:
                        broker.request(self.api, stage=stage, token=self.token, body={'token': self.token},
                                       allow_propagation=allow_propagation)
                run.assert_called_once()
                sleep.assert_not_called()
                args = run.call_args.args[0]
                self.assertEqual(args[args.index('--max-time') + 1], '60')
                self.assertEqual(str(caught.exception), f'{stage}: transport failure (curl_exit={exit_code})')
                self.assertNotIn(self.token, str(caught.exception))
                self.assertNotIn('secret stderr', str(caught.exception))
