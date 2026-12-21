"""Fail-closed check allowing unrelated edits in a workflow whose base
migration-guard step uses `if:` or non-literal inputs, as long as the
top-level trigger/env/defaults/permissions and the guard job itself are
identical (with strict duplicate-key, anchor, alias, and merge-key refusal)."""
from __future__ import annotations

import yaml

_TOP_SCOPE_KEYS = ("on", "env", "defaults", "permissions")


class _StrictBaseLoader(yaml.BaseLoader):
    """BaseLoader that refuses duplicate keys, anchors, aliases, and merge keys."""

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

    def construct_mapping(self, node, deep=False):
        mapping: dict = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise yaml.YAMLError("YAML merge keys are forbidden")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise yaml.YAMLError("YAML mapping keys must be strings")
            if key in mapping:
                raise yaml.YAMLError(f"Duplicate YAML mapping key: {key!r}")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _top_scope(doc: dict) -> dict:
    return {k: (k in doc, doc.get(k)) for k in _TOP_SCOPE_KEYS}


def guard_job_unchanged(old_doc: object, new_blob: str | None, job: str) -> bool:
    if not isinstance(old_doc, dict) or new_blob is None:
        return False
    try:
        new_doc = yaml.load(new_blob, Loader=_StrictBaseLoader)
    except yaml.YAMLError:
        return False
    if not isinstance(new_doc, dict):
        return False
    if _top_scope(old_doc) != _top_scope(new_doc):
        return False
    old_jobs = old_doc.get("jobs")
    new_jobs = new_doc.get("jobs")
    if not isinstance(old_jobs, dict) or not isinstance(new_jobs, dict):
        return False
    old_job = old_jobs.get(job)
    new_job = new_jobs.get(job)
    if not isinstance(old_job, dict) or not isinstance(new_job, dict):
        return False
    return old_job == new_job


def allow_unchanged_guard_edit(root, git_fn, old_doc: object, new_entry, job: str, regular_modes) -> bool:
    new_blob = git_fn(root, "cat-file", "blob", new_entry[1]) if new_entry and new_entry[0] in regular_modes else None
    return guard_job_unchanged(old_doc, new_blob, job)
