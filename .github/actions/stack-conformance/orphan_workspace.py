"""Zero-regex tomllib detector for orphan Cargo workspaces and unlisted/excluded crates."""
from pathlib import PurePosixPath
import re
import tomllib

ORPHAN_WORKSPACE = "no-orphan-cargo-workspace"
FIXTURE_PARTS = frozenset({
    "fixture", "fixtures", "testdata", "test-fixtures", "examples", "templates",
    "vendor", "third_party", "target",
})


def _glob_to_regex(pat):
    parts = pat.strip("/").split("/")
    out = []
    for part in parts:
        if part == "**":
            out.append("(?:.+/)?")
            continue
        seg = "".join("[^/]*" if ch == "*" else "[^/]" if ch == "?" else re.escape(ch) for ch in part)
        out.append(seg + "/")
    return "^" + "".join(out).rstrip("/") + "$"


def _match_patterns(ws_dir, pkg_dir, patterns):
    rel = pkg_dir if ws_dir == "." else str(PurePosixPath(pkg_dir).relative_to(ws_dir))
    for pat in patterns:
        if isinstance(pat, str) and pat.strip("/") and re.match(_glob_to_regex(pat), rel):
            return True
    return False


def _is_fixture_manifest(path):
    return any(part in FIXTURE_PARTS for part in PurePosixPath(path).parts[:-1])


def _orphan_cargo_manifests(tree, paths, skip, row):
    manifests = sorted(
        p for p in paths
        if PurePosixPath(p).name == "Cargo.toml" and not skip(p) and not _is_fixture_manifest(p)
    )
    if "Cargo.toml" not in manifests:
        return {}
    tree._prefetch(manifests)
    try:
        root_doc = tomllib.loads(tree.read("Cargo.toml", encoding_errors="replace") or "")
    except tomllib.TOMLDecodeError:
        return {}
    root_ws = root_doc.get("workspace")
    if not isinstance(root_ws, dict):
        return {}
    workspaces = {".": (list(root_ws.get("members") or []), list(root_ws.get("exclude") or []))}
    packages = {}
    nested_workspaces = {}
    for path in manifests:
        if path == "Cargo.toml":
            continue
        try:
            doc = tomllib.loads(tree.read(path, encoding_errors="replace") or "")
        except tomllib.TOMLDecodeError:
            continue
        directory = str(PurePosixPath(path).parent)
        ws = doc.get("workspace")
        if isinstance(ws, dict):
            workspaces[directory] = (list(ws.get("members") or []), list(ws.get("exclude") or []))
            nested_workspaces[directory] = path
        if isinstance(doc.get("package"), dict):
            packages[directory] = path
    orphans = {}
    for _, path in sorted(nested_workspaces.items()):
        orphans[("nested-workspace", path)] = row(
            path, ORPHAN_WORKSPACE,
            f"Nested Cargo [workspace] at '{path}' sits outside the root workspace. "
            f"Register its crates in root Cargo.toml [workspace].members instead of creating an orphan workspace.",
        )
    for pkg_dir, path in sorted(packages.items()):
        enclosing = "."
        for parent in PurePosixPath(pkg_dir).parents:
            pdir = str(parent)
            if pdir in workspaces:
                enclosing = pdir
                break
        members, excludes = workspaces[enclosing]
        in_members = _match_patterns(enclosing, pkg_dir, members)
        in_excludes = _match_patterns(enclosing, pkg_dir, excludes)
        if not in_members or in_excludes:
            ws_label = "root Cargo.toml" if enclosing == "." else f"'{enclosing}/Cargo.toml'"
            orphans[("unlisted-package", path)] = row(
                path, ORPHAN_WORKSPACE,
                f"Cargo package '{path}' is not an active member of {ws_label} [workspace].members "
                f"(unlisted or excluded). Add it to workspace members so CI compiles and tests it.",
            )
    return orphans


def orphan_workspace_findings(head, base, current, previous, added, removed, changed, skip, row):
    touched = added | removed | set(changed)
    if not any(PurePosixPath(p).name == "Cargo.toml" for p in touched):
        return
    after = _orphan_cargo_manifests(head, current, skip, row)
    if not after:
        return
    before = _orphan_cargo_manifests(base, previous, skip, row)
    for key in sorted(after):
        if key not in before:
            yield after[key]
