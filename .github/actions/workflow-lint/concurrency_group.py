"""Require stable concurrency keys for both workflows and jobs."""
import re

import yaml


# Consume quoted strings whole: format strings can contain braces or token names.
EXPRESSION = re.compile(r"\$\{\{((?:'[^']*'|[^'}]|}(?!}))*?)}}")
REFERENCE = re.compile(
    r"'[^']*'|(?<![\w.-])github\s*(?:\.\s*(run_id|run_attempt|run_number|sha)\b"
    r"|\[\s*'(run_id|run_attempt|run_number|sha)'\s*\])", re.I,
)


def scan_concurrency_group(node, scope, add):
    if isinstance(node, yaml.MappingNode):
        node = next((v for k, v in node.value if k.value == 'group'), None)
    if not isinstance(node, yaml.ScalarNode):
        return
    for expression in EXPRESSION.findall(node.value):
        for match in REFERENCE.finditer(expression):
            key = match[1] or match[2]
            if key:
                add(node, f"{scope}: concurrency.group uses github.{key.lower()}; "
                    "use a stable key such as ${{ github.workflow }}-${{ github.ref }} "
                    "or github.event.pull_request.number so superseded runs share a group",
                    blocking=True)
                return
