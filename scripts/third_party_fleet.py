#!/usr/bin/env python3
"""Private fleet ledger. Run with python3 -I and existing read-only gh + Git access."""

import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.github/actions/stack-conformance'))
import third_party as policy


def run(*args, cwd=None, data=None):
    return subprocess.check_output(args, cwd=cwd, input=data, stderr=subprocess.DEVNULL)


def inventory():
    active = {}
    archived = set()
    for org in policy.ORGS:
        pages = run('gh', 'api', '--paginate', '--slurp', f'orgs/{org}/repos?type=all&per_page=100')
        rows = [row for page in json.loads(pages) for row in page]
        if not rows:
            raise ValueError('missing organization')
        for row in rows:
            repo = row['full_name']
            if not re.fullmatch(org + r'/[A-Za-z0-9._-]+', repo) or repo in active or repo in archived:
                raise ValueError('invalid inventory')
            if row['archived']:
                archived.add(repo)
            else:
                active[repo] = row['default_branch']
    return active, archived


def snapshot(directory, sha):
    def git(*args, data=None):
        return run('git', *args, cwd=directory, data=data)

    files = {}
    for entry in git('ls-tree', '-rz', sha).decode().split('\0')[:-1]:
        meta, path = entry.split('\t', 1)
        mode, _, oid = meta.split()
        if policy.manifest(path):
            if mode not in ('100644', '100755'):
                raise ValueError('unsupported manifest entry')
            files[path] = oid
    blobs = {}
    if files:
        batch = ''.join(oid + '\n' for oid in sorted(set(files.values()))).encode()
        # Batch materialize missing manifest blobs only. No checkout or filters.
        if git('remote').strip():
            git('-c', 'fetch.negotiationAlgorithm=noop', 'fetch', '-q', '--no-tags',
                '--no-write-fetch-head', '--stdin', 'origin', data=batch)
        raw = git('cat-file', '--batch', data=batch)
        pos = 0
        for oid in batch.decode().splitlines():
            end = raw.index(b'\n', pos)
            size = int(raw[pos:end].split()[-1])
            blobs[oid] = raw[end + 1:end + 1 + size].decode()
            pos = end + 2 + size
    counts = policy.count({path: blobs[oid] for path, oid in files.items()})
    return dict(sha=sha, manifests=len(files), declarations=dict(counts), edges=policy.totals(counts))


def scan(item):
    repo, branch = item
    with tempfile.TemporaryDirectory() as directory:
        run('git', 'clone', '-q', '--bare', '--depth=1', '--filter=blob:none', '--no-tags',
            f'https://github.com/{repo}.git', directory)
        refs = run('git', 'for-each-ref', '--format=%(objectname)', 'refs/heads', cwd=directory)
        if not refs:
            # Distinguish an empty repository from a missing default branch.
            if run('git', 'ls-remote', '--heads', 'origin', cwd=directory):
                raise ValueError('missing default branch')
            return repo, dict(sha=None, manifests=0, declarations={}, edges=policy.totals({}))
        sha = run('git', 'rev-parse', '--verify', 'refs/heads/' + branch, cwd=directory).decode().strip()
        return repo, snapshot(directory, sha)


def summary(rows):
    edges, tier = Counter(), Counter()
    names = set()
    for row in rows.values():
        names.update(row['declarations'])
        edges.update(row['edges'])
        tier.update(policy.TIER_A.intersection(row['declarations']))
    return dict(repos=len(rows), with_edges=sum(bool(row['declarations']) for row in rows.values()),
                unique=policy.totals(names), edges=dict(edges), total=edges.total(),
                tier_a={key: tier[key] for key in policy.TIER_A}, tier_a_total=tier.total(),
                declarations=sum(sum(row['declarations'].values()) for row in rows.values()))


def compare(before, after):
    changes = {}
    for repo in before.keys() | after.keys():
        old, new = (rows.get(repo, {}) for rows in (before, after))
        a, b = (Counter(row.get('declarations', {})) for row in (old, new))
        changes[repo] = dict(before=old.get('edges'), after=new.get('edges'),
                             from_sha=old.get('sha'), to_sha=new.get('sha'),
                             added=dict(b - a), removed=dict(a - b))
    return dict(before=summary(before), after=summary(after), changes=changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--seed', action='store_true', help='initial inventory only')
    mode.add_argument('--against', type=Path, help='previous trusted JSON report')
    args = parser.parse_args()
    active, archived = inventory()
    before = json.loads(args.against.read_text())['repositories'] if args.against else None
    if before is not None and (not before or before.keys() - active.keys() - archived):
        raise ValueError('inventory lost repositories')
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        after = dict(pool.map(scan, active.items()))
    report = dict(repositories=after, after=summary(after))
    if before is not None:
        report.update(compare(before, after))
    print(json.dumps(report, sort_keys=True))
    return int(any(change['added'] for change in report.get('changes', {}).values()))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.exit('Incomplete third-party audit: verify inventory, read access and manifest syntax.')
