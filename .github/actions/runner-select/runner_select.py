#!/usr/bin/env python3
"""Resolve compute labels from the caller's GitHub context only."""
import json
import os
from pathlib import Path

SIZES = ('small', 'standard', 'large', 'xlarge')


def select_runners(event_name, visibility):
    if visibility == 'public':
        return dict.fromkeys(SIZES, 'ubuntu-latest')
    if event_name == 'merge_group':
        return dict.fromkeys(SIZES, 'sylphx-linux-merge')
    return {size: f'sylphx-linux-{size}' for size in SIZES}


if __name__ == '__main__':
    runners = select_runners(os.getenv('RUNNER_SELECT_EVENT'), os.getenv('RUNNER_SELECT_VISIBILITY'))
    with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='utf-8') as output:
        for size, label in runners.items():
            print(f'{size}={label}', file=output)
        print('runners=' + json.dumps(runners, separators=(',', ':')), file=output)
