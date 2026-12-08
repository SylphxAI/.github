#!/usr/bin/env python3
"""Classify a revert candidate and emit its Git-parsed Spiron attribution."""
import re
import subprocess
import sys


REVERT = re.compile(r'^\s*(?:revert\b|back(?:\s+|-)out\b)', re.IGNORECASE)
REVERT_BODY = re.compile(r'^This reverts commit [0-9a-f]{7,64}\b', re.MULTILINE)
KEYS = {'spiron-agent': 'Spiron-Agent', 'spiron-task': 'Spiron-Task'}


def inspect(message):
    subject, _, body = message.lstrip('\n').partition('\n')
    if not subject.strip():
        raise ValueError('candidate has no commit subject')
    if REVERT.match(subject) or REVERT_BODY.search(body):
        return ['revert']
    parsed = subprocess.run(['git', 'interpret-trailers', '--parse'],
                            input=message, text=True, capture_output=True, check=True)
    lines = ['candidate']
    for line in parsed.stdout.splitlines():
        key, _, value = line.partition(':')
        if key.lower() in KEYS and value.strip():
            lines.append(f'{KEYS[key.lower()]}: {value.strip()}')
    return lines


if __name__ == '__main__':
    print(*inspect(sys.stdin.read()), sep='\n')
