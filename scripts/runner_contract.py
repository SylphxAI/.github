"""Runner provisioning and canonical runner-select outputs for static workflow checks."""
import json
from pathlib import Path
import re

# Recorded upstream contract, including per-organization provisioning scope.
RUNNER_CONTRACT = json.loads((Path(__file__).resolve().parents[1] / 'policy/merge-runner-labels.json').read_text())
MERGE_LABELS = {label for labels in RUNNER_CONTRACT['orgs'].values() for label in labels}
CONTROL_MERGE = 'sylphx-linux-control-merge'
MAIN = 'refs/heads/main'
DEFAULTS = {
    'event-name': '${{github.event_name}}',
    'repository-owner': '${{github.repository_owner}}',
    'repository-visibility': "${{github.event.repository.visibility||'private'}}",
    'ref': '${{github.ref}}',
    'ref-protected': '${{github.ref_protected}}',
}
RUNNER_SELECT_USE = re.compile(r'^(?:SylphxAI/\.github/|\./)\.github/actions/runner-select(?:@.+)?$')
RUNNER_SELECT_OUTPUT = re.compile(
    r'^\$\{\{\s*steps\.([A-Za-z0-9_-]+)\.outputs\.(control|small|standard|large|xlarge|runner-2xlarge)\s*\}\}$'
)


def served_merge_for_org(org):
    if org is None:
        return MERGE_LABELS
    low = org.strip().lower()
    for name, labels in RUNNER_CONTRACT['orgs'].items():
        if name.lower() == low:
            return set(labels)
    return set()


def eligible_event(context):
    event, = context['github.event_name']
    return event == 'merge_group' or (event in ('push', 'workflow_dispatch')
        and context['github.ref'] == {MAIN} and context['github.ref_protected'] == {True})


def control_allowed(context):
    org, = context['github.repository_owner']
    return (eligible_event(context) and context['github.repository_visibility'] != {'public'}
            and CONTROL_MERGE in served_merge_for_org(org or None))


def runner_select_outputs(document, current):
    """Statically resolve `needs.<job>.outputs.<key>` wired to `.github/actions/runner-select`."""
    resolved = {}
    jobs = document.get('jobs') or {}
    visibilities = current.get('github.repository_visibility', {'private', 'public'})
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            continue
        planners = {
            step['id']: step.get('with') or {}
            for step in (job.get('steps') or [])
            if isinstance(step, dict) and isinstance(step.get('id'), str)
            and isinstance(step.get('uses'), str) and RUNNER_SELECT_USE.fullmatch(step['uses'].strip())
            and ('@' not in step['uses'] or step['uses'].strip().endswith('@main'))
        }
        if not planners:
            continue
        for out_key, out_val in (job.get('outputs') or {}).items():
            if not isinstance(out_val, str):
                continue
            match = RUNNER_SELECT_OUTPUT.fullmatch(out_val.strip())
            if not match or match.group(1) not in planners:
                continue
            size = match.group(2).removeprefix("runner-")
            # An override cannot attest to the real caller context. Do not
            # certify indirect control routes with a forged event, owner or ref.
            if size == 'control' and any(
                key not in DEFAULTS or not isinstance(value, str) or re.sub(r'\s+', '', value) != DEFAULTS[key]
                for key, value in planners[match[1]].items()
            ):
                continue
            labels = set()
            for vis in visibilities:
                if vis == 'public':
                    labels.add('ubuntu-latest')
                elif size == 'control':
                    labels.add(CONTROL_MERGE if control_allowed(current) else 'sylphx-linux-control')
                else:
                    labels.add(f'sylphx-linux-{size}')
            if labels:
                resolved[f'needs.{job_id}.outputs.{out_key}'] = labels
    return resolved
