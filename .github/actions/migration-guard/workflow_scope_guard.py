"""Fail-closed check allowing unrelated edits in a workflow whose base
migration-guard step uses `if:` or non-literal inputs, only when ALL
protected workflow and job fields remain unchanged and no sibling spoofs
check names. The only permission change allowed is moving inherited read
grants to job scope without expanding them."""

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
    explicit tags, and non-string keys, while preserving scalar style/tag."""

    def _reject_tag(self) -> None:
        ev = self.peek_event()
        if getattr(ev, "tag", None) is not None:
            raise yaml.YAMLError(f"Explicit YAML tag forbidden: {ev.tag!r}")

    def compose_node(self, parent, index):
        if isinstance(self.peek_event(), yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases are forbidden")
        return super().compose_node(parent, index)

    def compose_mapping_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden")
        self._reject_tag()
        return super().compose_mapping_node(anchor)

    def compose_sequence_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden")
        self._reject_tag()
        return super().compose_sequence_node(anchor)

    def compose_scalar_node(self, anchor):
        if anchor is not None:
            raise yaml.YAMLError("YAML anchors are forbidden")
        self._reject_tag()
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


def _ci_lookup(mapping: dict, target: str) -> tuple[bool, object]:
    folded = target.casefold()
    for k, v in mapping.items():
        if k.casefold() == folded:
            return (True, v)
    return (False, None)


def _non_jobs_scope(doc: dict) -> dict[str, object]:
    return {k: v for k, v in doc.items() if k.casefold() != "jobs"}


def _index_jobs(doc: dict) -> tuple[str, dict[str, tuple[str, object]]] | None:
    matches = [(k, v) for k, v in doc.items() if k.casefold() == "jobs"]
    if len(matches) != 1 or not isinstance(matches[0][1], dict):
        return None
    jobs_key, jobs_val = matches[0]
    return (jobs_key, {k.casefold(): (k, v) for k, v in jobs_val.items()})


def _parse_needs(job_def: dict) -> list[str] | None:
    present, raw = _ci_lookup(job_def, "needs")
    if not present:
        return []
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
            return False
        if jid in visited:
            return True
        entry = jobs_ci.get(jid)
        if entry is None or not isinstance(entry[1], dict):
            return False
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


def _guard_name_spec(guard_key: str, guard_def: dict) -> tuple[set[str], bool]:
    names = {guard_key.strip().casefold()}
    dynamic = False
    has_name, name_val = _ci_lookup(guard_def, "name")
    if has_name:
        if not isinstance(name_val, _Scalar) or "${{" in name_val.value:
            dynamic = True
        else:
            names.add(name_val.value.strip().casefold())
    has_strategy, strat_val = _ci_lookup(guard_def, "strategy")
    if has_strategy:
        if not isinstance(strat_val, dict):
            dynamic = True
        else:
            has_matrix, _ = _ci_lookup(strat_val, "matrix")
            if has_matrix:
                dynamic = True
    return names, dynamic


def _top_perm_empty_or_contents_read(doc: dict) -> bool:
    has_perm, perm = _ci_lookup(doc, "permissions")
    if not has_perm or not isinstance(perm, dict):
        return False
    if len(perm) == 0:
        return True
    if len(perm) == 1:
        k, v = next(iter(perm.items()))
        return k.casefold() == "contents" and isinstance(v, _Scalar) and v.value.casefold() == "read"
    return False


def _without_permissions(mapping: dict) -> dict:
    return {k: v for k, v in mapping.items() if k.casefold() != "permissions"}


def _read_only_perm(perm: object) -> bool:
    return type(perm) is dict and all(
        isinstance(k, str) and "${{" not in k
        and isinstance(v, _Scalar) and v.tag == _STR_TAG and v.value in {"read", "none"}
        for k, v in perm.items()
    )


def _perm_leq(new_perm: object, allowed_base_perm: object) -> bool:
    if not _read_only_perm(new_perm) or not _read_only_perm(allowed_base_perm):
        return False
    for scope, value in new_perm.items():
        present, allowed = _ci_lookup(allowed_base_perm, scope)
        if not present or (value.value == "read" and allowed.value != "read"):
            return False
    return True


def _relocation_base(old_scope: dict, new_scope: dict) -> dict | None:
    _, old_perm = _ci_lookup(old_scope, "permissions")
    _, new_perm = _ci_lookup(new_scope, "permissions")
    if (
        old_perm and _read_only_perm(old_perm) and new_perm == {}
        and _without_permissions(old_scope) == _without_permissions(new_scope)
    ):
        return old_perm
    return None


def _relocated_job_permissions_safe(old_def: dict, new_def: dict, base_perm: dict) -> bool:
    old_has_perm, old_perm = _ci_lookup(old_def, "permissions")
    new_has_perm, new_perm = _ci_lookup(new_def, "permissions")
    if old_has_perm:
        return (new_has_perm, new_perm) == (old_has_perm, old_perm)
    return not new_has_perm or _perm_leq(new_perm, base_perm)


def _siblings_safe(
    old_jobs: dict[str, tuple[str, object]],
    new_jobs: dict[str, tuple[str, object]],
    closure: set[str],
    guard_names: set[str],
    guard_dynamic_name: bool,
    old_top_perm_safe: bool,
    relocation_base: dict | None,
) -> bool:
    # Block deleting any non-closure sibling that pinned permissions:.
    for jid, old_item in old_jobs.items():
        if jid in closure or jid in new_jobs:
            continue
        if isinstance(old_item[1], dict):
            old_has_perm, _ = _ci_lookup(old_item[1], "permissions")
            if old_has_perm and (not old_top_perm_safe or relocation_base is not None):
                return False
    for jid, new_item in new_jobs.items():
        if jid in closure:
            continue
        old_item = old_jobs.get(jid)
        if old_item == new_item:
            continue
        new_key, new_def = new_item
        if not isinstance(new_def, dict):
            return False
        # Block permissions addition, modification, or removal on changed siblings,
        # and require top-level permissions: {} or contents: read for added siblings.
        new_has_perm, new_perm = _ci_lookup(new_def, "permissions")
        if relocation_base is not None and old_item is not None:
            # Only an existing inheriting job may receive the old read grants.
            old_key, old_def = old_item
            if (
                old_key != new_key or not isinstance(old_def, dict)
                or _ci_lookup(old_def, "permissions")[0]
                or _without_permissions(old_def) != _without_permissions(new_def)
                or not _relocated_job_permissions_safe(old_def, new_def, relocation_base)
            ):
                return False
        elif old_item is None or not isinstance(old_item[1], dict):
            if new_has_perm or not old_top_perm_safe:
                return False
        else:
            old_has_perm, old_perm = _ci_lookup(old_item[1], "permissions")
            if (new_has_perm, new_perm) != (old_has_perm, old_perm):
                return False
        # Dynamic guard names cannot safely permit any changed/added sibling.
        if guard_dynamic_name:
            return False
        # Block editing/adding any sibling with strategy: or job-level uses: in either old or new
        # (prevents matrix name spoofing, reusable check-name spoofing, and secrets: inherit escalation).
        for risk_key in ("strategy", "uses"):
            new_has_k, _ = _ci_lookup(new_def, risk_key)
            old_has_k = (
                _ci_lookup(old_item[1], risk_key)[0]
                if old_item is not None and isinstance(old_item[1], dict)
                else False
            )
            if old_has_k or new_has_k:
                return False
        # Block check-name spoofing or dynamic names on changed siblings.
        if new_key.strip().casefold() in guard_names:
            return False
        has_sib_name, sib_name = _ci_lookup(new_def, "name")
        if has_sib_name:
            if not isinstance(sib_name, _Scalar) or "${{" in sib_name.value:
                return False
            if sib_name.value.strip().casefold() in guard_names:
                return False
    return True


def _only_final_script_changed(old: dict, new: dict) -> bool:
    """The last inline script cannot affect a completed migration guard.

    Keep every step, permission, condition and input identical. Permit only
    script text in an existing final run step, with no new Actions expressions.
    Never apply to dependencies: they can affect the guard through outputs.
    """
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    steps = old.get("steps")
    if not isinstance(steps, list) or not steps or not isinstance(steps[-1], dict):
        return False
    new_steps = new.get("steps")
    if not isinstance(new_steps, list) or not new_steps or not isinstance(new_steps[-1], dict):
        return False
    if not any(isinstance(step, dict) and isinstance(step.get("uses"), _Scalar)
               and step["uses"].value.partition("@")[0].casefold() == "sylphxai/.github/.github/actions/migration-guard"
               for step in steps[:-1]):
        return False
    for step in (steps[-1], new_steps[-1]):
        script = step.get("run")
        if (not isinstance(script, _Scalar) or script.tag != _STR_TAG or "${{" in script.value
                or _ci_lookup(step, "uses")[0] or _ci_lookup(step, "id")[0]):
            return False
    return new == {**old, "steps": [*steps[:-1], {**steps[-1], "run": new_steps[-1]["run"]}]}


def guard_job_unchanged(old_blob: object, new_blob: object, job: str) -> bool:
    if not isinstance(job, str) or not job:
        return False
    old_doc = _parse_doc(old_blob)
    new_doc = _parse_doc(new_blob)
    if old_doc is None or new_doc is None:
        return False
    old_scope, new_scope = _non_jobs_scope(old_doc), _non_jobs_scope(new_doc)
    relocation_base = None
    if old_scope != new_scope:
        relocation_base = _relocation_base(old_scope, new_scope)
        if relocation_base is None:
            return False
    old_indexed = _index_jobs(old_doc)
    new_indexed = _index_jobs(new_doc)
    if old_indexed is None or new_indexed is None:
        return False
    old_jobs_key, old_jobs = old_indexed
    new_jobs_key, new_jobs = new_indexed
    if old_jobs_key != new_jobs_key:
        return False
    start_fold = job.casefold()
    closure = _needs_closure(old_jobs, start_fold)
    if closure is None:
        return False
    for jid in closure:
        old_item = old_jobs.get(jid)
        new_item = new_jobs.get(jid)
        if relocation_base is None:
            if old_item is None or new_item is None:
                return False
            if old_item != new_item and not (
                jid == start_fold and old_item[0] == new_item[0]
                and _only_final_script_changed(old_item[1], new_item[1])
            ):
                return False
        elif old_item is None or new_item is None:
            return False
        else:
            old_key, old_def = old_item
            new_key, new_def = new_item
            if (
                old_key != new_key or not isinstance(old_def, dict) or not isinstance(new_def, dict)
                or _without_permissions(old_def) != _without_permissions(new_def)
                or not _relocated_job_permissions_safe(old_def, new_def, relocation_base)
            ):
                return False
    guard_key, guard_def = old_jobs[start_fold]
    if not isinstance(guard_def, dict):
        return False
    guard_names, guard_dynamic_name = _guard_name_spec(guard_key, guard_def)
    return _siblings_safe(
        old_jobs,
        new_jobs,
        closure,
        guard_names,
        guard_dynamic_name,
        _top_perm_empty_or_contents_read(old_doc),
        relocation_base,
    )


def allow_unchanged_guard_edit(root, git_fn, old_entry, new_entry, job: str, regular_modes) -> bool:
    if not old_entry or not new_entry:
        return False
    if old_entry[0] not in regular_modes or new_entry[0] not in regular_modes:
        return False
    old_blob = git_fn(root, "cat-file", "blob", old_entry[1])
    new_blob = git_fn(root, "cat-file", "blob", new_entry[1])
    return guard_job_unchanged(old_blob, new_blob, job)
