"""Workflow and job concurrency keys must survive a new commit or rerun."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.github/actions/workflow-lint'))
import contract


def scan(top='', job=''):
    text = ("on: pull_request\n" + top + "jobs:\n  build:\n" + job +
            "    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
            "    steps:\n      - run: echo ${{ github.sha }}\n")
    return contract.scan_workflow('example.yml', text, evaluations=[])


@pytest.mark.parametrize('key', ['run_id', 'run_attempt', 'run_number', 'sha'])
@pytest.mark.parametrize('job', [False, True])
@pytest.mark.parametrize('mapping', [False, True])
def test_unstable_key(key, job, mapping):
    indent = '    ' if job else ''
    group = "ci-${{ github.workflow }}-${{ github.ref || github." + key + " }}"
    block = indent + 'concurrency: ' + ('\n' + indent + '  group: ' if mapping else '') + group + '\n'
    findings = scan(job=block) if job else scan(top=block)
    finding, = findings
    assert finding.line == (4 if job else 2) + mapping
    assert 'github.' + key in finding.problem
    assert '${{ github.workflow }}-${{ github.ref }}' in finding.problem
    assert contract.exit_code(findings, 'report-only') == 1


def test_folded_format_and_index_access():
    findings = scan("concurrency: >-\n  ${{ format('{0}',\n  GitHub['SHA']) }}\n",
                    "    concurrency: \"${{ GITHUB.RUN_ID }}\"\n")
    assert len(findings) == 2


def test_stable_groups_ignore_literals_comments_and_other_fields():
    assert not scan("concurrency:\n  group: ${{ github.workflow }}-${{ github.ref }} # github.sha\n"
                    "  cancel-in-progress: ${{ github.run_attempt == 1 }}\n",
                    "    concurrency: github.run_id-${{ github.event.pull_request.number || 'github.sha' }}\n")


SPLIT = ("${{ github.event_name == 'pull_request' && "
         "format('{0}-pr-{1}', github.workflow, github.event.pull_request.number) || "
         "format('{0}-run-{1}', github.workflow, github.run_id) }}")
CANCEL = "${{ github.event_name == 'pull_request' }}"


def block(group=SPLIT, cancel=CANCEL):
    return f'concurrency:\n  group: {group}\n  cancel-in-progress: {cancel}\n'


def test_pr_supersession_and_independent_queues():
    prefix = 'distribute-${{ inputs.app-id }}-'
    job = ''.join('    ' + line for line in block(prefix + SPLIT).splitlines(True))
    assert not scan(top=block(), job=job)

    def evaluate(event, run, pr=None):
        context = {'github.workflow': {'Ship'}, 'github.event_name': {event},
                   'github.event.pull_request.number': {pr}, 'github.run_id': {run}}
        group, = contract.expression(SPLIT, context)
        cancel, = contract.expression(CANCEL, context)
        return group, cancel

    assert evaluate('pull_request', 1, 7) == evaluate('pull_request', 2, 7) == ('Ship-pr-7', True)
    assert evaluate('pull_request', 3, 8) == ('Ship-pr-8', True)
    # Same workflow/ref: one active and two pending must never share a queue.
    for event in ('merge_group', 'push', 'workflow_dispatch'):
        for run in (7, 8, 9):
            assert evaluate(event, run) == (f'Ship-run-{run}', False)


@pytest.mark.parametrize('top', [
    'concurrency: ' + SPLIT + '\n',
    block(cancel='true'), block(cancel='false'),
    block(SPLIT.replace("'pull_request'", "'push'")),
    block(SPLIT.replace('github.event.pull_request.number', 'github.run_id')),
    block(SPLIT.replace('github.run_id', 'github.sha')),
    block('${{ github.run_attempt }}-' + SPLIT),
    block(SPLIT + '-${{ github.run_id }}'),
])
def test_incomplete_or_unstable_split_still_blocks(top):
    assert contract.exit_code(scan(top=top), 'report-only') == 1
