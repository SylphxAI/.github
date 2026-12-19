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
