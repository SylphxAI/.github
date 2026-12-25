#!/usr/bin/env python3
"""Fail-closed runner-selector contract for this repository's reusable library.

Only a fixed ubuntu-latest branch behind an affirmative caller visibility check
may select hosted capacity. The caller event alone selects the private merge
pool. Ordinary sizes are literal outputs, never interpolated caller inputs.
Composite actions inherit their caller's runner and cannot declare runs-on.
"""
from pathlib import Path
import re
import sys

import yaml

from merge_lane import Expression, MERGE_LABEL, SIZE_LABELS, WorkflowLoader, events

INPUT = re.compile(r'inputs\.[\w-]+')


def tokens(text):
    text = text.strip()
    if not (text.startswith('${{') and text.endswith('}}')):
        return None
    try:
        # Tokenize only; never execute a caller's functions or format strings.
        return tuple(Expression(text[3:-2], {}).tokens)
    except ValueError:
        return None


PUBLIC = ('github.event.repository.visibility', '==', "'public'", '&&')
MERGE = ('github.event_name', '==', "'merge_group'", '&&')
NON_PUBLIC = ('github.event.repository.visibility', '!=', "'public'", '&&')
SIZES = {f"'{label}'" for label in SIZE_LABELS}


def safe_selector(selector):
    if isinstance(selector, list):
        # Explicit self-hosted device capabilities are not Linux pool selectors.
        return 'self-hosted' in selector and all(
            isinstance(v, str) and '${{' not in v and not v.lower().startswith('sylphx-linux-')
            for v in selector)
    if not isinstance(selector, str):
        return False
    parts = tokens(selector)
    if not parts:
        return False
    all_public_hosted = False
    if parts[:4] == PUBLIC:
        parts = parts[4:]
        # The optional input chooses hosted only after visibility permits it.
        if parts and INPUT.fullmatch(parts[0]):
            if parts[1:4] != ('==', "'ubuntu-latest'", '&&'):
                return False
            parts = parts[4:]
        else:
            all_public_hosted = True
        if parts[:2] != ("'ubuntu-latest'", '||'):
            return False
        parts = parts[2:]
    if parts[:4] != MERGE:
        return False
    parts = parts[4:]
    if parts[:4] == NON_PUBLIC:
        parts = parts[4:]
    elif not all_public_hosted:
        return False
    if parts[:2] != (f"'{MERGE_LABEL}'", '||'):
        return False
    parts = parts[2:]
    # Only `inputs.key == 'value' && 'fixed-size' ||` arms and a fixed default.
    # In particular neither format() nor a prefix check can prove a size.
    while len(parts) >= 6:
        if not (INPUT.fullmatch(parts[0]) and parts[1] == '==' and parts[2].startswith("'")
                and parts[3] == '&&' and parts[4] in SIZES and parts[5] == '||'):
            return False
        parts = parts[6:]
    return len(parts) == 1 and parts[0] in SIZES


def findings(workflows, actions):
    errors = []
    for path, text in workflows.items():
        document = yaml.load(text, Loader=WorkflowLoader) or {}
        if 'workflow_call' not in events(document):
            continue
        for name, job in (document.get('jobs') or {}).items():
            if 'runs-on' in job and not safe_selector(job['runs-on']):
                errors.append(f'{path}: jobs.{name}.runs-on is not proven spend-safe')
            if 'uses' in job:
                # Do not hide runner selection behind an uninspected workflow.
                use = job['uses']
                target = (use.removeprefix('./') if use.startswith('./.github/workflows/') else
                          use.removeprefix('SylphxAI/.github/').removesuffix('@main')
                          if use.startswith('SylphxAI/.github/.github/workflows/') and use.endswith('@main') else '')
                candidates = (target, target.removeprefix('.github/workflows/'))
                called = next((workflows[k] for k in candidates if k in workflows), None)
                if called is None or 'workflow_call' not in events(yaml.load(called, Loader=WorkflowLoader) or {}):
                    errors.append(f'{path}: jobs.{name}.uses does not resolve to the inspected library')

    def check_action(path, value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == 'runs-on':
                    errors.append(f'{path}: actions inherit the caller runner; runs-on is forbidden')
                check_action(path, child)
        elif isinstance(value, list):
            for child in value:
                check_action(path, child)

    for path, text in actions.items():
        check_action(path, yaml.load(text, Loader=WorkflowLoader) or {})
    return errors


def library_findings(root):
    return findings({str(p.relative_to(root)): p.read_text()
                     for p in (root / '.github/workflows').glob('*.y*ml')},
                    {str(p.relative_to(root)): p.read_text()
                     for p in (root / '.github/actions').rglob('action.y*ml')})


if __name__ == '__main__':
    result = library_findings(Path(__file__).resolve().parents[1])
    print('\n'.join(result) if result else 'Reusable runner spend contract: PASS')
    sys.exit(bool(result))
