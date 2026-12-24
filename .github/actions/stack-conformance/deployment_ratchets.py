"""Line-scoped HQ #523 / #713 checks on literal deploy configuration (no rendering)."""
from __future__ import annotations

import datetime
import re
import tomllib
from collections import Counter
from pathlib import PurePosixPath
from typing import NamedTuple

HA = "org:standards/rd-ops-interfaces-telemetry-money-and-sre-paper"
STD2 = "org:standards/architecture-isolation-security-and-custody-paper"
FAL_KEY_RULE = "no-direct-fal-key"
CRONJOB_BOUNDS_RULE = "k8s-cronjob-bounds-required"
OPT_OUT_TTL_RULE = "product-standard-opt-out-ttl"
OPT_OUT_MAX_DAYS = 90
COMMERCIAL_GATE = "autonomous_commercial_os"
COMMERCIAL_OPT_OUT_MAX_DAYS = 30
COMMERCIAL_MIN_HOLDOUT_PCT = 5
POSITIVE_INT = re.compile(r"^[1-9]\d*$")
NON_NEGATIVE_INT = re.compile(r"^\d+$")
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
    prev_docs = list(yaml_documents(previous))
    old_jobs = Counter(object_id(d) for d, _ in prev_docs if yaml_value(d, "kind") == "Job")
    old_cronjobs = Counter(object_id(d) for d, _ in prev_docs if yaml_value(d, "kind") == "CronJob")
    documents = list(yaml_documents(text))
    # Consume untouched identities first so an added Job/CronJob is not hidden
    # by an existing document (including older minimally specified manifests).
    for doc, _ in documents:
        kind = yaml_value(doc, "kind")
        if kind == "Job" and doc[("kind",)].line not in added:
            old_jobs[object_id(doc)] -= 1
        elif kind == "CronJob" and doc[("kind",)].line not in added:
            old_cronjobs[object_id(doc)] -= 1
    for doc, comments in documents:
        api, kind, *_ = object_id(doc)
        strategy = doc.get(("spec", "strategy", "type"))
        if (api == "apps/v1" and kind == "Deployment" and strategy and strategy.line in added
                and yaml_value(doc, "spec", "strategy", "type") == "Recreate"
                and not permitted(comments, comment_only, strategy.line, "ha-recreate-fenced")):
            yield strategy.line, "ha-no-unwaived-recreate", f"Use a rolling Deployment strategy unless the singleton is fenced ({HA} §7.2)."
        if kind == "Job" and api == "batch/v1" and doc[("kind",)].line in added:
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
        elif kind == "CronJob" and api == "batch/v1" and doc[("kind",)].line in added:
            identity = object_id(doc)
            if old_cronjobs[identity] > 0:
                old_cronjobs[identity] -= 1
                continue
            # Kustomize strategic-merge patches omit spec.schedule and inherit bounds from base.
            if not yaml_value(doc, "spec", "schedule"):
                continue
            spec = doc.get(("spec",))
            jt_spec = doc.get(("spec", "jobTemplate", "spec"))
            opaque = ((spec and spec.value and spec.value != "{}")
                      or (jt_spec and jt_spec.value and jt_spec.value != "{}")
                      or ("spec", "<<") in doc
                      or ("spec", "jobTemplate", "<<") in doc
                      or ("spec", "jobTemplate", "spec", "<<") in doc)
            if opaque:
                continue
            missing = []
            concurrency = yaml_value(doc, "spec", "concurrencyPolicy")
            if concurrency not in {"Forbid", "Replace"}:
                missing.append("spec.concurrencyPolicy (Forbid or Replace)")
            deadline = yaml_value(doc, "spec", "jobTemplate", "spec", "activeDeadlineSeconds")
            if not POSITIVE_INT.fullmatch(deadline):
                missing.append("spec.jobTemplate.spec.activeDeadlineSeconds (> 0)")
            succ = yaml_value(doc, "spec", "successfulJobsHistoryLimit")
            fail = yaml_value(doc, "spec", "failedJobsHistoryLimit")
            ttl = yaml_value(doc, "spec", "jobTemplate", "spec", "ttlSecondsAfterFinished")
            has_history = bool(NON_NEGATIVE_INT.fullmatch(succ) and NON_NEGATIVE_INT.fullmatch(fail))
            has_ttl = bool(NON_NEGATIVE_INT.fullmatch(ttl))
            if not (has_history or has_ttl):
                missing.append("successfulJobsHistoryLimit/failedJobsHistoryLimit or ttlSecondsAfterFinished")
            if missing:
                yield doc[("kind",)].line, CRONJOB_BOUNDS_RULE, (
                    f"Bound CronJob lifecycle ({', '.join(missing)}) so hung runs cannot deadlock or accumulate zombies "
                    f"(HQ #713, {STD2} A12/G12)."
                )


def _parse_iso_date(value):
    if isinstance(value, datetime.datetime):
        return None
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        try:
            return datetime.date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _opt_out_gates(data):
    gates = {}
    if not isinstance(data, dict):
        return gates
    raw_gates = data.get("gates")
    if isinstance(raw_gates, dict):
        for key, value in raw_gates.items():
            if key == "runtime" and isinstance(value, dict):
                for rkey, rval in value.items():
                    if rval == "opt_out":
                        gates[rkey] = True
            elif value == "opt_out":
                gates[key] = True
    return gates


def _opt_out_snapshot(data, gate):
    opt_outs = data.get("opt_outs") if isinstance(data, dict) else None
    entry = opt_outs.get(gate) if isinstance(opt_outs, dict) else None
    return (_opt_out_gates(data).get(gate, False), entry if isinstance(entry, dict) else entry)


def _product_standard_lines(text):
    gate_lines = {}
    section_lines = {}
    section_ranges = {}
    current_opt_out = None
    in_gates = False
    lines = text.splitlines()
    for n, raw in enumerate(lines, 1):
        code = TOML_TOKENS.sub(lambda m: "" if m[0].startswith("#") else m[0], raw).strip()
        if not code:
            continue
        if code.startswith("["):
            if current_opt_out is not None:
                section_ranges[current_opt_out] = (section_lines[current_opt_out], n - 1)
                current_opt_out = None
            m_opt = re.fullmatch(r'\[\s*opt_outs\s*\.\s*(?:"([^"]+)"|\'([^\']+)\'|([A-Za-z0-9_.-]+))\s*\]', code)
            if m_opt:
                current_opt_out = m_opt[1] or m_opt[2] or m_opt[3]
                section_lines[current_opt_out] = n
                in_gates = False
            else:
                in_gates = bool(re.fullmatch(r"\[\s*gates(?:\s*\.\s*runtime)?\s*\]", code))
            continue
        if in_gates:
            m_gate = re.match(r'^(?:"([^"]+)"|\'([^\']+)\'|([A-Za-z0-9_.-]+))\s*=\s*["\']opt_out["\']', code)
            if m_gate:
                gate_lines[m_gate[1] or m_gate[2] or m_gate[3]] = n
    if current_opt_out is not None:
        section_ranges[current_opt_out] = (section_lines[current_opt_out], len(lines))
    return gate_lines, section_lines, section_ranges


def product_standard_findings(text, previous, added):
    """Enforce decaying time-bounded opt-outs in product-standard.toml / game-standard.toml (R&D Std 1 §3 / HQ #713)."""
    try:
        data = tomllib.loads(text)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    try:
        prev_data = tomllib.loads(previous) if previous else {}
    except ValueError:
        prev_data = {}
    if not isinstance(prev_data, dict):
        prev_data = {}

    commercial = data.get("commercial")
    prev_commercial = prev_data.get("commercial")
    if commercial is not None and commercial != prev_commercial:
        comm_line = next((n for n, raw in enumerate(text.splitlines(), 1) if re.match(r"^\s*\[\s*commercial\s*\]", raw)), 1)
        if not isinstance(commercial, dict):
            yield comm_line, OPT_OUT_TTL_RULE, "[commercial] must be a TOML table declaring growth_level (0|1|2) (R&D Std 1 G0.8, HQ #965)."
        else:
            lvl = commercial.get("growth_level")
            if isinstance(lvl, bool) or not isinstance(lvl, int) or lvl not in (0, 1, 2):
                yield comm_line, OPT_OUT_TTL_RULE, "[commercial].growth_level must be integer 0, 1, or 2 (R&D Std 1 G0.8, HQ #965)."
            elif lvl >= 1:
                holdout = commercial.get("holdout_pct_min")
                if holdout is None or isinstance(holdout, bool) or not isinstance(holdout, int) or holdout < COMMERCIAL_MIN_HOLDOUT_PCT:
                    yield comm_line, OPT_OUT_TTL_RULE, (
                        f"[commercial].holdout_pct_min must be an integer >= {COMMERCIAL_MIN_HOLDOUT_PCT} when growth_level >= 1 "
                        f"(R&D Std 1 G0.8, HQ #965)."
                    )

    gates = _opt_out_gates(data)
    opt_outs = data.get("opt_outs") if isinstance(data.get("opt_outs"), dict) else {}
    candidates = sorted(set(gates) | set(opt_outs))
    if not candidates:
        return
    gate_lines, section_lines, section_ranges = _product_standard_lines(text)
    for gate in candidates:
        changed = _opt_out_snapshot(data, gate) != _opt_out_snapshot(prev_data, gate)
        g_line = gate_lines.get(gate)
        s_range = section_ranges.get(gate)
        touched = (g_line in added) or (s_range is not None and any(ln in added for ln in range(s_range[0], s_range[1] + 1)))
        if not (changed or touched):
            continue
        line = section_lines.get(gate) or g_line or 1
        max_days = COMMERCIAL_OPT_OUT_MAX_DAYS if gate == COMMERCIAL_GATE else OPT_OUT_MAX_DAYS
        entry = opt_outs.get(gate)
        if not isinstance(entry, dict):
            yield line, OPT_OUT_TTL_RULE, (
                f"Gate opt_out '{gate}' must declare [opt_outs.\"{gate}\"] with reason and ISO expires_at <= {max_days}d "
                f"(R&D Std 1 §3, HQ #713)."
            )
            continue
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            yield line, OPT_OUT_TTL_RULE, (
                f"Gate opt_out '{gate}' requires a non-empty reason in [opt_outs.\"{gate}\"] (R&D Std 1 §3, HQ #713)."
            )
            continue
        if gate == COMMERCIAL_GATE and entry.get("not_applicable") is True:
            continue
        expires = _parse_iso_date(entry.get("expires_at"))
        if expires is None:
            yield line, OPT_OUT_TTL_RULE, (
                f"Gate opt_out '{gate}' requires an explicit ISO expires_at (YYYY-MM-DD) — eternal waivers are forbidden "
                f"(DM #1085/#1089, HQ #713)."
            )
            continue
        if "reviewed_at" in entry:
            reviewed = _parse_iso_date(entry.get("reviewed_at"))
            if reviewed is None:
                yield line, OPT_OUT_TTL_RULE, (
                    f"Gate opt_out '{gate}' has invalid reviewed_at; use ISO YYYY-MM-DD (R&D Std 1 §3, HQ #713)."
                )
                continue
            span = (expires - reviewed).days
            if span <= 0 or span > max_days:
                yield line, OPT_OUT_TTL_RULE, (
                    f"Gate opt_out '{gate}' expires_at ({expires.isoformat()}) must be 1..={max_days} days after "
                    f"reviewed_at ({reviewed.isoformat()}); got {span}d (R&D Std 1 §3, HQ #713/#965)."
                )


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


# DEC-0220: include deployment bindings and utility scripts, not just HTTP clients.
FAL_KEY_RE = re.compile(r"\bFAL_(?:API_)?KEY\b")


def fal_key_path(path, architecture):
    p = PurePosixPath(path.lower())
    return (p.suffix in architecture.project_portability.SOURCE | {".mts", ".cts"} or p.suffix in architecture.project_portability.CONFIG
            or p.suffix in {".env", ".tf", ".jsonc", ".vue", ".svelte", ".ps1", ".zsh"}
            or p.name.startswith((".env", "dockerfile", "makefile", "containerfile")))


def fal_key_findings(text, added):
    if "FAL_" not in text:
        return
    for number, line in enumerate(text.split("\n"), 1):
        if number in added and FAL_KEY_RE.search(line):
            yield number, FAL_KEY_RULE, "DEC-0220: use Sylphx AI Gateway, not a direct FAL credential."
