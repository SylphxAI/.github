"""Inventory git-tracked recipes and parse explicitly declared runtime stages."""
from __future__ import annotations

import json
import posixpath
import re

HOSTED_RECIPE = "hosted-dockerfile"


def dockerfiles(data) -> list[str]:
    """Every `dockerfile = "..."` value anywhere in a parsed sylphx.toml."""
    found = list(data.get("_dockerfiles", [])) if isinstance(data, dict) else []
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "dockerfile" and isinstance(value, str):
                    found.append(value)
                else:
                    stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
    return sorted(set(found))


def final_stage(text: str) -> tuple[str | None, list[str]]:
    """The base image of the last stage (following `FROM <stage>` aliases) and
    the words of its command: ENTRYPOINT then CMD, exec or shell form."""
    stages: dict[str, str] = {}
    image = None
    entrypoint: list[str] = []
    cmd: list[str] = []
    for raw in text.splitlines():
        m = re.match(r"^\s*(FROM|CMD|ENTRYPOINT)\s+(.*)$", raw, re.IGNORECASE)
        if not m:
            continue
        op, rest = m.group(1).upper(), m.group(2).strip()
        if op == "FROM":
            words = [w for w in rest.split() if not w.startswith("--")]
            if not words:
                continue
            image = stages.get(words[0].lower(), words[0])
            if len(words) >= 3 and words[1].lower() == "as":
                stages[words[2].lower()] = image
            entrypoint, cmd = [], []
            continue
        try:
            words = json.loads(rest) if rest.startswith("[") else rest.split()
        except ValueError:
            words = rest.split()
        words = [w for w in words if isinstance(w, str)]
        if op == "ENTRYPOINT":
            entrypoint = words
        else:
            cmd = words
    return image, entrypoint + cmd


def image_name(image: str) -> str:
    image = image.split("@", 1)[0]
    name = image.rsplit("/", 1)[-1]
    return name.split(":", 1)[0].lower()


def dockerfile_path(path: str) -> bool:
    parts = posixpath.basename(path).lower().split(".")
    return parts[-1] != "dockerignore" and "dockerfile" in (parts[0], parts[-1])


def hosted_recipes(tree, named, parse_toml) -> set[tuple[str, str]]:
    # Count implicit inputs too. Never fetch recipe blobs just for this check.
    recipes = {("", path) for path in tree.entries() if dockerfile_path(path)}
    for path in named(tree, "sylphx.toml"):
        for ref in dockerfiles(parse_toml(tree.read(path) or "")):
            if ref and not dockerfile_path(ref):
                recipes.add((path, posixpath.normpath(ref)))
    return recipes


def check_hosted_recipes(head, base, repository, errors, *, named, parse_toml, platform_ratchets, catalog):
    repo = repository.lower()
    if repo.partition("/")[0] not in platform_ratchets.GROUP_ORGS:
        return []
    if not (platform_ratchets.product_repository(repo, catalog)
            or named(head, "sylphx.toml") or (base and named(base, "sylphx.toml"))):
        return []
    current = hosted_recipes(head, named, parse_toml)
    if base is not None:
        for manifest, path in sorted(current - hosted_recipes(base, named, parse_toml)):
            via = f" via {manifest!r}" if manifest else ""
            errors.append(f"new {HOSTED_RECIPE} {path!r}{via}. Use Zero-Config Hosting; "
                          "justify exceptional native images in shared policy before adoption.")
    return [{"manifest": manifest or None, "path": path} for manifest, path in sorted(current)]
