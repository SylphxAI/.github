"""Line-scoped HQ #523 checks on literal deploy configuration (no rendering)."""
from __future__ import annotations

import re
import tomllib
from collections import Counter
from typing import NamedTuple

HA = "org:standards/rd-ops-interfaces-telemetry-money-and-sre-paper"
TOML_TOKENS = re.compile(r'"""(?:\\[\s\S]|[^"\\]|"(?!"")|""(?!"))*""""{0,2}'
                         r"|\x27{3}[\s\S]*?\x27{3,5}|\"(?:\\.|[^\"\\])*\"|'[^']*'|#[^\n]*")
TOML_HEADER = re.compile(r"^\s*\[\[\s*services\s*\]\]\s*$")
TOML_FIELD = re.compile(r"^\s*(max_instances|min_instances)\s*=")
TOML_TABLE = re.compile(r"^\s*\[\[?[^\[\],=]+\]\]?\s*$")
MIN_WAIVER = "ha-tier1-downgrade-approved"
TIER = re.compile(r"^#\s*(?:ha-tier:\s*1\s*$|always-on:\s*\S)")


def reasoned(comment, key):
    return bool(re.match(r"^#\s*" + re.escape(key) + r":\s*\S", comment))


class Service(NamedTuple):
    header: int
    data: dict
    fields: dict
    tier1: bool


def permitted(comments, comment_only, line, key):
    return (reasoned(comments.get(line, ""), key)
            or (line - 1 in comment_only and reasoned(comments[line - 1], key)))


def services(text, data=None):
    """Use TOML values for semantics, and direct assignments for line attribution."""
    try:
        if data is None:
            data = tomllib.loads(text)
    except ValueError:
        # The existing architecture check owns TOML parse failures.
        return {}, [], ({}, set())
    entries = data.get("services")
    if not isinstance(entries, list):
        return data, [], ({}, set())
    comments = {}
    comment_only = set()
    masked = []
    last = line = 0
    for token in TOML_TOKENS.finditer(text):
        prefix = text[last:token.start()]
        line += prefix.count("\n")
        value = token.group()
        if value.startswith("#"):
            comments[line + 1] = value
            if not text[text.rfind("\n", 0, token.start()) + 1:token.start()].strip():
                comment_only.add(line + 1)
        # Keep quoted keys (and brackets in strings out of table recognition).
        quoted_key = value in {'"services"', "'services'", '"min_instances"', "'min_instances'",
                               '"max_instances"', "'max_instances'"}
        replacement = value[1:-1] + "  " if quoted_key else re.sub(r"[^\n]", " ", value)
        masked.extend((prefix, replacement))
        line += value.count("\n")
        last = token.end()
    masked.append(text[last:])
    lines = "".join(masked).splitlines()
    headers = [i for i, line in enumerate(lines, 1) if TOML_HEADER.fullmatch(line)]
    if len(headers) != len(entries) or not all(isinstance(s, dict) for s in entries):
        return data, [], ({}, set())
    blocks = []
    for i, (start, entry) in enumerate(zip(headers, entries)):
        next_header = headers[i + 1] if i + 1 < len(headers) else len(lines) + 1
        end = next((n for n in range(start + 1, next_header) if TOML_TABLE.fullmatch(lines[n - 1])),
                   next_header)
        if end == next_header and next_header <= len(lines) and end - 1 in comment_only:
            # A marker immediately before a service header belongs to that service.
            end -= 1
        keys = {m[1]: n for n in range(start + 1, end) if (m := TOML_FIELD.match(lines[n - 1]))}
        marker_lines = range(start - (start - 1 in comment_only), end)
        blocks.append(Service(start, entry, keys, any(TIER.match(comments.get(n, "")) for n in marker_lines)))
    # An inline waiver on the preceding unrelated assignment is not a waiver here.
    return data, blocks, (comments, comment_only)


def service_findings(text, previous, added):
    data, blocks, comment_info = services(text)
    if not blocks:
        return
    comments, comment_only = comment_info
    _, old, _ = services(previous)
    # Service names are IDs, not ordinal positions in the array.
    names = Counter(b.data.get("name") for b in old if isinstance(b.data.get("name"), str))
    before = {b.data["name"]: b for b in old if isinstance(b.data.get("name"), str) and names[b.data["name"]] == 1}

    for block in blocks:
        service = block.data
        name = service.get("name")
        prior = before.get(name) if isinstance(name, str) else None
        if (block.header in added and prior is None and data.get("version") == "2"
                and service.get("env_isolation") != "strict"):
            yield block.header, "strict-env-isolation-required", f'New v2 service must declare env_isolation = "strict" ({HA} §7.4).'
        maximum = block.fields.get("max_instances")
        if (maximum in added and type(service.get("max_instances")) is int and service["max_instances"] == 1
                and service.get("public_networking") is True and not permitted(comments, comment_only, maximum, "ha-singleton-fenced")):
            yield maximum, "ha-no-public-max-instances-one", f"Public service needs surge capacity; set max_instances >= 2 or omit it ({HA} §7.2)."
        minimum = block.fields.get("min_instances")
        floor = service.get("min_instances")
        old_floor = prior.data.get("min_instances") if prior else None
        # Remember the base marker so deleting the comment cannot hide a downgrade.
        if (minimum in added and type(floor) is int and floor in (0, 1)
                and ((block.tier1 and (type(old_floor) is not int or old_floor != floor))
                     or (prior and prior.tier1 and type(old_floor) is int and old_floor >= 2))
                and not permitted(comments, comment_only, minimum, MIN_WAIVER)):
            yield minimum, "ha-tier1-min-instances-floor", "Tier-1 always-on services require min_instances >= 2 (R&D Std 4 §7.2)."


# Strict block-mapping paths. Ignore lists, scalar payloads, and templates;
# embedded fields in another Kubernetes kind are never configuration authority.
DOC_MARKER = re.compile(r"^(?:---|\.\.\.)(?:\s*#.*|\s*)$")
KEY = re.compile(r'''^( *)(?:((?:[A-Za-z0-9_./-]+|<<))|"((?:[A-Za-z0-9_./-]+|<<))"|'((?:[A-Za-z0-9_./-]+|<<))'):[ 	]*(.*)$''')
YAML_TOKEN = re.compile(r'''"(?:\.|[^"\])*"|'(?:''|[^'])*'|(?:^|(?<=\s))#.*$''')
YAML_BLOCK = re.compile(r"(?:[|>][+1-9-]{0,2})$")


class YamlValue(NamedTuple):
    line: int
    value: str


def yaml_documents(text):
    values, comments, stack = {}, {}, []
    block_indent = None
    opaque = None
    flow_depth = 0
    for n, line in enumerate(text.splitlines(), 1):
        if DOC_MARKER.fullmatch(line):
            if values:
                yield values, comments
            values, comments, stack = {}, {}, []
            block_indent = opaque = None
            flow_depth = 0
            continue
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if block_indent is not None:
            if indent > block_indent:
                continue
            block_indent = None
        tokens = list(YAML_TOKEN.finditer(line))
        if tokens and tokens[-1].group().startswith("#"):
            comment = tokens.pop()
            if not line[:comment.start()].strip() or KEY.fullmatch(line[:comment.start()].rstrip()):
                comments[n] = comment.group()
            line = line[:comment.start()].rstrip()
            if not line.strip():
                continue
        if flow_depth:
            # Continuation of a flow value is never a separate block key.
            flow = YAML_TOKEN.sub("", line)
            flow_depth = max(0, flow_depth + flow.count("{") + flow.count("[") - flow.count("}") - flow.count("]"))
            continue
        if opaque is not None:
            if indent > opaque or indent == opaque and line.lstrip().startswith("-"):
                continue
            opaque = None
        while stack and indent <= stack[-1][0]:
            stack.pop()
        match = KEY.fullmatch(line)
        if not match or (indent != 0 and not stack):
            # Indentless sequences cannot make list members sibling map keys.
            opaque = indent
            continue
        key = match[2] or match[3] or match[4]
        value = match[5].strip()
        path = (*[part for _, part in stack], key)
        values[path] = YamlValue(n, value)
        if not value:
            stack.append((indent, key))
        elif YAML_BLOCK.fullmatch(value):
            block_indent = indent
        elif value.startswith(("{", "[")):
            flow = YAML_TOKEN.sub("", value)
            flow_depth = max(0, flow.count("{") + flow.count("[") - flow.count("}") - flow.count("]"))
    if values:
        yield values, comments


def yaml_value(document, *path):
    row = document.get(path)
    if row is None:
        return ""
    value = row.value
    return value[1:-1] if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0] else value


def object_id(document):
    return tuple(yaml_value(document, *path) for path in (("apiVersion",), ("kind",), ("metadata", "namespace"),
                                                          ("metadata", "name"), ("metadata", "generateName")))


def kubernetes_findings(text, previous, added):
    if "Recreate" not in text and "Job" not in text:
        return
    # Do not interpret Helm template source as a concrete desired state.
    if re.search(r"(?m)^\s*{{[- ]", text):
        return
    comment_only = {n for n, line in enumerate(text.splitlines(), 1) if line.lstrip().startswith("#")}
    old_jobs = Counter(object_id(d) for d, _ in yaml_documents(previous) if yaml_value(d, "kind") == "Job")
    documents = list(yaml_documents(text))
    # Consume untouched identities first so an added Job is not hidden by an
    # existing document (including older minimally specified manifests).
    for doc, _ in documents:
        if yaml_value(doc, "kind") == "Job" and doc[("kind",)].line not in added:
            old_jobs[object_id(doc)] -= 1
    for doc, comments in documents:
        api, kind, *_ = object_id(doc)
        strategy = doc.get(("spec", "strategy", "type"))
        if (api == "apps/v1" and kind == "Deployment" and strategy and strategy.line in added
                and yaml_value(doc, "spec", "strategy", "type") == "Recreate"
                and not permitted(comments, comment_only, strategy.line, "ha-recreate-fenced")):
            yield strategy.line, "ha-no-unwaived-recreate", f"Use a rolling Deployment strategy unless the singleton is fenced ({HA} §7.2)."
        if kind != "Job" or api != "batch/v1" or doc[("kind",)].line not in added:
            continue
        identity = object_id(doc)
        if old_jobs[identity] > 0:
            old_jobs[identity] -= 1
            continue
        spec = doc.get(("spec",))
        ttl = doc.get(("spec", "ttlSecondsAfterFinished"))
        # Opaque flow mappings/aliases may contain a TTL; never report absence
        # when this block reader cannot prove it.
        opaque_spec = spec and spec.value and spec.value != "{}"
        merged_spec = ("spec", "<<") in doc
        if not opaque_spec and not merged_spec and not (ttl and ttl.value.lower() not in {"", "null", "~"}):
            yield doc[("kind",)].line, "k8s-job-ttl-required", f"Add spec.ttlSecondsAfterFinished to the Job ({HA} §7.4)."


def selector(document, prefix):
    return {path[-1]: yaml_value(document, *path) for path in document
            if path[:-1] == prefix and document[path].value}


def ha_autoscalers(documents):
    """Only a same-namespace PDB selecting the target's pods proves pairing."""
    workloads, budgets = {}, {}
    for doc, _ in documents:
        api, kind, ns, name, _ = object_id(doc)
        if api == "apps/v1" and kind in {"Deployment", "StatefulSet"} and name:
            labels = selector(doc, ("spec", "template", "metadata", "labels"))
            workloads[(ns, api, kind, name)] = labels
        elif api == "policy/v1" and kind == "PodDisruptionBudget":
            labels = selector(doc, ("spec", "selector", "matchLabels"))
            if labels and ("spec", "selector", "matchExpressions") not in doc:
                budgets.setdefault(ns, []).append(labels)
    for doc, comments in documents:
        kind = yaml_value(doc, "kind")
        if kind not in {"HorizontalPodAutoscaler", "ScaledObject"}:
            continue
        on = any(path[:-1] == ("metadata", "annotations") and path[-1].split("/")[-1] in
                 {"ha-tier-1", "always-on", "conformance.always-on"} and yaml_value(doc, *path) == "true"
                 for path in doc)
        on |= any(TIER.match(comment) and n <= doc[("kind",)].line for n, comment in comments.items())
        ref = ("spec", "scaleTargetRef")
        api = yaml_value(doc, *ref, "apiVersion") or ("apps/v1" if kind == "ScaledObject" else "")
        target_kind = yaml_value(doc, *ref, "kind") or ("Deployment" if kind == "ScaledObject" else "")
        ns = yaml_value(doc, "metadata", "namespace")
        name = yaml_value(doc, *ref, "name")
        labels = workloads.get((ns, api, target_kind, name), {})
        paired = any(labels.items() >= labels_to_match.items() for labels_to_match in budgets.get(ns, ()))
        floor = doc.get(("spec", "minReplicas" if kind == "HorizontalPodAutoscaler" else "minReplicaCount"))
        if floor and (on or paired):
            yield floor.line
