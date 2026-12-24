#!/usr/bin/env python3
"""The R8 merge-lane rule, shared by the fleet audit and required verdicts.

Decode YAML, propagate each caller event through local reusable workflows,
and evaluate selectors with known event, visibility, matrix and input
values. Unknown conditions never prove a job cannot run. No repository code is
executed. Requires the action's pinned PyYAML parser.
"""
from __future__ import annotations

import itertools
import json
import math
import re
from typing import NamedTuple

import yaml

SIZES = ('small', 'standard', 'large', 'xlarge')
SIZE_LABELS = frozenset('sylphx-linux-' + size for size in SIZES)
DEVICE_LABELS = frozenset({'sylphx-linux-android-kvm', 'sylphx-linux-large-kvm'})
MERGE_LABEL = 'sylphx-linux-merge'
RUNNER_SELECT = 'SylphxAI/.github/.github/actions/runner-select@main'
RUNNER_SELECT_OUTPUT = re.compile(
    r'^\$\{\{\s*steps\.([A-Za-z0-9_-]+)\.outputs\.(' + '|'.join(SIZES) + r')\s*\}\}$'
)
TOKEN = re.compile(r"\s*(?:('(?:''|[^'])*')|(\&\&|\|\||==|!=|[!(),])|([A-Za-z_][\w-]*(?:\.(?:[\w-]+|\*))*)|(-?\d+(?:\.\d+)?(?:[eE][+-]?[0-9]+)?))")
UNKNOWN = object()


class WorkflowLoader(yaml.BaseLoader):
    """GitHub's booleans without YAML 1.1 turning the `on` key into True."""


WorkflowLoader.add_implicit_resolver('tag:yaml.org,2002:bool', re.compile(r'^(?:true|false)$', re.I), list('tTfF'))
WorkflowLoader.add_constructor('tag:yaml.org,2002:bool', lambda loader, node: node.value.lower() == 'true')
JSON_NUMBER = re.compile(r'^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$')
WorkflowLoader.add_implicit_resolver('tag:yaml.org,2002:float', JSON_NUMBER, list('-0123456789'))
WorkflowLoader.add_constructor('tag:yaml.org,2002:float', lambda loader, node: float(node.value))


class JSONValue(NamedTuple):
    source: str


class Finding(NamedTuple):
    file: str
    line: int
    job: str
    problem: str


class RunnerEvaluation(NamedTuple):
    file: str
    line: int
    job: str
    event: str
    selector: object
    values: frozenset
    errors: tuple[str, ...]
    private: bool | None = None


def truth(value):
    return {False, True} if value is UNKNOWN else {value not in (None, False, '', 0)}


def equal_values(a, b):
    """GitHub loose equality: unlike scalar types are compared as numbers.

    Primary source: docs.github.com/en/actions/reference/workflows-and-actions/
    expressions#operators, read 2026-11-06T13:49Z. Invalid numeric strings are NaN.
    """
    if a is UNKNOWN or b is UNKNOWN or isinstance(a, JSONValue) or isinstance(b, JSONValue):
        return {False, True}
    if type(a) is type(b):
        return {(a.lower() if isinstance(a, str) else a) ==
                (b.lower() if isinstance(b, str) else b)}

    def number(value):
        if value is None or value == '':
            return 0
        if isinstance(value, (bool, int, float)):
            return float(value)
        if isinstance(value, str) and JSON_NUMBER.fullmatch(value.strip()):
            return float(value)
        return math.nan

    return {number(a) == number(b)}


class Expression:
    """Small abstract interpreter for the selector/condition expression grammar.

    Values are sets of possible scalars. Unsupported expressions remain unknown;
    they never exempt a job or hide a literal shared build-pool fallback.
    """
    def __init__(self, text, context, errors=None):
        self.tokens, self.index, self.context = [], 0, context
        self.errors = errors if errors is not None else []
        while text.strip():
            match = TOKEN.match(text)
            if not match:
                raise ValueError('unsupported expression construct: ' + text.strip()[:80])
            self.tokens.append(next(v for v in match.groups() if v is not None))
            text = text[match.end():]

    def take(self, token=None):
        value = self.tokens[self.index] if self.index < len(self.tokens) else None
        if token is not None and value != token:
            raise ValueError('unexpected expression token')
        self.index += 1
        return value

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def parse(self, level=0):
        operators = (('||',), ('&&',), ('==', '!='))
        if level == len(operators):
            return self.atom()
        left = self.parse(level + 1)
        while self.peek() in operators[level]:
            operator = self.take()
            right = self.parse(level + 1)
            result = set()
            for a, b in itertools.product(left, right):
                if operator in ('==', '!='):
                    equal = equal_values(a, b)
                    result.update(equal if operator == '==' else {not e for e in equal})
                elif operator == '&&':
                    result.update({False if a is UNKNOWN else a} if False in truth(a) else set())
                    result.update({b} if True in truth(a) else set())
                else:
                    result.update({a} if True in truth(a) else set())
                    result.update({b} if False in truth(a) else set())
            left = result
        return left

    def atom(self):
        token = self.take()
        if token == '!':
            return {not v for a in self.atom() for v in truth(a)}
        if token == '(':
            value = self.parse()
            self.take(')')
            return value
        if token is None:
            raise ValueError('incomplete expression')
        if token.startswith("'"):
            return {token[1:-1].replace("''", "'")}
        if self.peek() == '(':
            self.take('(')
            arguments = []
            if self.peek() != ')':
                arguments.append(self.parse())
                while self.peek() == ',':
                    self.take(',')
                    arguments.append(self.parse())
            self.take(')')
            if token == 'always' and not arguments:
                return {True}
            if token == 'format' and arguments:
                values = set()
                for row in itertools.product(*arguments):
                    if UNKNOWN in row or not isinstance(row[0], str):
                        values.add(UNKNOWN)
                    else:
                        try:
                            values.add(row[0].format(*row[1:]))
                        except (ValueError, IndexError, KeyError):
                            values.add(UNKNOWN)
                return values
            if token == 'fromJSON' and len(arguments) == 1:
                values = set()
                for value in arguments[0]:
                    try:
                        decoded = json.loads(value)
                        values.add(JSONValue(json.dumps(decoded, sort_keys=True)) if isinstance(decoded, (dict, list)) else decoded)
                    except (ValueError, TypeError):
                        values.add(UNKNOWN)
                return values
            if token in ('contains', 'startsWith', 'endsWith') and len(arguments) == 2:
                values = set()
                for a, b in itertools.product(*arguments):
                    if UNKNOWN in (a, b):
                        values.update((True, False))
                    elif isinstance(a, JSONValue) or isinstance(b, JSONValue):
                        decoded = json.loads(a.source) if isinstance(a, JSONValue) else a
                        if token == 'contains' and isinstance(decoded, list) and not isinstance(b, JSONValue):
                            comparisons = [equal_values(item, b) for item in decoded]
                            values.add(any(True in result for result in comparisons))
                        else:
                            self.errors.append('unsupported collection arguments: ' + token)
                            values.add(UNKNOWN)
                    else:
                        def string(value):
                            if value is None:
                                return ''
                            if isinstance(value, bool):
                                return 'true' if value else 'false'
                            return str(value).lower()
                        a, b = string(a), string(b)
                        values.add(b in a if token == 'contains' else
                                   a.startswith(b) if token == 'startsWith' else a.endswith(b))
                return values
            self.errors.append('unsupported function: ' + token)
            return {UNKNOWN}
        if token in ('true', 'false', 'null'):
            return {{'true': True, 'false': False, 'null': None}[token]}
        if re.fullmatch(r'-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', token):
            return {float(token)}
        if token in self.context:
            return self.context[token]
        # Event-specific payloads do not exist on other triggering events.
        event = self.context.get('github.event_name', set())
        for payload, applicable in (
            ('pull_request', {'pull_request', 'pull_request_target'}),
            ('merge_group', {'merge_group'}), ('workflow_run', {'workflow_run'}),
            ('inputs', {'workflow_dispatch'}),
        ):
            if token.startswith('github.event.' + payload + '.') and event and UNKNOWN not in event and not event & applicable:
                return {None}
        self.errors.append('unresolved context: ' + token)
        return {UNKNOWN}


def expression(text, context, *, condition=False, errors=None):
    if isinstance(text, (bool, int, float)):
        return {text}
    if not isinstance(text, str):
        return {UNKNOWN}
    text = text.strip()
    if text.startswith('${{') and text.endswith('}}'):
        text = text[3:-2].strip()
    elif not condition:
        return {text}
    try:
        parser = Expression(text, context, errors)
        result = parser.parse()
        if parser.peek() is not None:
            raise ValueError('trailing expression tokens')
        return result
    except (ValueError, TypeError) as error:
        if errors is not None:
            errors.append(str(error))
        # Retain all literal build labels on an unsupported selector. A comment
        # cannot reach here because YAML has already decoded the scalar.
        literals = set(re.findall(r'sylphx-linux-[a-z0-9-]+', text, re.I))
        return {UNKNOWN, *literals}


def runnable(job, context):
    condition = job.get('if')
    return condition is None or any(True in truth(v) for v in expression(condition, context, condition=True))


def events(document):
    value = document.get('on', {})
    return set(value) if isinstance(value, (dict, list)) else {value}


def contexts(job, context):
    matrix = (job.get('strategy') or {}).get('matrix') or {}
    if isinstance(matrix, str):
        resolved = []
        for value in expression(matrix, context):
            if isinstance(value, JSONValue):
                resolved.extend(contexts({'strategy': {'matrix': json.loads(value.source)}}, context))
        return resolved or [context]
    if not isinstance(matrix, dict):
        return [context]
    dimensions = {key: value for key, value in matrix.items()
                  if key not in ('include', 'exclude') and isinstance(value, list)}
    originals = [dict(zip(dimensions, values)) for values in itertools.product(*dimensions.values())] if dimensions else []
    rows = [dict(row) for row in originals if not any(
        isinstance(excluded, dict) and all(row.get(key) == value for key, value in excluded.items())
        for excluded in matrix.get('exclude', []))]
    for include in matrix.get('include', []):
        if not isinstance(include, dict):
            continue
        matched = False
        for row in rows:
            # Include may add/overwrite attributes introduced by an earlier
            # include, but cannot overwrite an original matrix dimension.
            if all(key not in dimensions or row.get(key) == value for key, value in include.items()):
                row.update(include)
                matched = True
        if not matched:
            rows.append(dict(include))
    result = []
    for row in rows:
        expanded = dict(context)
        for key, value in row.items():
            if isinstance(value, dict):
                for subkey, subvalue in value.items():
                    expanded[f'matrix.{key}.{subkey}'] = expression(subvalue, context)
            else:
                expanded[f'matrix.{key}'] = expression(value, context)
        result.append(expanded)
    return result or [context]


def runner_values(value, context, errors=None):
    if isinstance(value, dict):
        return runner_values(value.get('labels'), context, errors)
    if isinstance(value, list):
        return set().union(*(runner_values(item, context, errors) for item in value)) if value else set()
    if isinstance(value, str):
        values = set()
        for result in expression(value, context, errors=errors):
            if isinstance(result, JSONValue):
                values.update(runner_values(json.loads(result.source), context, errors))
            else:
                values.add(result)
        return values
    return set()


def runner_select_outputs(jobs, context, *, local=False):
    """Prove only direct outputs of the current planner with authoritative inputs."""
    actions = {RUNNER_SELECT}
    # Reviewed immutable selector emits bare sizes, never the queue lane.
    if not context['github.event_name'].intersection({'merge_group', UNKNOWN}):
        actions.add(RUNNER_SELECT.removesuffix('main') + '1f467d009164ee4052106ddced749c745abb24da')
    if local:
        actions.add('./.github/actions/runner-select')
    inputs = {
        'event-name': r'\$\{\{\s*github\.event_name\s*\}\}',
        'repository-visibility': r"\$\{\{\s*github\.event\.repository\.visibility(?:\s*\|\|\s*'private')?\s*\}\}",
    }
    resolved = {}
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            continue
        planners = set()
        for step in job.get('steps') or []:
            if not isinstance(step, dict) or not isinstance(step.get('id'), str) or step.get('uses') not in actions:
                continue
            overrides = step.get('with', {})
            if isinstance(overrides, dict) and all(
                    key in inputs and isinstance(value, str) and re.fullmatch(inputs[key], value.strip())
                    for key, value in overrides.items()):
                planners.add(step['id'])
        for key, value in (job.get('outputs') or {}).items():
            match = RUNNER_SELECT_OUTPUT.fullmatch(value.strip()) if isinstance(value, str) else None
            if match and match[1] in planners:
                resolved[f'needs.{job_id}.outputs.{key}'] = {
                    'ubuntu-latest' if visibility == 'public' else
                    MERGE_LABEL if event == 'merge_group' else 'sylphx-linux-' + match[2]
                    for visibility in context['github.event.repository.visibility']
                    for event in context['github.event_name']
                }
    return resolved


def runner_evaluations(workflows, *, private=None, repository_present=True, only_events=None, org=None):
    """Evaluate each triggering event, inheriting it through local calls.

    Unknown payload fields and caller-supplied inputs explore every reachable
    outcome. A reusable workflow inherits its caller's event, not workflow_call.
    """
    documents, marks = {}, {}
    for path, text in workflows.items():
        name = path.removeprefix('./').removeprefix('.github/workflows/')
        document = yaml.load(text, Loader=WorkflowLoader) or {}
        if not isinstance(document, dict):
            continue
        documents[name] = document
        node = yaml.compose(text, Loader=yaml.BaseLoader)
        fields = dict((k.value, v) for k, v in node.value) if isinstance(node, yaml.MappingNode) else {}
        jobs = fields.get('jobs')
        if isinstance(jobs, yaml.MappingNode):
            marks[name] = {k.value: v.start_mark.line + 1 for k, v in jobs.value}
    evaluations, seen = [], set()
    visibility = {'private' if private else 'public'} if private is not None else {'private', 'public'}
    context = {'github.event.repository.visibility': visibility if repository_present else {None},
               'github.event.repository.private': ({private} if private is not None else {True, False}) if repository_present else {None},
               'github.repository_visibility': visibility,
               'github.repository_owner': {org or ''},
               'github.ref': {'refs/heads/main', 'refs/heads/topic'},
               'github.ref_protected': {True, False}}

    def visit(name, inherited, ancestry):
        if name not in documents or name in ancestry:
            return
        document = documents[name]
        current = dict(inherited)
        inputs = ((document.get('on') or {}).get('workflow_call') or {}).get('inputs') or {} if ancestry and isinstance(document.get('on'), dict) else {}
        for key, properties in inputs.items():
            if isinstance(properties, dict):
                value = properties.get('default', {'boolean': False, 'number': 0}.get(properties.get('type'), ''))
                current.setdefault('inputs.' + key, expression(value, current))
        current.update(runner_select_outputs(document.get('jobs') or {}, current, local=True))
        signature = (name, tuple(sorted((key, tuple(sorted((type(v).__name__, repr(v)) for v in values))) for key, values in current.items())))
        if signature in seen:
            return
        seen.add(signature)
        for job_id, job in (document.get('jobs') or {}).items():
            if not isinstance(job, dict):
                continue
            for expanded in contexts(job, current):
                if not runnable(job, expanded):
                    continue
                use = job.get('uses', '')
                if isinstance(use, str) and use.startswith('./.github/workflows/'):
                    called = {key: values for key, values in expanded.items() if not key.startswith(('inputs.', 'needs.'))}
                    for key, value in (job.get('with') or {}).items():
                        called['inputs.' + key] = expression(value, expanded)
                    visit(use.removeprefix('./.github/workflows/'), called, ancestry | {name})
                if 'runs-on' not in job:
                    continue
                errors = []
                values = runner_values(job['runs-on'], expanded, errors)
                evaluations.append(RunnerEvaluation(name, marks.get(name, {}).get(job_id, 1),
                    job_id, next(iter(current['github.event_name'])), job['runs-on'],
                    frozenset(values), tuple(sorted(set(errors))), private if repository_present else True))
    for name, document in documents.items():
        for event in sorted(e for e in events(document) if isinstance(e, str) and e != 'workflow_call'):
            if event and (only_events is None or event in only_events):
                visit(name, {**context, 'github.event_name': {event}}, set())
    return evaluations


def linux_label_problem(values, event, private=None):
    """Only the four ordinary sizes and the non-public queue lane are served."""
    linux = {v for v in values if isinstance(v, str) and v.lower().startswith('sylphx-linux-')}
    retired = linux - DEVICE_LABELS - SIZE_LABELS - {MERGE_LABEL}
    if retired:
        return f'{event} runs-on selects retired build runner aliases: ' + ', '.join(sorted(retired))
    if MERGE_LABEL in linux and ((event is not UNKNOWN and event != 'merge_group') or private is False):
        return f'{event} runs-on selects {MERGE_LABEL} outside a private merge_group'
    if event == 'merge_group' and private is not False and linux & SIZE_LABELS:
        return f'private merge_group runs-on must select {MERGE_LABEL}, not ' + ', '.join(sorted(linux & SIZE_LABELS))
    return ''


def merge_lane_findings(workflows, *, private=None, org=None, notes=None, evaluations=None,
                        check_all_events=False, canonical=False):
    """All callers share one routing contract; check_all_events also requires full resolution."""
    findings = {}
    if evaluations is None:
        evaluations = runner_evaluations(workflows, private=private, org=org)
    for route in evaluations:
        values = route.values
        problem = linux_label_problem(values, route.event, route.private)
        if (route.event == 'merge_group' or check_all_events) and (
                not values or any(not isinstance(v, str) or not v for v in values)):
            detail = '; '.join(route.errors) or 'selector does not resolve to nonempty runner labels'
            problem = f'{route.event} runs-on cannot be evaluated: {detail}; selector: {route.selector}'
        if problem:
            findings[(route.file, route.job, route.event)] = Finding(route.file, route.line, route.job, problem)
    return sorted(findings.values())


def merge_lane_misses(text, *, private=None, org=None, notes=None):
    """Compatibility entry point for one workflow; the fleet check passes all files."""
    return sorted({finding.job for finding in merge_lane_findings({'workflow.yml': text}, private=private, org=org, notes=notes)})
