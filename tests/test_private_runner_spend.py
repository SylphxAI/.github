import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import private_runner_spend as policy


def errors(job, trigger='push', **others):
    return list(policy.findings({'ci.yml': yaml.safe_dump({'on': trigger, 'jobs': {'build': job, **others}})}))


@pytest.mark.parametrize('selector', ['ubuntu-latest', 'windows-2025', 'macos-15', 'xcode-27',
                                      ['ubuntu-24.04'], {'group': 'GitHub Actions', 'labels': 'ubuntu-latest'},
                                      '${{ vars.RUNNER }}', '${{ inputs.runner || \'sylphx-linux-standard\' }}',
                                      "${{ github.event.repository.private == false && 'ubuntu-latest' || 'sylphx-linux-large' }}",
                                      "${{ fromJSON('\"ubuntu-latest\"') }}", "${{ format('ubuntu-{0}', 'latest') }}"])
def test_private_rejects_even_conditional_hosted_capacity(selector):
    assert errors({'runs-on': selector, 'if': 'false'})


def test_shared_visibility_and_missing_payload():
    job = yaml.load((ROOT / '.github/workflows/private-runner-spend.yml').read_text(), Loader=policy.Loader)['jobs']['verify']
    assert not errors(job)
    assert policy.expression(job['runs-on'], {'github.event.repository.visibility': {'public'}}) == {'ubuntu-latest'}
    assert not errors({'runs-on': ['self-hosted', 'macos', 'standard']})
    assert not errors({'runs-on': {'group': '${{ vars.GROUP }}', 'labels': ['self-hosted', '${{ vars.LABEL }}']}})


def test_plan_output_and_matrix_must_be_proven():
    step = {'id': 'r', 'uses': 'SylphxAI/.github/.github/actions/runner-select@main'}
    plan = {'runs-on': 'sylphx-linux-small', 'outputs': {'runner': '${{ steps.r.outputs.standard }}'}, 'steps': [step]}
    rows = [{'runner': '["self-hosted", "windows"]'}, {'runner': '${{ toJSON(needs.plan.outputs.runner) }}'}]
    job = {'runs-on': '${{ fromJSON(matrix.runner) }}', 'strategy': {'matrix': {'include': rows}}}
    assert not errors(job, plan=plan)
    rows.append({'runner': '["macos-latest"]'})
    assert errors(job, plan=plan)
    rows.pop()
    step['with'] = {'repository-visibility': 'public'}
    assert errors(job, plan=plan)


@pytest.mark.parametrize('bad', ['control', 'io', 'large-main', '2xlarge', 'small-merge', 'standard-merge',
                                 'large-merge', 'xlarge-merge', '2xlarge-merge', 'CUSTOM'])
def test_retired_or_unknown_alias_is_not_a_proof_of_self_hosting(bad):
    label = 'sylphx-linux-' + bad
    for selector in (label, ['self-hosted', label], ['self-hosted', "${{ '" + label + "' }}"],
                     {'labels': [label]}, "${{ fromJSON('[\"" + label + "\"]') }}"):
        assert errors({'runs-on': selector})


def test_private_queue_and_ordinary_lanes_do_not_overlap():
    merge = 'sylphx-linux-merge'
    for size in ('small', 'standard', 'large', 'xlarge'):
        pool = 'sylphx-linux-' + size
        route = "${{ github.event_name == 'merge_group' && 'sylphx-linux-merge' || '" + pool + "' }}"
        assert not errors({'runs-on': pool})
        assert not errors({'runs-on': merge}, trigger='merge_group')
        assert not errors({'runs-on': route}, trigger=['pull_request', 'push', 'merge_group'])
        assert not errors({'runs-on': route}, trigger='workflow_call')
        assert errors({'runs-on': merge})
        assert errors({'runs-on': pool}, trigger='merge_group')
        assert errors({'runs-on': pool}, trigger='workflow_call')
    hidden = "${{ github.event_name == 'push' && 'ubuntu-latest' || github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-small' }}"
    assert errors({'runs-on': hidden}, trigger='workflow_call')
    assert not errors({'runs-on': ['self-hosted', 'windows']}, trigger='merge_group')
    assert not errors({'runs-on': 'sylphx-flint-private-proof'}, trigger='merge_group')


def test_planner_cannot_override_event_or_visibility():
    step = {'id': 'r', 'uses': 'SylphxAI/.github/.github/actions/runner-select@main'}
    plan = {'runs-on': 'sylphx-linux-merge', 'steps': [step], 'outputs': {'runner': '${{ steps.r.outputs.xlarge }}'}}
    job = {'runs-on': '${{ needs.plan.outputs.runner }}', 'needs': 'plan'}
    assert not errors(job, trigger='merge_group', plan=plan)
    step['with'] = {'event-name': '${{ github.event_name }}'}
    assert not errors(job, trigger='merge_group', plan=plan)
    for key, value in (('event-name', 'push'), ('event-name', '${{ inputs.event }}'),
                       ('repository-visibility', 'public'), ('ref', 'refs/heads/main'), ('repository-owner', 'owner')):
        step['with'] = {key: value}
        assert errors(job, trigger='merge_group', plan=plan)
    del step['with']
    for output in ('control', 'runner-2xlarge', 'priority'):
        plan['outputs']['runner'] = '${{ steps.r.outputs.' + output + ' }}'
        assert errors(job, trigger='merge_group', plan=plan)


def test_calls_cannot_hide_hosted_jobs():
    assert errors({'uses': 'third-party/library/.github/workflows/build.yml@' + 'a' * 40})
    assert errors({'uses': './.github/workflows/missing.yml'})
    assert errors({'uses': './.github/workflows/ci.yml', 'with': {'runs-on': 'macos-latest'}})
    assert not errors({'uses': 'SylphxAI/.github/.github/workflows/changes.yml@main', 'with': {'runner': 'ubuntu-latest'}})


@pytest.mark.parametrize('workflow', ['rust-check', 'changes', 'shared-baseline-check'])
def test_reviewed_workflow_pin_is_exact(workflow):
    sha = '3bbd7afab21f454b3646cc7f1d8b8e637e146273'
    path = f'SylphxAI/.github/.github/workflows/{workflow}.yml@'
    assert not errors({'uses': path + sha})
    assert errors({'uses': path + 'a' * 40})
    assert errors({'uses': path.replace(workflow, 'other') + sha})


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


def test_immutable_size_selector_and_required_devices():
    step = {'id': 'r', 'uses': 'SylphxAI/.github/.github/actions/runner-select@1f467d009164ee4052106ddced749c745abb24da'}
    plan = {'runs-on': 'sylphx-linux-small', 'steps': [step], 'outputs': {'runner': '${{ steps.r.outputs.xlarge }}'}}
    job = {'runs-on': '${{ needs.plan.outputs.runner }}', 'needs': 'plan'}
    assert not errors(job, trigger='workflow_dispatch', plan=plan)
    plan['runs-on'] = 'sylphx-linux-merge'
    assert errors(job, trigger='merge_group', plan=plan)
    for device in ('android-kvm', 'large-kvm'):
        assert not errors({'runs-on': 'sylphx-linux-' + device})
