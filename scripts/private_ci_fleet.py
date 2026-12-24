#!/usr/bin/env python3
"""Read-only private default-branch census. Only aggregate counts go to stdout."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

import audit_optimistic_merge as fleet
import private_runner_spend as spend
import reusable_runner_spend as library

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.github/actions/stack-conformance'))
import ci_standard as standard

POLICY = fleet.load_policy(fleet.DEFAULT_POLICY)
ORG_QUERY = '''query($org:String!, $cursor:String) {
  organization(login:$org) {
    viewerCanAdminister
    active: repositories(privacy:PRIVATE, isArchived:false) { totalCount }
    repositories(first:100, after:$cursor, orderBy:{field:NAME,direction:ASC}) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes { nameWithOwner visibility isArchived defaultBranchRef { target { oid } } }
    }
  }
}'''
CONFIG_QUERY = '''query($owner:String!, $name:String!, $path:String!) {
  repository(owner:$owner, name:$name) {
    object(expression:$path) { ... on Blob { text isTruncated } }
  }
}'''
BASE = 'SylphxAI/.github/.github/'
ACTIONS = {'ci-range', 'tree-verified-check', 'run-store', 'rust-sccache', 'cache-toolchain'}


def api(*args):
    result = json.loads(subprocess.check_output(['gh', 'api', *args], timeout=60, stderr=subprocess.PIPE),
                        parse_float=Decimal)
    if result.get('errors'):
        raise ValueError('incomplete API response')
    return result


def inventory(org):
    """Retain visible rows on failure, but never certify a partial connection."""
    rows, seen, cursors = {}, set(), set()
    private = 0
    count = None
    status = 'incomplete'
    try:
        args = ['graphql', '-f', 'query=' + ORG_QUERY, '-f', 'org=' + org]
        while True:
            owner = api(*args)['data']['organization']
            if owner['viewerCanAdminister'] is not True:
                raise ValueError('cannot confirm org-wide access')
            page = owner['repositories']
            expected = owner['active']['totalCount']
            if count is None:
                count = page['totalCount']
            if type(count) is not int or page['totalCount'] != count:
                raise ValueError('changing inventory')
            for node in page['nodes']:
                repo = node['nameWithOwner']
                if (not re.fullmatch(re.escape(org) + r'/[\w.-]+', repo, re.I) or
                        repo.lower() in seen or node['visibility'] not in ('PUBLIC', 'PRIVATE') or
                        type(node['isArchived']) is not bool):
                    raise ValueError('unexpected inventory row')
                seen.add(repo.lower())
                if node['visibility'] == 'PUBLIC':
                    continue
                private += 1
                if not node['isArchived']:
                    rows[repo] = ((node.get('defaultBranchRef') or {}).get('target') or {}).get('oid')
            info = page['pageInfo']
            if info['hasNextPage'] is False:
                break
            cursor = info['endCursor']
            if (info['hasNextPage'] is not True or not cursor or cursor in cursors
                    or not page['nodes'] or len(seen) >= count):
                raise ValueError('invalid pagination')
            cursors.add(cursor)
            args = args[:5] + ['-f', 'cursor=' + cursor]
        if count == len(seen) and private and type(expected) is int and expected == len(rows):
            # Connection totals alone may be filtered by the caller's token.
            status = 'unconfirmed'
            # Some plans omit owned_private_repos even for owners.
            stats = api('orgs/' + org)
            if stats['public_repos'] == count - private and stats.get('owned_private_repos', private) == private:
                status = 'complete'
    except Exception:
        pass  # No API error text (may include private names) in reports.
    return rows, dict(status=status, listed=len(seen), total=count, private=private, active=len(rows)), seen


def metering(org, active, seen, month):
    """GitHub billing, separate from the runner proof. Never infer zero on missing data."""
    totals = {repo.lower(): Counter() for repo in active}
    year, number = month.split('-')
    items = api(f'organizations/{org}/settings/billing/usage?year={year}&month={number}')['usageItems']
    if not isinstance(items, list) or not items:
        raise ValueError('missing usage')
    for item in items:
        if item['organizationName'].lower() != org.lower() or not item['date'].startswith(month + '-'):
            raise ValueError('wrong scope')
        if not item['product']:
            raise ValueError('missing product')
        if item['product'].lower() != 'actions' or item['unitType'] == 'GigabyteHours':
            continue
        repo = (org + '/' + item['repositoryName']).lower()
        if item['unitType'] != 'Minutes' or repo not in seen:
            raise ValueError('unknown runner attribution')
        for field in ('quantity', 'grossAmount', 'netAmount'):
            amount = Decimal(str(item[field]))
            if not amount.is_finite() or amount < 0:
                raise ValueError('invalid usage')
            if repo in totals:
                totals[repo][field] += amount
    return {repo: dict(minutes=str(c['quantity']), gross_usd=str(c['grossAmount']), net_usd=str(c['netAmount']))
            for repo, c in totals.items()}


def config(repo, sha):
    owner, name = repo.split('/')
    blob = api('graphql', '-f', 'query=' + CONFIG_QUERY, '-f', 'owner=' + owner,
               '-f', 'name=' + name, '-f', 'path=' + sha + ':sylphx.toml')['data']['repository']['object']
    if blob is None:
        return None
    if blob['isTruncated'] is not False or not isinstance(blob['text'], str):
        raise ValueError('unreadable configuration')
    return blob['text']


class Snapshot(dict):
    def read(self, path, **kwargs):
        return self[path]

    def _prefetch(self, paths):
        pass  # Already materialized at one SHA.


def conformance(repo, files, manifest):
    policy = standard.load_policy()
    tree = Snapshot({standard.WORKFLOW_DIR + k: v for k, v in files.items()})
    if manifest is not None:
        tree['sylphx.toml'] = manifest
    cfg, errors = standard._read_sylphx_ci_config(tree, tree)
    mode, allowed, *_, problems = standard._resolve_mode_and_allowlist(repo, cfg, policy, 'enforce')
    errors.extend(problems)
    errors.extend(standard._AL.check_declared_workflows(tree, tree, cfg, policy, mode,
                                                       repository=repo, allowed=allowed))
    if 'ci.yml' in files:
        errors.extend(standard._check_ci_yml_structure(files['ci.yml'], policy))
    else:
        errors.append({'path': 'ci.yml', 'rule': 'missing-ci'})
    return dict(extra=sorted(files.keys() - allowed),
                violations=sorted([e['path'], e['rule']] for e in errors))


def primitives(files):
    """Static uses evidence, not an assertion that a cache hit at runtime."""
    hits = []
    jobs = 0
    for path, text in sorted(files.items()):
        doc = yaml.load(text, Loader=spend.Loader)
        if not doc['jobs'] or not doc.get('on'):
            raise ValueError('missing jobs or trigger')
        for name, job in sorted(doc['jobs'].items()):
            jobs += 1
            use = job.get('uses', '')
            if use.startswith(BASE + 'workflows/') and use.endswith('@main'):
                target = use[len(BASE + 'workflows/'):-5]
                if not re.fullmatch(r'[\w.-]+\.ya?ml', target):
                    raise ValueError('invalid library path')
                called = yaml.load((ROOT / '.github/workflows' / target).read_text(), Loader=library.WorkflowLoader)
                if 'workflow_call' not in library.events(called):
                    raise ValueError('not reusable')
                if target == 'changes.yml':
                    hits.append([path, name, target, 'changes'])
                for inner in called['jobs'].values():
                    for step in inner.get('steps', []):
                        ref = step.get('uses', '')
                        for action in ACTIONS:
                            if ref in (BASE + 'actions/' + action + '@main', './.rust-cache-source/.github/actions/' + action):
                                hits.append([path, name, target, action])
            for step in job.get('steps', []):
                for action in ACTIONS:
                    if step.get('uses') == BASE + 'actions/' + action + '@main':
                        hits.append([path, name, 'direct', action])
    return dict(jobs=jobs, adoption=sorted(hits))


def inspect(item):
    repo, sha = item
    result = dict(sha=sha, source_guard='unknown', status='uninspectable')
    if any(fnmatch.fnmatchcase(repo.lower(), pattern.lower()) for entry in POLICY['exemptions']
           if entry['class'] == 'hands-off' for pattern in entry['repos']):
        return repo, dict(result, status='hands-off')
    try:
        result['stage'] = 'head'
        if not fleet.SHA40.fullmatch(sha or ''):
            return repo, result
        result['stage'] = 'workflow-read'
        files = spend.commit_workflows(repo, sha)
        result.update(workflows=len(files), lines=sum(len(text.splitlines()) for text in files.values()))
        result['stage'] = 'workflow-parse'
        result.update(primitives(files))
        result['stage'] = 'source-guard'
        unsafe = sorted(spend.findings(files))
        result.update(unsafe=unsafe, source_guard='unsafe' if unsafe else 'pass' if files else 'no-workflows')
        result['stage'] = 'conformance'
        result.update(conformance(repo, files, config(repo, sha)))
        del result['stage']
        failed = unsafe or not result['adoption'] or result['extra'] or result['violations']
        result['status'] = 'drift' if failed else 'pass'
    except Exception:
        pass  # Keep completed measurements, never promote unreadable input to a pass.
    return repo, result


def audit():
    month = datetime.now(timezone.utc).strftime('%Y-%m')
    rows, coverage, usage = {}, {}, {}
    for org in sorted(POLICY['orgs']):
        active, coverage[org], seen = inventory(org)
        rows.update(active)
        try:
            usage.update(metering(org, active, seen, month))
            coverage[org]['billing'] = 'measured'
        except Exception:
            coverage[org]['billing'] = 'unknown'
    with ThreadPoolExecutor(max_workers=4) as pool:
        records = dict(pool.map(inspect, sorted(rows.items())))
    for repo, record in records.items():
        record['usage'] = usage.get(repo.lower())
        if record['usage'] is None:
            record['metering'] = 'unknown'
        else:
            record['metering'] = 'drift' if any(map(Decimal, record['usage'].values())) else 'zero'
    totals = {key: sum(Decimal(u[key]) for u in usage.values()) for key in ('minutes', 'gross_usd', 'net_usd')}
    measured = len(usage) == len(records) and all(
        c['billing'] == 'measured' and c['status'] == 'complete' for c in coverage.values())
    results = list(records.values())
    summary = dict(active=len(records), incomplete_orgs=sum(c['status'] != 'complete' for c in coverage.values()),
                   library_violations=len(library.library_findings(ROOT)),
                   status=Counter(r['status'] for r in results), source_guard=Counter(r['source_guard'] for r in results),
                   adoption=Counter(action for r in results for action in {h[-1] for h in r.get('adoption', [])}),
                   extra_workflows=sum(len(r.get('extra', [])) for r in results),
                   with_minutes=sum(Decimal(u['minutes']) > 0 for u in usage.values()),
                   no_adoption=sum(r.get('adoption') == [] for r in results),
                   month_utc=month, measured_repos=len(usage), usage={k: str(v) for k, v in totals.items()},
                   metering='unknown' if not measured or not records else 'drift' if any(totals.values()) else 'zero')
    return dict(summary=summary, coverage=coverage, repositories=records)


def compliant(summary):
    return (summary['active'] > 0 and not summary['incomplete_orgs'] and not summary['library_violations']
            and summary['status']['pass'] == summary['active'] and summary['metering'] == 'zero')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('private_report', type=Path)
    path = parser.parse_args().private_report.resolve()
    if path.is_relative_to(ROOT):
        parser.error('report must be outside the checkout')
    # Silence inherited gh diagnostics too, including those from commit_workflows.
    with open(os.devnull, 'w') as null:
        os.dup2(null.fileno(), 2)
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), 'w') as out:
            report = audit()
            json.dump(report, out, sort_keys=True, indent=2)
        summary = report['summary']
        print(json.dumps(summary, sort_keys=True))
        return int(not compliant(summary))
    except Exception:
        print('Audit failed; check access and private output destination.')
        return 2


if __name__ == '__main__':
    sys.exit(main())
