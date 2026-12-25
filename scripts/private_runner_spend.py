#!/usr/bin/env python3
"""Check the proposed workflow tree as data, outside the evaluated repository."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

from merge_lane import (DEVICE_LABELS, JSONValue, MERGE_LABEL, SIZE_LABELS, UNKNOWN, events, expression,
                        linux_label_problem, runner_select_outputs)


# Exact remote workflow@SHA references audited outside the shared library.
# Publish neither private repository names nor their paths here.
REVIEWED = set((Path(__file__).resolve().parents[1] / 'policy/runner-spend-pins.txt').read_text().split())
WORKFLOW = re.compile(r'\.github/workflows/[\w.-]+\.ya?ml')


class Loader(yaml.BaseLoader):
    """Keep scalars (including on) intact; reject shadowed mapping entries."""
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value) or len({key.lower() for key in result}) != len(result):
            raise ValueError('duplicate key')
        return result


def context(jobs, event):
    values = {'github.event.repository.visibility': {'private', 'internal', None},
              'github.event_name': {event}}
    values.update(runner_select_outputs(jobs, values))
    return values


def sovereign(value, event):
    if isinstance(value, JSONValue):
        value = json.loads(value.source)
    labels = value if isinstance(value, list) else [value]
    if not all(isinstance(v, str) for v in labels):
        return False
    if linux_label_problem(labels, event, private=True):
        return False
    return ('self-hosted' in labels or 'sylphx-flint-private-proof' in labels or
            MERGE_LABEL in labels or bool((SIZE_LABELS | DEVICE_LABELS).intersection(labels)))


def safe(selector, values, matrix=None):
    event, = values['github.event_name']
    if isinstance(selector, dict):
        selector = selector.get('labels')
    if isinstance(selector, list):
        # A required device capability still proves self-hosting, but an
        # additional, computed Linux label must not select a retired pool.
        for item in selector:
            if not isinstance(item, str) or re.search(r'\bformat\s*\(', item, re.I) or len(item) > 2048:
                return False
            if linux_label_problem(expression(item, values), event, private=True):
                return False
        return sovereign(selector, event)
    if not isinstance(selector, str):
        return False
    selector = selector.strip()
    if selector == '${{ fromJSON(matrix.runner) }}':
        if not isinstance(matrix, dict) or set(matrix) != {'include'} or not matrix['include']:
            return False
        for row in matrix['include']:
            runner = row.get('runner', '')
            output = re.fullmatch(r'\$\{\{\s*toJSON\((needs\.[\w-]+\.outputs\.[\w-]+)\)\s*\}\}', runner)
            if output:
                if output[1] not in values:
                    return False
            elif not sovereign(json.loads(runner), event):
                return False
        return True
    # This exact fallback can only raise a JSON parse error, never supply a runner.
    if selector == ("${{ (inputs.runs-on == '' || inputs.runs-on == 'sylphx-linux-standard') && "
                    "'sylphx-linux-standard' || fromJSON(format('unsupported runs-on {0}', inputs.runs-on)) }}"):
        return event != 'merge_group'
    # Do not evaluate user-controlled format strings.
    if re.search(r'\bformat\s*\(', selector, re.I) or len(selector) > 2048:
        return False
    outcomes = expression(selector, values)
    return bool(outcomes) and all(sovereign(v, event) for v in outcomes)


def trusted_call(use, files):
    if use.startswith('./'):
        return WORKFLOW.fullmatch(use[2:]) and Path(use).name in files
    if use.startswith('SylphxAI/.github/') and use.endswith('@main'):
        # Every workflow_call in this library is independently checked in CI.
        return WORKFLOW.fullmatch(use.removeprefix('SylphxAI/.github/').removesuffix('@main'))
    if use in ('Cubeage/.github/.github/workflows/stack-conformance.yml@main',
               'Cubeage/.github/.github/workflows/keel-pin-check.yml@main'):
        return True
    return hashlib.sha256(use.encode()).hexdigest() in REVIEWED


def safe_job(job, values, files):
    if 'uses' not in job:
        return safe(job.get('runs-on'), values, job.get('strategy', {}).get('matrix'))
    use = job['uses']
    if not trusted_call(use, files) or 'runs-on' in job:
        return False
    # The shared library constrains its own inputs in the caller's visibility.
    # Other reviewed pins may forward labels unchanged.
    return use.startswith('SylphxAI/.github/') or all(
        safe(value, values) for key, value in job.get('with', {}).items()
        if key.lower() in ('runner', 'runs-on', 'runner-label', 'runner_label'))


def findings(files):
    for path, text in files.items():
        document = yaml.load(text, Loader=Loader)
        jobs = document['jobs']
        triggers = events(document) or {None}
        if 'workflow_call' in triggers:
            # A caller can supply any event. Check both lane choices and also
            # require a spend proof with the inherited event left unconstrained.
            triggers.update(('merge_group', UNKNOWN))
        contexts = [context(jobs, event) for event in triggers]
        for name, job in jobs.items():
            if not all(safe_job(job, values, files) for values in contexts):
                yield f'{ascii(path)}: jobs.{ascii(name)}: cannot prove self-hosted runner selection'


def read_tree(root):
    directory = root / '.github/workflows'
    if directory.parent.is_symlink() or directory.is_symlink():
        raise ValueError('workflow tree must not be a symlink')
    files = {}
    for path in directory.glob('*'):
        if path.suffix.lower() in ('.yml', '.yaml'):
            if path.is_symlink():
                raise ValueError('workflow must not be a symlink')
            files[path.name] = path.read_text()
    return files


def commit_workflows(repo, sha):
    """One read at the event SHA; no consumer checkout or submodule handling."""
    owner, name = repo.split('/')
    query = """query($owner: String!, $name: String!, $sha: GitObjectID!,
                     $github: String!, $workflows: String!) {
      repository(owner: $owner, name: $name) {
        object(oid: $sha) { ... on Commit { oid } }
        github: object(expression: $github) { __typename }
        workflows: object(expression: $workflows) {
          ... on Tree { entries { name mode object { ... on Blob { isTruncated text } } } }
        }
      }
    }"""
    data = json.loads(subprocess.check_output([
        'gh', 'api', 'graphql', '-f', 'query=' + query, '-f', 'owner=' + owner, '-f', 'name=' + name,
        '-f', 'sha=' + sha, '-f', 'github=' + sha + ':.github', '-f', 'workflows=' + sha + ':.github/workflows',
    ], timeout=60))
    source = data['data']['repository']
    if data.get('errors') or source['object']['oid'] != sha:
        raise ValueError('cannot confirm evaluated commit')
    if source['github'] is not None and source['github']['__typename'] != 'Tree':
        raise ValueError('.github must be a directory')
    if source['workflows'] is None:
        return {}
    entries = source['workflows']['entries']
    if len(entries) >= 1000:
        raise ValueError('cannot confirm complete workflow listing')
    files = {}
    for entry in entries:
        name = entry['name']
        if name.lower().endswith(('.yml', '.yaml')):
            blob = entry['object']
            if (entry['mode'] not in (0o100644, 0o100755) or name in files or
                    blob['isTruncated'] or blob['text'] is None):
                raise ValueError('expected complete regular workflow files')
            files[name] = blob['text']
    return files


if __name__ == '__main__':
    if sys.argv[1] == '--event-commit':
        tree = commit_workflows(os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_SHA'])
    else:
        tree = read_tree(Path(sys.argv[1]))
    errors = list(findings(tree))
    print('\n'.join(errors) if errors else 'Private runner spend: PASS')
    sys.exit(bool(errors))
