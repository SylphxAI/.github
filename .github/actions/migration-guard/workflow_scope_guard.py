"""Fail-closed check allowing unrelated edits in a workflow whose base
migration-guard step uses `if:` or non-literal inputs, only when ALL
non-`jobs` top-level keys, the guard job itself, and every job in its
direct/transitive `needs:` closure are strictly unchanged."""
from dataclasses import dataclass
import yaml

_MERGE_TAG = "tag:yaml.org,2002:merge"
_STR_TAG = "tag:yaml.org,2002:str"
_TAG_RESOLVER = yaml.SafeLoader("")


@dataclass(frozen=True)
class _Scalar:
    plain: bool
    value: str
    tag: str


class _StrictBaseLoader(yaml.BaseLoader):
    """BaseLoader rejecting dupes (case-insensitive), anchors, aliases, merge,
    and non-string keys, while preserving scalar plain-vs-quoted style/tag."""

    def compose_node(self, parent, index):
        if isinstance(self.peek_event(), yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases are forbidden")
        return super().compose_node(parent, index)

    def compose_mapping_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden")
        return super().compose_mapping_node(anchor)

    def compose_sequence_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden")
        return super().compose_sequence_node(anchor)

    def compose_scalar_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden")
        return super().compose_scalar_node(anchor)

    def construct_scalar(self, node):
        if not isinstance(node, yaml.ScalarNode):
            raise yaml.YAMLError("Expected YAML scalar node")
        return _Scalar(node.style is None, node.value, node.tag)

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise yaml.YAMLError("Expected YAML mapping node")
        mapping: dict[str, object] = {}
        seen_fold: set[str] = set()
        for key_node, value_node in node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                raise yaml.YAMLError("YAML mapping keys must be strings")
            if key_node.tag == _MERGE_TAG or key_node.value == "<<":
                raise yaml.YAMLError("YAML merge keys are forbidden")
            if key_node.tag != _STR_TAG:
                raise yaml.YAMLError("YAML mapping keys must be strings")
            key = key_node.value
            if (
                key_node.style is None
                and key.casefold() != "on"
                and _TAG_RESOLVER.resolve(yaml.ScalarNode, key, (True, False)) != _STR_TAG
            ):
                raise yaml.YAMLError(f"Non-string YAML mapping key: {key!r}")
            folded = key.casefold()
            if folded in seen_fold:
                raise yaml.YAMLError(f"Duplicate YAML mapping key: {key!r}")
            seen_fold.add(folded)
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _parse_doc(blob: object) -> dict | None:
    if not isinstance(blob, str):
        return None
    try:
        doc = yaml.load(blob, Loader=_StrictBaseLoader)
    except yaml.YAMLError:
        return None
    return doc if isinstance(doc, dict) else None


def _non_jobs_scope(doc: dict) -> dict[str, object]:
    return {k: v for k, v in doc.items() if k.casefold() != "jobs"}


def _index_jobs(doc: dict) -> dict[str, tuple[str, object]] | None:
    matches = [v for k, v in doc.items() if k.casefold() == "jobs"]
    if len(matches) != 1 or not isinstance(matches[0], dict):
        return None
    return {k.casefold(): (k, v) for k, v in matches[0].items()}


def _parse_needs(job_def: dict) -> list[str] | None:
    needs_items = [v for k, v in job_def.items() if k.casefold() == "needs"]
    if not needs_items:
        return []
    raw = needs_items[0]
    if isinstance(raw, _Scalar):
        return [raw.value.casefold()] if raw.value and not (raw.plain and raw.value.casefold() in {"null", "~"}) else None
    if isinstance(raw, list):
        deps: list[str] = []
        for item in raw:
            if not isinstance(item, _Scalar) or not item.value:
                return None
            if item.plain and item.value.casefold() in {"null", "~"}:
                return None
            deps.append(item.value.casefold())
        return deps
    return None


def _needs_closure(jobs_ci: dict[str, tuple[str, object]], start_fold: str) -> set[str] | None:
    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(jid: str) -> bool:
        if jid in visiting:
            return False  # Cycle in needs graph fails closed.
        if jid in visited:
            return True
        entry = jobs_ci.get(jid)
        if entry is None or not isinstance(entry[1], dict):
            return False  # Missing or non-mapping job fails closed.
        visiting.add(jid)
        deps = _parse_needs(entry[1])
        if deps is None:
            return False
        for dep in deps:
            if not dfs(dep):
                return False
        visiting.remove(jid)
        visited.add(jid)
        return True

    return visited if dfs(start_fold) else None


def guard_job_unchanged(old_blob: object, new_blob: object, job: str) -> bool:
    if not isinstance(job, str) or not job:
        return False
    old_doc = _parse_doc(old_blob)
    new_doc = _parse_doc(new_blob)
    if old_doc is None or new_doc is None:
        return False
    if _non_jobs_scope(old_doc) != _non_jobs_scope(new_doc):
        return False
    old_jobs = _index_jobs(old_doc)
    new_jobs = _index_jobs(new_doc)
    if old_jobs is None or new_jobs is None:
        return False
    closure = _needs_closure(old_jobs, job.casefold())
    if closure is None:
        return False
    for jid in closure:
        old_item = old_jobs.get(jid)
        new_item = new_jobs.get(jid)
        if old_item is None or new_item is None:
            return False
        if old_item != new_item:
            return False
    return True


def allow_unchanged_guard_edit(root, git_fn, old_entry, new_entry, job: str, regular_modes) -> bool:
    if not old_entry or not new_entry:
        return False
    if old_entry[0] not in regular_modes or new_entry[0] not in regular_modes:
        return False
    old_blob = git_fn(root, "cat-file", "blob", old_entry[1])
    new_blob = git_fn(root, "cat-file", "blob", new_entry[1])
    return guard_job_unchanged(old_blob, new_blob, job)
