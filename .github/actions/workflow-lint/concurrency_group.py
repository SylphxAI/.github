"""Require stable supersession keys for both workflows and jobs."""
import re

import yaml


# Consume quoted strings whole: format strings can contain braces or token names.
EXPRESSION = re.compile(r"\$\{\{((?:'[^']*'|[^'}]|}(?!}))*?)}}")
REFERENCE = re.compile(
    r"'[^']*'|(?<![\w.-])github\s*(?:\.\s*(run_id|run_attempt|run_number|sha)\b"
    r"|\[\s*'(run_id|run_attempt|run_number|sha)'\s*\])", re.I,
)

# A non-cancelling group still replaces its previous pending run. Recognize
# only the complete PR/run split with a literal or reusable-input namespace.
PR_ONLY_CANCEL = "${{ github.event_name == 'pull_request' }}"
PR_OR_RUN = (
    "${{ github.event_name == 'pull_request' && "
    "format('{0}-pr-{1}', github.workflow, github.event.pull_request.number) || "
    "format('{0}-run-{1}', github.workflow, github.run_id) }}"
)
NAMESPACE = re.compile(r"(?:[a-zA-Z0-9_.-]|\$\{\{ inputs\.[a-zA-Z_][a-zA-Z0-9_-]* }})*")


def scan_concurrency_group(node, scope, add):
    if isinstance(node, yaml.MappingNode):
        fields = {k.value: v for k, v in node.value}
        node = fields.get('group')
        cancel = fields.get('cancel-in-progress')
        if (isinstance(cancel, yaml.ScalarNode) and cancel.value == PR_ONLY_CANCEL
                and isinstance(node, yaml.ScalarNode) and node.value.endswith(PR_OR_RUN)
                and NAMESPACE.fullmatch(node.value.removesuffix(PR_OR_RUN))):
            return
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
