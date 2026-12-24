#!/usr/bin/env python3
"""Check the proposed workflow tree as data, outside the evaluated repository."""
import hashlib
import json
from pathlib import Path
import re
import sys

import yaml

from merge_lane import JSONValue, RUNNER_SELECT_OUTPUT, expression
from reusable_runner_spend import literal_self_hosted


# Exact remote workflow@SHA references audited outside the shared library.
# Publish neither private repository names nor their paths here.
REVIEWED = set((Path(__file__).resolve().parents[1] / 'policy/runner-spend-pins.txt').read_text().split())
PLANNER = re.compile(r'SylphxAI/\.github/\.github/actions/runner-select@(?:main|1f467d009164ee4052106ddced749c745abb24da)')
WORKFLOW = re.compile(r'\.github/workflows/[\w.-]+\.ya?ml')


class Loader(yaml.BaseLoader):
    """Keep scalars (including on) intact; reject shadowed mapping entries."""
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value) or len({key.lower() for key in result}) != len(result):
            raise ValueError('duplicate key')
        return result


def context(jobs):
    values = {'github.event.repository.visibility': {'private', None}}
    for name, job in jobs.items():
        planners = {step.get('id') for step in job.get('steps', [])
                    if PLANNER.fullmatch(step.get('uses', ''))
                    and set(step.get('with', {})) <= {'event-name'}}
        for key, value in job.get('outputs', {}).items():
            match = RUNNER_SELECT_OUTPUT.fullmatch(value.strip())
            if match and match[1] in planners:
                size = match[2].removeprefix('runner-')
                values[f'needs.{name}.outputs.{key}'] = {f'sylphx-linux-{size}'}
    return values


def sovereign(value):
    if isinstance(value, JSONValue):
        value = json.loads(value.source)
    if isinstance(value, list):
        return 'self-hosted' in value or any(literal_self_hosted(v) for v in value)
    return literal_self_hosted(value) or value == 'sylphx-flint-private-proof'


def safe(selector, values, matrix=None):
    if isinstance(selector, dict):
        selector = selector.get('labels')
    if not isinstance(selector, str):
        return sovereign(selector)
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
            elif not sovereign(json.loads(runner)):
                return False
        return True
    # This exact fallback can only raise a JSON parse error, never supply a runner.
    if selector == ("${{ (inputs.runs-on == '' || inputs.runs-on == 'sylphx-linux-standard') && "
                    "'sylphx-linux-standard' || fromJSON(format('unsupported runs-on {0}', inputs.runs-on)) }}"):
        return True
    # Do not evaluate user-controlled format strings.
    if re.search(r'\bformat\s*\(', selector, re.I) or len(selector) > 2048:
        return False
    outcomes = expression(selector, values)
    return bool(outcomes) and all(sovereign(v) for v in outcomes)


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


def findings(files):
    for path, text in files.items():
        jobs = yaml.load(text, Loader=Loader)['jobs']
        values = context(jobs)
        for name, job in jobs.items():
            if 'uses' in job:
                ok = trusted_call(job['uses'], files) and 'runs-on' not in job
                # The shared library constrains its own inputs in the caller's
                # visibility. Other reviewed pins may forward labels unchanged.
                if not job['uses'].startswith('SylphxAI/.github/'):
                    for key, value in job.get('with', {}).items():
                        if key.lower() in ('runner', 'runs-on', 'runner-label', 'runner_label'):
                            ok = ok and safe(value, values)
            else:
                ok = safe(job.get('runs-on'), values, job.get('strategy', {}).get('matrix'))
            if not ok:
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


if __name__ == '__main__':
    errors = list(findings(read_tree(Path(sys.argv[1]))))
    print('\n'.join(errors) if errors else 'Private runner spend: PASS')
    sys.exit(bool(errors))
