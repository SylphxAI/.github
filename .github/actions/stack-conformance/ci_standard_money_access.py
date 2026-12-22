"""Closed forms for the shared Money actions and Access verification matrix."""
import re

APPLY = 'money-catalogue-apply'
VERIFY = 'money-access-verify'
_ACTION = re.compile(r'SylphxAI/\.github/\.github/actions/(money-catalogue-apply|money-access-verify)@[0-9a-f]{40}')
_CHECKOUT = re.compile(r'actions/checkout@[0-9a-f]{40}')
_PREFIX = r'[a-z0-9][a-z0-9-]{0,62}'
_ENV = re.compile(r'(orgs/org_[a-z0-9]+/projects/prj_[a-z0-9]+)/envs/env_[a-z0-9]+')
_SCOPES = 'billing:read,billing:write,billing:licence_keys.approve'


def action(step):
    uses = step.get('uses')
    match = isinstance(uses, str) and _ACTION.fullmatch(uses)
    return match.group(1) if match else None


def valid_steps(steps):
    if not isinstance(steps, list) or len(steps) not in (1, 2) or not all(isinstance(s, dict) for s in steps):
        return False
    if len(steps) == 2:
        checkout = steps[0]
        if (set(checkout) - {'name', 'uses', 'with'} or not isinstance(checkout.get('uses'), str)
                or not _CHECKOUT.fullmatch(checkout['uses']) or not isinstance(checkout.get('with'), dict)
                or set(checkout['with']) != {'persist-credentials'} or checkout['with']['persist-credentials'] is not False):
            return False
    return action(steps[-1]) == VERIFY and set(steps[-1]) <= {'name', 'uses'}


def bindings(job, refusal):
    """Return canonical (prefix, preview, production, other) or None on any deviation."""
    if set(job) - {'name', 'if', 'runs-on', 'timeout-minutes', 'permissions', 'strategy', 'env', 'steps', 'needs'}:
        return None
    if refusal and 'needs' in job:
        return None
    if job.get('runs-on') not in ('ubuntu-latest', 'sylphx-linux-control') or not valid_steps(job.get('steps')):
        return None
    strategy = job.get('strategy')
    if not isinstance(strategy, dict) or set(strategy) != {'fail-fast', 'matrix'} or strategy['fail-fast'] is not False:
        return None
    matrix = strategy['matrix']
    if not isinstance(matrix, dict) or set(matrix) != {'include'}:
        return None
    rows = matrix['include']
    if not isinstance(rows, list) or len(rows) != 2 or not all(isinstance(row, dict) for row in rows):
        return None
    fields = {'declaration', 'environment', 'other_environment'}
    if 'scopes' in rows[0]:
        fields.add('scopes')
    if any(set(row) != fields or not all(isinstance(v, str) for v in row.values())
           or row.get('scopes', _SCOPES) != _SCOPES for row in rows):
        return None
    preview, production = sorted(rows, key=lambda row: row['declaration'].endswith('-production'))
    match = re.fullmatch(f'({_PREFIX})-money-catalogue-preview', preview['declaration'])
    if not match or production['declaration'] != match[1] + '-money-catalogue-production':
        return None
    a, b = preview['environment'], production['environment']
    if a == b or a != production['other_environment'] or b != preview['other_environment']:
        return None
    first, second = _ENV.fullmatch(a), _ENV.fullmatch(b)
    if not first or not second or first[1] != second[1]:
        return None
    env = job.get('env')
    if not isinstance(env, dict) or not isinstance(other := env.get('OTHER_REPOSITORY_DECLARATION'), str):
        return None
    if not re.fullmatch(f'{_PREFIX}-money-catalogue-preview', other) or other == preview['declaration']:
        return None
    expected = {
        'ACCESS_NAME': '${{ matrix.declaration }}',
        'EXPECTED_ENVIRONMENT': '${{ matrix.environment }}',
        'OTHER_ENVIRONMENT': '${{ matrix.other_environment }}',
        'EXPECTED_SCOPES': '${{ matrix.scopes }}' if 'scopes' in fields else _SCOPES,
        'EXPECTED_REF': 'refs/heads/main',
        'OTHER_REPOSITORY_DECLARATION': other,
    }
    if refusal:
        expected['EXPECT_REFUSAL'] = 'true'
    return (match[1], a, b, other) if env == expected else None
