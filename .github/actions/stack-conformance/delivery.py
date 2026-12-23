"""Render a reviewed caller offline, without publishing private consumer scripts."""
import argparse
import hashlib
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3] / 'policy/delivery'


def render(profile, source):
    workflow = profile['workflow']
    for key, job in workflow['jobs'].items():
        # Private fixture values (including local connection settings) stay in the consumer.
        for item in [job, *job.get('steps', [])]:
            for name, spec in item.get('env', {}).items():
                if isinstance(spec, dict):
                    original = source['jobs'][key]
                    index = spec['source_step']
                    value = (original if index == -1 else original['steps'][index])['env'][name]
                    if hashlib.sha256(value.encode()).hexdigest() != spec['sha256']:
                        raise ValueError(f"{key}: supply original workflow at {profile['revision']}")
                    item['env'][name] = value
        for step in job.get('steps', []):
            spec = step.get('run')
            if not isinstance(spec, dict):
                continue
            body = source['jobs'][key]['steps'][spec['source_step']]['run']
            if hashlib.sha256(body.encode()).hexdigest() != spec['sha256']:
                raise ValueError(f"{key}: supply original workflow at {profile['revision']}")
            lines = body.splitlines(keepends=True)
            for start, end, replacement in reversed(spec.get('edits', [])):
                lines[start:end] = [replacement]
            body = ''.join(lines)
            if spec.get('tls'):
                body = body.replace('curl -fsSk ', 'curl -fsS ').replace('curl -sk ', 'curl -sS ')
            step['run'] = spec.get('prefix', '') + body
            if hashlib.sha256(step['run'].encode()).hexdigest() != spec.get('output', spec['sha256']):
                raise ValueError(f'{key}: incorrect transformed command')
    return workflow


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=sorted(p.stem for p in ROOT.glob('*.json')))
    parser.add_argument('original', nargs='?', type=Path)
    args = parser.parse_args()
    profile = json.loads((ROOT / (args.profile + '.json')).read_text())
    source = yaml.safe_load(args.original.read_text()) if args.original else {}
    print(yaml.safe_dump(render(profile, source), sort_keys=False, width=10000))
