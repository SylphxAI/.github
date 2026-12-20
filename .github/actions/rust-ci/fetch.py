"""Fetch the lockfile with short-lived Broker grants. Never export tokens to later steps."""
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'prime-private-cargo'))
import prime
import broker


# Redact whole values before taking tails: slicing first can expose a token suffix.
CREDENTIAL = re.compile(
    r'(?i)(?:bearer|basic)\s+\S+|(?:eyJ|gh[pousr]_|github_pat_|syl(?:phx)?[_-]|sx_|sk_)\S*'
    r'|x-access-token[^\s@]*@?|(?:token|secret|password|api[_-]?key)["\x27]*\s*[:=]\s*\S+')


class Diagnostics:
    def __init__(self, env):
        self.stage = 'registry_plan'
        self.secrets = {value for key, value in {**os.environ, **env}.items()
                        if value and re.search('TOKEN|SECRET|PASSWORD|KEY|CREDENTIAL', key, re.I)}

    def remember(self, value):
        self.secrets.add(value)

    def request(self, stage):
        self.stage = {'GitHub OIDC request': 'oidc_request',
                      'Access token issuance': 'access_issuance',
                      'Access readiness': 'access_readiness',
                      'Broker exchange': 'broker_exchange'}[stage]

    def scrub(self, text):
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(secret, '[REDACTED]')
        return text

    def clean(self, text, *, tail=False):
        text = re.sub(r'\x1b\[[0-9;]*m', '', text)
        text = self.scrub(unquote(self.scrub(text)))
        text = re.sub(r'(?i)https?://\S+', '[URL]', text)
        text = CREDENTIAL.sub('[REDACTED]', text)
        if tail:
            text = ' | '.join(text.splitlines()[-6:])
        return ' '.join(text.split()).replace('%', '%25').replace('::', ': :')

    def field(self, name, value):
        # Providers can echo arbitrary credentials, even ones we never received.
        text = self.clean(str(value))
        if name == 'code' and re.fullmatch(r'[A-Z0-9_]{1,64}|[a-z0-9_-]{1,64}', text):
            return text
        safe = set('access denied policy mismatch insufficient permissions missing invalid token '
                   'not found forbidden unauthorized expired repository grant rejected request '
                   'failed bad gateway internal server error service unavailable rate limit '
                   'exceeded authentication required permission refused resource allowed by '
                   'integration for this the is to read write broker exchange'.split())
        return ' '.join(word if word.lower().strip('.,:') in safe else '[REDACTED]'
                        for word in text.split())

    def http(self, exc):
        url = getattr(exc, 'url', '')
        if isinstance(exc, broker.ReadinessError):
            url = 'https://api.sylphx.com/v1/whoami'
        parsed = urlsplit(url)
        endpoint = (parsed.hostname or '') + parsed.path
        detail = ' url=' + self.clean(endpoint).split('?', 1)[0].split('#', 1)[0][:240]
        try:
            if isinstance(exc, broker.ReadinessError):
                body = {'code': exc.code}
            else:
                raw = exc.read(65537) if isinstance(exc, HTTPError) else exc.body
                body = json.loads(raw) if len(raw) <= 65536 else None
            if isinstance(body, dict):
                fields = body.get('error') if isinstance(body.get('error'), dict) else body
                detail += ''.join(f' {key}={self.field(key, fields[key])}'
                                  for key in ('code', 'message', 'error')
                                  if isinstance(fields.get(key), (str, int)))[:200]
        except Exception:
            pass  # No fallback to arbitrary response text.
        return detail

    def report(self, exc):
        # prime.fetch translates HTTPError to SetupError without exposing its body.
        if isinstance(exc, prime.SetupError) and isinstance(exc.__context__, HTTPError):
            exc = exc.__context__
        line = f'::error::Private registry stage={self.stage} exception={type(exc).__name__}'
        try:
            if isinstance(exc, subprocess.CalledProcessError):
                line += f' exit={exc.returncode}'
                raw = exc.stderr or ''
                if isinstance(raw, bytes):
                    raw = raw.decode(errors='replace')
                if raw:
                    line += ' stderr=' + self.clean(raw, tail=True)[-600:]
            elif isinstance(getattr(exc, 'status', None), int):
                line += f' status={exc.status}'
                line += self.http(exc)
        except Exception:
            pass  # Never let malformed diagnostics replace the original failure.
        finally:
            # HTTPError owns a response. Implicit cleanup can log its unredacted reason.
            if isinstance(exc, HTTPError):
                with contextlib.suppress(Exception):
                    exc.close()
        print(line, file=sys.stderr)

    @contextlib.contextmanager
    def reporting(self):
        try:
            yield
        except Exception as exc:
            self.report(exc)
            raise

    def revoke(self, token):
        self.stage = 'grant_revoke'
        with self.reporting():
            revoke(token)


def revoke(token):
    req = Request('https://api.github.com/installation/token', method='DELETE',
                  headers={'Authorization': 'Bearer ' + token})
    with build_opener(prime.NoRedirect).open(req, timeout=30) as reply:
        if reply.status != 204:
            raise HTTPError(req.full_url, reply.status, '', {}, None)


def fetch(env):
    diagnostics = Diagnostics(env)
    # Report before unwinding so cleanup failures cannot hide the fetch failure.
    with contextlib.ExitStack() as cleanup, diagnostics.reporting():
        specs = json.loads(env['REGISTRIES'], object_pairs_hook=prime.unique_object)
        entries = list(prime.plan(specs, {}, env))  # No static tokens.
        for spec, prefix in entries:
            index = spec['index']
            diagnostics.stage = 'broker_exchange'
            with broker.local_diagnostics(diagnostics):
                token = prime.exchange('https://api.sylphx.com', spec['trust-policy'], spec['repository'],
                                       {'contents': 'read'}, read_only=True, ci_name=spec.get('ci-name', ''),
                                       access_org=spec.get('access-org', ''))['token']
            cleanup.callback(diagnostics.revoke, token)
            diagnostics.remember(token)
            diagnostics.stage = 'fetch_index'
            auth = 'Bearer ' + token
            raw = prime.fetch(index, auth)
            download = json.loads(raw)['dl']
            if not download.startswith(index.removeprefix('sparse+')) or '..' in download.split('/'):
                raise prime.SetupError('Download URL outside the trusted index')
            prime.seed(Path(env['CARGO_HOME']), index, raw)
            env[prefix + '_INDEX'] = index
            env[prefix + '_TOKEN'] = auth
            env[prefix + '_CREDENTIAL_PROVIDER'] = 'cargo:token'
        diagnostics.stage = 'cargo_fetch'
        subprocess.run(['cargo', 'fetch', '--locked'], env=env, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.PIPE)


if __name__ == '__main__':
    try:
        fetch(os.environ.copy())
    except Exception:
        sys.exit(1)
