#!/usr/bin/env python3
"""OIDC -> Access -> Broker exchange. Bounded Access transport retries; no provider-write retries."""
from contextlib import contextmanager
from contextvars import ContextVar
import datetime
import json
import os
import re
import subprocess
import time
from urllib.parse import urlsplit

from access_ready import (
    PROPAGATION_CODES,
    READINESS_MARGIN_SECONDS,
    ReadinessError,
    issued_subject,
    read_identity,
    wait_for_identity,
)


class ExchangeError(Exception):
    pass


_observer = ContextVar('broker_observer', default=None)


@contextmanager
def local_diagnostics(observer):
    """For isolated callers that capture all child output and redact locally."""
    previous = _observer.set(observer)
    try:
        yield
    finally:
        _observer.reset(previous)


def mask(value):
    if _observer.get() is not None:
        _observer.get().remember(value)
        return
    # GitHub workflow-command escaping: a credential cannot inject a command.
    print('::add-mask::' + value.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A'), flush=True)


PROPAGATION_RETRY_SECONDS = 2
ACCESS_ISSUANCE_STAGE = 'Access token issuance'
ACCESS_ISSUANCE_MAX_TIME_SECONDS = 20
ACCESS_ISSUANCE_BACKOFF_SECONDS = (1, 2)
TRANSIENT_CURL_EXITS = frozenset({6, 7, 28, 35, 52, 56, 92})


def request(url, *, stage, token=None, body=None, allow_propagation=False):
    """Secrets travel only on stdin, never argv, URL, stderr or retry logs."""
    observer = _observer.get()
    if observer is not None:
        observer.request(stage)
        if token:
            observer.remember(token)

    def refusal(status, raw, message=None):
        error = ExchangeError(message or f'{stage}: HTTP {status}')
        if observer is not None:
            error.status, error.url, error.body = int(status), url, raw[:65537]
        return error

    config = []
    if token:
        config.append('header = ' + json.dumps('Authorization: Bearer ' + token))
    if body is not None:
        config += ['header = "content-type: application/json"', 'data = ' + json.dumps(json.dumps(body))]
    stdin_payload = '\n'.join(config) + '\n'
    deadline = time.monotonic() + (READINESS_MARGIN_SECONDS if allow_propagation else 0)
    # Only idempotent Access token issuance retries transient transport errors;
    # never retry provider write mutations or non-transient refusals.
    retry_transport = stage == ACCESS_ISSUANCE_STAGE and not allow_propagation
    max_attempts = 1 + len(ACCESS_ISSUANCE_BACKOFF_SECONDS) if retry_transport else 1
    attempt = 1
    while True:
        max_time = ACCESS_ISSUANCE_MAX_TIME_SECONDS if retry_transport else 60
        if allow_propagation:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ExchangeError(f'{stage}: readiness window elapsed')
            max_time = min(60, max(1, remaining))
        # -q must be first: ignore runner curlrc, which could enable redirects or retries.
        args = ['curl', '-q', '-sS', '--max-time', str(max_time), '--url', url,
                '-K', '-', '--write-out', '\n%{http_code}']
        if body is not None:
            args += ['--request', 'POST']
        try:
            result = subprocess.run(args, input=stdin_payload, text=True, capture_output=True, timeout=max_time + 5)
        except subprocess.TimeoutExpired:
            if retry_transport and attempt < max_attempts:
                time.sleep(ACCESS_ISSUANCE_BACKOFF_SECONDS[attempt - 1])
                attempt += 1
                continue
            raise ExchangeError(f'{stage}: transport failure (timeout)') from None
        except (OSError, UnicodeError):
            raise ExchangeError(f'{stage}: transport failure') from None
        if result.returncode:
            raw, _, status = (result.stdout or '').rpartition('\n')
            if re.fullmatch(r'4[0-9]{2}', status):
                raise refusal(status, raw)
            if retry_transport and result.returncode in TRANSIENT_CURL_EXITS and attempt < max_attempts:
                time.sleep(ACCESS_ISSUANCE_BACKOFF_SECONDS[attempt - 1])
                attempt += 1
                continue
            raise ExchangeError(f'{stage}: transport failure (curl_exit={int(result.returncode)})')
        raw, _, status = result.stdout.rpartition('\n')
        if not re.fullmatch(r'[1-5][0-9]{2}', status):
            raise ExchangeError(f'{stage}: invalid HTTP status')
        status_code = int(status)
        if status_code == 200 or (allow_propagation and status_code == 401):
            try:
                data = json.loads(raw)
            except (ValueError, RecursionError):
                data = None
            if status_code == 200:
                if not isinstance(data, dict):
                    raise refusal(200, raw, f'{stage}: invalid JSON object (HTTP 200)')
                return data
            # Only the existing explicit pre-admission propagation rejection is retryable.
            if (isinstance(data, dict) and data.get('code') in PROPAGATION_CODES
                    and time.monotonic() < deadline):
                wait_seconds = min(PROPAGATION_RETRY_SECONDS, max(0, deadline - time.monotonic()))
                if wait_seconds > 0:
                    time.sleep(wait_seconds)
                if time.monotonic() < deadline:
                    continue
        raise refusal(status_code, raw)


def validate(api_url, policy, repository, permissions, read_only):
    url = urlsplit(api_url)
    if url.scheme != 'https' or not url.netloc or url.username or url.password or url.query or url.fragment:
        raise ExchangeError('ordinary HTTPS API endpoint required')
    if not isinstance(policy, str) or not re.fullmatch(r'orgs/[A-Za-z0-9_-]+/trust_policies/[A-Za-z0-9_-]+', policy):
        raise ExchangeError('invalid trust-policy resource')
    if not isinstance(repository, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository) or any(p in ('.', '..') for p in repository.split('/')):
        raise ExchangeError('one owner/name repository required')
    if not isinstance(permissions, dict) or any(not isinstance(k, str) or not re.fullmatch(r'[a-z][a-z_]*', k) or v not in ('read', 'write') for k, v in permissions.items()):
        raise ExchangeError('permissions must be a JSON map of provider permission names to read/write')
    if read_only and (not permissions or any(v != 'read' for v in permissions.values())):
        raise ExchangeError('read-only exchange requires explicit nonempty read permissions')


def access(api_url, ci_name, org=''):
    """Empty org redeems a static [[ci]] declaration; an org ID selects only its github_federation policy."""
    if _observer.get() is not None:
        _observer.get().request('GitHub OIDC request')
    org = org.strip()
    url = os.environ.get('ACTIONS_ID_TOKEN_REQUEST_URL', '')
    token = os.environ.get('ACTIONS_ID_TOKEN_REQUEST_TOKEN', '')
    if not url or not token:
        raise ExchangeError('no Actions OIDC request URL/token: caller must grant id-token: write')
    oidc = request(url + ('&' if '?' in url else '?') + 'audience=sylphx-access', stage='GitHub OIDC request', token=token).get('value')
    if not isinstance(oidc, str) or not oidc:
        raise ExchangeError('GitHub OIDC request returned no token; id-token: write is required')
    mask(oidc)
    body = {'org': org, 'name': ci_name, 'token': oidc} if org else {'name': ci_name, 'token': oidc}
    issued = request(api_url.rstrip('/') + '/v1/access/github/token', stage=ACCESS_ISSUANCE_STAGE, body=body)
    key = issued.get('api_key')
    if not isinstance(key, str) or not key or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise ExchangeError('no Access key: check exact [[ci]] declaration and signed workflow authority')
    mask(key)
    if _observer.get() is not None:
        _observer.get().request('Access readiness')
    issued_org, principal = issued_subject(issued)
    if org and issued_org != 'orgs/' + org:
        raise ExchangeError('issued Access key belongs to another org than access-org; no Broker exchange was sent')
    identity = wait_for_identity(read_identity, key, issued.get('active_after_ms'), api_url)
    if identity.get('org') != issued_org or issued_org + '/principals/' + identity.get('principal', '') != principal:
        raise ExchangeError('issued Access key identity differs from the ready identity; no Broker exchange was sent')
    return key


def exchange(api_url, policy, repository, permissions, read_only=False, ci_name='', app_slug='', key=None, expected_issuer='', expected_connection='', access_org=''):
    validate(api_url, policy, repository, permissions, read_only)
    if not key:
        key = access(api_url, ci_name or policy.rsplit('/', 1)[1], access_org)
    method = 'exchangeReadToken' if read_only else 'exchangeToken'
    body = {'repositories': [repository]}
    if permissions:
        body['permissions'] = permissions
    result = request(api_url.rstrip('/') + '/v1/' + policy + ':' + method, stage='Broker exchange', token=key, body=body, allow_propagation=True)
    token = result.get('token')
    if not isinstance(token, str) or not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ExchangeError('no installation token from Broker')
    mask(token)
    if any(not isinstance(result.get(field), str) for field in ('issuer', 'connection', 'token_exchange', 'expire_time')):
        raise ExchangeError('Broker credential metadata is absent or malformed')
    if (result.get('repositories') != [repository]
            or not isinstance(result.get('permissions'), dict)
            or not result['permissions']
            or (permissions and result['permissions'] != permissions
                and ('metadata' in permissions
                     or result['permissions'] != {**permissions, 'metadata': 'read'}))
            or (read_only and any(v != 'read' for v in result['permissions'].values()))
            or not re.fullmatch(r'github-apps/[1-9][0-9]*', result.get('issuer', ''))
            or not re.fullmatch(re.escape(policy) + r'/token_exchanges/[A-Za-z0-9_-]+', result['token_exchange'])
            or not re.fullmatch(re.escape(policy.split('/trust_policies/')[0]) + r'/connections/[A-Za-z0-9_-]+', result['connection'])):
        raise ExchangeError('Broker credential metadata does not match the exact requested grant')
    if (expected_issuer and result['issuer'] != expected_issuer) or (expected_connection and result['connection'] != expected_connection):
        raise ExchangeError('Broker issuer or Connection differs from the caller pin')
    try:
        expiry = datetime.datetime.fromisoformat(result['expire_time'].replace('Z', '+00:00'))
        ttl = (expiry - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
        if not 0 < ttl <= 3660:
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise ExchangeError('Broker credential expiry is absent or invalid') from None
    if app_slug:
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', app_slug):
            raise ExchangeError('invalid app-slug')
        app = request('https://api.github.com/apps/' + app_slug, stage='GitHub App slug lookup', token=token)
        if app.get('slug') != app_slug or type(app.get('id')) is not int or str(app['id']) != result['issuer'].split('/')[1]:
            raise ExchangeError('GitHub App slug lookup: App slug or ID does not match the Broker issuer')
    result['app-slug'] = app_slug
    return result
