"""Conservative workspace proof using Git objects only (no package code or tools)."""

import json
import os
import posixpath
import re
import selectors
import subprocess
import time
import tomllib
from pathlib import PurePosixPath


class Unsupported(ValueError):
    """The workspace cannot be proven independent within this contract."""


def need(condition, reason="unsupported_workspace"):
    if not condition:
        raise Unsupported(reason)


COMPONENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
PATH = rf"{COMPONENT}(?:/{COMPONENT})*"
NAME = r"(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9_][A-Za-z0-9_.-]*"
REGULAR = {b"100644", b"100755"}
DEPENDENCY_FIELDS = ("dependencies", "dev-dependencies", "build-dependencies")
JS_FIELDS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")


def unique_object(items):
    result = {}
    for key, value in items:
        need(key not in result)
        result[key] = value
    return result


class Git:
    def __init__(self, cwd):
        self.cwd = cwd
        self.deadline = time.monotonic() + 2
        # No inherited revision rewrites, object/checkout overrides, external
        # config or lazy fetch. A missing object is a miss, not network work.
        self.env = {"PATH": os.defpath, "GIT_NO_REPLACE_OBJECTS": "1",
                    "GIT_GRAFT_FILE": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_LAZY_FETCH": "1",
                    "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}

    def __call__(self, *args):
        remaining = self.deadline - time.monotonic()
        need(remaining > 0, "git_proof_unavailable")
        with subprocess.Popen(["git", *args], cwd=self.cwd, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    result = bytearray()
                    while True:
                        remaining = self.deadline - time.monotonic()
                        need(remaining > 0 and selector.select(remaining), "git_proof_unavailable")
                        chunk = os.read(process.stdout.fileno(), 64 * 1024)
                        if not chunk:
                            break
                        result.extend(chunk)
                        need(len(result) <= 8_000_000, "git_proof_unavailable")
                need(process.wait(timeout=max(0, self.deadline - time.monotonic())) == 0,
                     "git_proof_unavailable")
                return bytes(result)
            finally:
                if process.poll() is None:
                    process.kill()


def records(data):
    need(not data or data.endswith(b"\0"), "git_proof_unavailable")
    return data[:-1].split(b"\0") if data else []


def diff(git, before, after):
    fields = records(git("diff-tree", "-r", "--raw", "--no-commit-id", "--no-renames",
                         "--no-ext-diff", "--no-textconv", "--no-abbrev", "--no-relative",
                         "--ignore-submodules=none", "-z", before, after, "--"))
    need(len(fields) % 2 == 0, "git_proof_unavailable")
    result = {}
    for row, path in zip(fields[::2], fields[1::2]):
        old, new, _, _, status = row[1:].split()
        need(row.startswith(b":") and status in (b"A", b"D", b"M")
             and old in REGULAR | {b"000000"} and new in REGULAR | {b"000000"}
             and path not in result, "shared_or_unowned_change")
        result[path] = row
    return result


def workspace_members(root, manifests, patterns):
    need(isinstance(patterns, list) and patterns)
    selected = set()
    for pattern in patterns:
        need(isinstance(pattern, str) and re.fullmatch(rf"{PATH}(?:/\*)?", pattern))
        if pattern.endswith("/*"):
            prefix = pattern[:-1]
            matches = {path for path in manifests if path.startswith(prefix)
                       and "/" not in path[len(prefix):]}
            need(matches)
            selected.update(matches)
        else:
            need(pattern in manifests)
            selected.add(pattern)
    need(selected == manifests and len(selected) <= 256)
    # Nested ownership is ambiguous (e.g. npm's parent build packs children).
    need(not any(str(p) in selected for path in selected for p in PurePosixPath(path).parents))
    return {path: root(path) for path in sorted(selected)}


def local_dependency(origin, value, members):
    need(isinstance(value, str) and value and not value.startswith("/")
         and all(part in (".", "..") or re.fullmatch(COMPONENT, part)
                 for part in value.split("/")))
    # Do not let normalization hide a walk above the Git root that later
    # re-enters it. No symlinks are accepted by the tree reader.
    parts = origin.split("/") if origin else []
    for part in value.split("/"):
        if part == "..":
            need(parts)
            parts.pop()
        elif part != ".":
            parts.append(part)
    path = "/".join(parts)
    need(path in members)
    return path


def cargo_graph(root, members):
    need("package" not in root and not ({"patch", "replace"} & root.keys()))
    workspace = root["workspace"]
    need(not workspace.get("exclude"))
    inherited = workspace.get("dependencies", {})
    names = {path: manifest["package"]["name"] for path, manifest in members.items()}
    need(all(isinstance(name, str) and re.fullmatch(COMPONENT, name) for name in names.values()))
    need(len(set(names.values())) == len(names))
    by_name = {name: path for path, name in names.items()}
    graph = {path: set() for path in members}
    for path, manifest in members.items():
        need(not ({"workspace", "patch", "replace"} & manifest.keys()))
        need(not manifest["package"].get("workspace"))
        for section in (manifest, *manifest.get("target", {}).values()):
            need(not ({"dev_dependencies", "build_dependencies"} & section.keys()))
            for field in DEPENDENCY_FIELDS:
                for key, value in section.get(field, {}).items():
                    origin = path
                    if isinstance(value, dict) and "workspace" in value:
                        need(value["workspace"] is True and not ({"path", "package"} & value.keys()))
                        value, origin = inherited[key], ""
                    # Even a same-name registry dependency is counted as a
                    # workspace edge: a false overlap is preferable to a miss.
                    need(isinstance(value, (str, dict)))
                    package = value.get("package", key) if isinstance(value, dict) else key
                    if package in by_name:
                        graph[path].add(by_name[package])
                    if isinstance(value, dict) and "path" in value:
                        target = local_dependency(origin, value["path"], members)
                        need(names[target] == package)
                        graph[path].add(target)
    return graph


def js_graph(root, members):
    names = {path: manifest["name"] for path, manifest in members.items()}
    need(all(isinstance(name, str) and re.fullmatch(NAME, name) for name in names.values()))
    need(len(set(names.values())) == len(names))
    by_name = {name: path for path, name in names.items()}

    def edges(path, manifest):
        need(not ({"overrides", "resolutions", "pnpm"} & manifest.keys())
             and (not path or "workspaces" not in manifest))
        connected = set()
        for field in JS_FIELDS:
            for key, value in manifest.get(field, {}).items():
                need(re.fullmatch(NAME, key) and isinstance(value, str))
                if key in by_name:
                    connected.add(by_name[key])
                protocol, _, spec = value.partition(":")
                if protocol in ("file", "link", "portal"):
                    connected.add(local_dependency(path, spec, members))
                elif protocol in ("npm", "workspace"):
                    alias = re.fullmatch(rf"({NAME})@([A-Za-z0-9.*^~<>=| +\-]+)", spec)
                    if alias and alias[1] in by_name:
                        connected.add(by_name[alias[1]])
                    elif protocol == "workspace":
                        need(key in by_name and re.fullmatch(r"[0-9.*^~<>=| +\-]+", spec))
                    else:
                        need(alias)
                else:
                    # No git, URLs, tarballs, or implicit local paths.
                    need(re.fullmatch(r"[A-Za-z0-9.*^~<>=| +\-]+", value))
        return connected

    need(not edges("", root))  # A root dependency on a member is shared.
    return {path: edges(path, manifest) for path, manifest in members.items()}


def graph(git, old):
    paths = {}
    for entry in records(git("ls-tree", "-r", "-z", old)):
        meta, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        path = raw_path.decode("utf-8")
        need(mode in REGULAR and kind == b"blob" and not re.search(r"[\\\r\n]", path))
        paths[path] = oid.decode("ascii")
    ecosystems = [m for m in ("Cargo.toml", "package.json")
                  if any(posixpath.basename(path) == m for path in paths)]
    need(len(ecosystems) == 1 and ecosystems[0] in paths)
    manifest = ecosystems[0]
    rust = manifest == "Cargo.toml"
    # Additional workspace authorities and dependency rewrites aren't modeled.
    need(not any(posixpath.basename(path) in {"pnpm-workspace.yaml", "pnpm-workspace.yml"}
                 or (rust and path.startswith(".cargo/") and path.endswith(("config", "config.toml")))
                 for path in paths))

    def parse(path):
        oid = paths[path]
        need(re.fullmatch(r"[0-9a-f]{40}", oid))
        text = git("cat-file", "blob", oid).decode("utf-8")
        need(len(text) <= 256_000)
        return tomllib.loads(text) if rust else json.loads(text, object_pairs_hook=unique_object)

    root = parse(manifest)
    patterns = root["workspace"]["members"] if rust else root["workspaces"]
    members = workspace_members(lambda p: parse(f"{p}/{manifest}"),
                                {p.rsplit("/", 1)[0] for p in paths if p.endswith(f"/{manifest}")},
                                patterns)
    return (cargo_graph if rust else js_graph)(root, members)


def affected(paths, dependencies):
    owners = set()
    for raw in paths:
        path = raw.decode("utf-8")
        # Only regular source under the conventional code/test directories is
        # eligible. Every manifest, lock, toolchain, config and shared/root path
        # (including build.rs) invalidates, regardless of which side edits it.
        owner = next((p for p in dependencies if path.startswith(p + "/")), None)
        need(owner and re.fullmatch(PATH, path), "shared_or_unowned_change")
        relative = path[len(owner) + 1:]
        need(relative.split("/", 1)[0] in {"src", "test", "tests"}
             and PurePosixPath(relative).suffix in {".rs", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
             and not re.search(r"(?:^|[/.\-_])(?:config|lock|toolchain|workflow|shared|build)(?:[/.\-_]|$)", relative, re.I),
             "shared_or_unowned_change")
        owners.add(owner)
    need(owners, "empty_subtree_delta")
    reverse = {p: set() for p in dependencies}
    for consumer, inputs in dependencies.items():
        for provider in inputs:
            reverse[provider].add(consumer)
    return closure(closure(owners, reverse), dependencies)


def closure(seed, edges):
    seen, pending = set(seed), list(seed)
    while pending:
        for node in edges[pending.pop()] - seen:
            seen.add(node)
            pending.append(node)
    return seen


def prove(cwd, base, source, queue, source_tree, queue_tree):
    git = Git(cwd)
    try:
        need(git("rev-parse", "--is-shallow-repository") == b"false\n", "git_proof_unavailable")
        old = git("merge-base", "--all", base, source).decode("ascii").strip()
        need(re.fullmatch(r"[0-9a-f]{40}", old), "ambiguous_merge_base")
        need(git("rev-parse", f"{source}^{{tree}}", f"{queue}^{{tree}}")
             == f"{source_tree}\n{queue_tree}\n".encode("ascii"), "git_proof_unavailable")
        main, pr = diff(git, old, base), diff(git, old, source)
        # Compare full blob/mode transitions, not only path names: no extra,
        # dropped, or conflict-resolved content may be carried by the queue.
        need(not main.keys() & pr.keys() and diff(git, base, queue) == pr,
             "queue_delta_mismatch")
        dependencies = graph(git, old)
        need(not affected(main, dependencies) & affected(pr, dependencies), "affected_subtrees_overlap")
        return old
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unsupported("git_proof_unavailable") from exc
    except (KeyError, AttributeError, TypeError, UnicodeError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        raise Unsupported("unsupported_workspace") from exc
