import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import private_runner_spend as policy


def errors(job, **others):
    return list(policy.findings({'ci.yml': yaml.safe_dump({'jobs': {'build': job, **others}})}))


@pytest.mark.parametrize('selector', ['ubuntu-latest', 'windows-2025', 'macos-15', 'xcode-27',
                                      ['ubuntu-24.04'], {'group': 'GitHub Actions', 'labels': 'ubuntu-latest'},
                                      '${{ vars.RUNNER }}', '${{ inputs.runner || \'sylphx-linux-standard\' }}',
                                      "${{ github.event.repository.private == false && 'ubuntu-latest' || 'sylphx-linux-large' }}",
                                      "${{ fromJSON('\"ubuntu-latest\"') }}", "${{ format('ubuntu-{0}', 'latest') }}"])
def test_private_rejects_even_conditional_hosted_capacity(selector):
    assert errors({'runs-on': selector, 'if': 'false'})


def test_shared_visibility_and_missing_payload():
    job = yaml.load(subprocess.check_output(
        ['git', 'show', '4584202dbe272fee3ff4e590164b72fd46461c78:.github/workflows/private-runner-spend.yml'], cwd=ROOT, text=True), Loader=policy.Loader)['jobs']['verify']
    assert not errors(job)
    assert policy.expression(job['runs-on'], {'github.event.repository.visibility': {'public'}}) == {'ubuntu-latest'}
    assert not errors({'runs-on': ['self-hosted', 'macos', 'standard']})
    assert not errors({'runs-on': {'group': '${{ vars.GROUP }}', 'labels': ['self-hosted', '${{ vars.LABEL }}']}})


def test_plan_output_and_matrix_must_be_proven():
    step = {'id': 'r', 'uses': 'SylphxAI/.github/.github/actions/runner-select@main'}
    plan = {'runs-on': 'sylphx-linux-control', 'outputs': {'runner': '${{ steps.r.outputs.standard }}'}, 'steps': [step]}
    rows = [{'runner': '["self-hosted", "windows"]'}, {'runner': '${{ toJSON(needs.plan.outputs.runner) }}'}]
    job = {'runs-on': '${{ fromJSON(matrix.runner) }}', 'strategy': {'matrix': {'include': rows}}}
    assert not errors(job, plan=plan)
    rows.append({'runner': '["macos-latest"]'})
    assert errors(job, plan=plan)
    rows.pop()
    step['with'] = {'repository-visibility': 'public'}
    assert errors(job, plan=plan)


def test_calls_cannot_hide_hosted_jobs():
    assert errors({'uses': 'third-party/library/.github/workflows/build.yml@' + 'a' * 40})
    assert errors({'uses': './.github/workflows/missing.yml'})
    assert errors({'uses': './.github/workflows/ci.yml', 'with': {'runs-on': 'macos-latest'}})
    assert not errors({'uses': 'SylphxAI/.github/.github/workflows/rust-ci.yml@main', 'with': {'runs-on': 'ubuntu-latest'}})


def test_retired_workflow_spend_reviews_are_exact():
    sha = '3bbd7afab21f454b3646cc7f1d8b8e637e146273'
    for path in policy.RETIRED_PATHS:
        if path.startswith('.github/workflows/'):
            prefix = f'SylphxAI/.github/{path}@'
            # The only npm caller is public; no new private spend allowance.
            assert bool(errors({'uses': prefix + sha, 'with': {'runner': 'ubuntu-latest'}})) == path.endswith('/publish-npm.yml')
            assert errors({'uses': prefix + 'main'})
            assert errors({'uses': prefix + 'a' * 40})
    assert errors({'uses': 'SylphxAI/.github/.github/workflows/other.yml@' + sha})


def test_shadowed_jobs_and_symlinks_are_not_ignored(tmp_path):
    with pytest.raises(ValueError):
        list(policy.findings({'ci.yml': 'jobs: {}\nJobs: {}'}))
    workflows = tmp_path / '.github/workflows'
    workflows.mkdir(parents=True)
    (workflows / 'ci.yaml').symlink_to(tmp_path / 'outside')
    with pytest.raises(ValueError):
        policy.read_tree(tmp_path)


def test_read_only_event_tree(monkeypatch):
    sha = 'a' * 40
    text = 'jobs: {build: {runs-on: macos-latest}}'
    entry = {'name': 'ci.YAML', 'mode': 0o100644, 'object': {'isTruncated': False, 'text': text}}
    source = {'object': {'oid': sha}, 'github': {'__typename': 'Tree'}, 'workflows': {'entries': [entry]}}
    data = {'data': {'repository': source}}

    def query(args, timeout):
        assert args[:3] == ['gh', 'api', 'graphql']
        assert 'workflows=' + sha + ':.github/workflows' in args
        assert 'sha=' + sha in args
        return policy.json.dumps(data)

    monkeypatch.setattr(policy.subprocess, 'check_output', query)

    def read():
        return policy.commit_workflows('org/project', sha)

    assert list(policy.findings(read())) == list(policy.findings({'ci.YAML': text}))
    entry['mode'] = 0o120000
    with pytest.raises(ValueError):
        read()
    entry['mode'] = 0o100644
    entry['object']['isTruncated'] = True
    with pytest.raises(ValueError):
        read()
    source['workflows'] = None
    assert read() == {}
    source['object']['oid'] = 'b' * 40
    with pytest.raises(ValueError):
        read()
    source['object']['oid'] = sha
    data['errors'] = [{'message': 'partial response'}]
    with pytest.raises(ValueError):
        read()
