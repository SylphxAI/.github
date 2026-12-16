"""Dispatch full consumer CI and fast-forward only the exact tested commit."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess as sp
import time

from registry import require


def api(path, body=None):
    command = ['gh', 'api', 'repos/' + os.environ['GITHUB_REPOSITORY'] + '/' + path]
    if body is not None:
        command.extend(['--method', 'POST', '--input', '-'])
    return json.loads(sp.check_output(command, input=json.dumps(body) if body else None, text=True))


def git(*args):
    return sp.check_output(['git', *args], text=True).strip()


def validate(run, repo, workflow, branch, sha, run_id):
    require(run['id'] == run_id and run['head_sha'] == sha and run['head_branch'] == branch
            and run['head_repository']['full_name'] == repo and run['event'] == 'workflow_dispatch'
            and run['path'] == '.github/workflows/' + workflow and run['run_attempt'] == 1,
            'unrelated or rerun workflow')
    if run['status'] != 'completed':
        return False
    require(run['conclusion'] == 'success', 'consumer CI did not pass')
    return True


def aggregate(jobs, required, sha):
    matches = [j for j in jobs if j['name'] == required]
    require(len(matches) == 1 and matches[0]['conclusion'] == 'success', 'missing green aggregate')
    for job in jobs:
        require(job['head_sha'] == sha and job['conclusion'] in ('success', 'skipped'),
                'failed, cancelled or unrelated job')
        if job['conclusion'] == 'skipped':
            continue
        labels = set(job['labels'])
        require(any(re.fullmatch('sylphx-linux-(control|small|standard|large|xlarge|large-kvm)', x)
                    for x in labels) or {'self-hosted', 'macos', 'sylphx', 'standard'} <= labels,
                'unapproved runner: ' + job['name'])


def verify(repo, branch, sha, workflow, required):
    receipt = api(f'actions/workflows/{workflow}/dispatches', {'ref': branch, 'return_run_details': True})
    run_id = receipt['workflow_run_id']
    require(type(run_id) is int and run_id > 0, 'missing dispatch receipt')
    print(f'{workflow} {sha}: run {run_id}', flush=True)
    path = f'actions/runs/{run_id}'
    while not validate(api(path), repo, workflow, branch, sha, run_id):
        time.sleep(45)
    jobs = []
    while True:
        page = api(f'{path}/attempts/1/jobs?per_page=100&page={len(jobs)//100+1}')
        jobs += page['jobs']
        if len(jobs) == page['total_count']:
            break
        require(len(page['jobs']) == 100, 'incomplete jobs receipt')
    aggregate(jobs, required, sha)
    require(validate(api(path), repo, workflow, branch, sha, run_id), 'run changed')


def land(checks, dry_run):
    repo = os.environ['GITHUB_REPOSITORY']
    base = os.environ['GITHUB_SHA']
    require(os.environ['GITHUB_REF'] == 'refs/heads/main' and git('rev-parse', 'HEAD') == base,
            'not dispatched main')
    changes = git('diff', '--name-only', 'HEAD', '--').splitlines()
    if not changes:
        print('Registry pins unchanged')
        return
    for name in changes:
        require((Path(name).name in ('Cargo.toml', 'Cargo.lock') or name in
                ('KEEL_PIN', 'deps/keel.rev', 'deps/keel.version')) and not Path(name).is_symlink()
                and Path(name).is_file(), 'unexpected candidate change: ' + name)
    git('add', '--', *changes)
    git('diff', '--cached', '--check')
    print(git('diff', '--cached', '--stat'))
    if dry_run:
        return
    require(api('git/ref/heads/main')['object']['sha'] == base, 'main advanced')
    git('-c', 'user.name=github-actions[bot]', '-c', 'user.email=41898282+github-actions[bot]@users.noreply.github.com',
        'commit', '-m', 'Advance exact private registry pins')
    sha = git('rev-parse', 'HEAD')
    branch = 'sylphx-repin/' + sha
    ref = 'refs/heads/' + branch
    require(git('rev-parse', 'HEAD^') == base, 'unexpected parent')
    push(repo, sha, ref)
    for check in checks:
        workflow, required = check.split(':', 1)
        verify(repo, branch, sha, workflow, required)
    require(api('git/ref/heads/main')['object']['sha'] == base, 'main advanced during CI')
    require(api('git/ref/heads/' + branch)['object']['sha'] == sha, 'candidate ref changed')
    push(repo, sha, 'refs/heads/main')
    require(api('git/ref/heads/main')['object']['sha'] == sha, 'main readback mismatch')
    print(f'Verified and landed {repo}@{sha}')


def push(repo, sha, ref):
    sp.run(['git', '-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
            'push', 'https://github.com/' + repo + '.git', sha + ':' + ref], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('checks', nargs='+')
    args = parser.parse_args()
    land(args.checks, args.dry_run)
