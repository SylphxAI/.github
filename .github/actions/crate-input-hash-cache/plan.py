#!/usr/bin/env python3
"""Build a conservative test plan. Never publish or grant trust to cache entries."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import tomllib


SCHEMA = 'sylphx-crate-input-v1'
HEX = re.compile(r'[0-9a-f]{64}')
PACKAGE = re.compile(r'[a-zA-Z0-9_-]+')
LOCK_DEP = re.compile(r'([^ ]+)(?: ([^ ]+)(?: \((.+)\))?)?')


class Unsafe(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Unsafe(reason)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def digest(value):
    return hashlib.sha256(canonical(value).encode('ascii')).hexdigest()


class Budget:
    def __init__(self, seconds=1.8):
        self.end = time.monotonic() + seconds

    def remaining(self):
        seconds = self.end - time.monotonic()
        require(seconds > 0, 'budget-exhausted')
        return seconds

    def run(self, cwd, *args):
        return subprocess.check_output(args, cwd=cwd, timeout=self.remaining(),
                                       stderr=subprocess.DEVNULL)


def identity(package):
    return package['name'], package['version'], package.get('source') or ''


def closure(seed, edges, budget):
    seen, todo = set(), [seed]
    while todo:
        budget.remaining()
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo.extend(edges[node])
    return sorted(seen)


def lock_graph(lock):
    require(lock['version'] in (3, 4) and set(lock) == {'version', 'package'},
            'unsupported-lockfile')
    rows, by_name, edges = {}, {}, {}
    for row in lock['package']:
        key = identity(row)
        require(key not in rows, 'ambiguous-lock-package')
        source = key[2]
        if source.startswith(('registry+', 'sparse+')):
            require(HEX.fullmatch(row.get('checksum', '')), 'missing-registry-checksum')
        elif source:
            require(source.startswith('git+') and
                    re.fullmatch(r'[0-9a-f]{40}', source.rpartition('#')[2]), 'unpinned-source')
        rows[key] = row
        by_name.setdefault(key[0], []).append(key)
    for key, row in rows.items():
        deps = []
        for dep in row.get('dependencies', []):
            match = LOCK_DEP.fullmatch(dep)
            require(match is not None, 'invalid-lock-dependency')
            name, version, source = match.groups()
            candidates = [i for i in by_name.get(name, [])
                          if (version is None or version == i[1]) and
                          (source is None or source == i[2])]
            require(len(candidates) == 1, 'ambiguous-lock-dependency')
            deps.append(candidates[0])
        edges[key] = deps
    return rows, edges


def tracked_inputs(root, owners, budget):
    files = budget.run(root, 'git', 'ls-files', '--stage', '-z')
    ambient, trees, manifests = [], {owner: [] for owner in owners}, set()
    for record in files.split(b'\0')[:-1]:
        budget.remaining()
        header, rel = record.split(b'\t', 1)
        mode, _, stage = header.split()
        require(stage == b'0' and mode in (b'100644', b'100755'), 'unsupported-git-entry')
        rel = rel.decode('utf-8')
        if rel == 'Cargo.lock':
            manifests.add(rel)
            continue
        path = root / rel
        st = path.lstat()
        require(stat.S_ISREG(st.st_mode), 'non-regular-checkout-file')
        h = hashlib.sha256()
        with path.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                budget.remaining()
                h.update(block)
        record = [rel, '100755' if st.st_mode & stat.S_IXUSR else '100644', h.hexdigest()]
        manifests.add(rel)
        # Root member files are ambient. Cargo config and workflows are always
        # ambient, including nested .cargo directories.
        parents = [] if '.cargo' in Path(rel).parts or rel.startswith('.github/') else [
            p.as_posix() for p in Path(rel).parents if p.as_posix() in owners]
        if not parents:
            ambient.append(record)
        for owner in parents:
            trees[owner].append(record)
    return digest(sorted(ambient)), {p: digest(sorted(t)) for p, t in trees.items()}, manifests


def compute(root, context, budget):
    root = root.resolve()
    require(bool(context.strip()), 'missing-context')
    require(Path(budget.run(root, 'git', 'rev-parse', '--show-toplevel').decode().rstrip('\n'))
            == root, 'not-repository-root')
    require(not budget.run(root, 'git', 'status', '--porcelain=v1', '-z',
                           '--untracked-files=normal', '--ignore-submodules=none'), 'dirty-checkout')
    # --frozen forbids network and lockfile updates. An uncached graph is not proof.
    raw = budget.run(root, 'cargo', 'metadata', '--format-version', '1', '--frozen', '--all-features')
    metadata = json.loads(raw)
    require(Path(metadata['workspace_root']) == root, 'not-root-workspace')
    rustc = budget.run(root, 'rustc', '-vV').decode().splitlines()
    cargo = budget.run(root, 'cargo', '-Vv').decode().splitlines()
    require(any(line.startswith('host: ') for line in rustc), 'missing-rustc-host')
    lock_path = root / 'Cargo.lock'
    require(stat.S_ISREG(lock_path.lstat().st_mode), 'non-regular-lockfile')
    lock = tomllib.loads(lock_path.read_text(encoding='utf-8'))
    rows, lock_edges = lock_graph(lock)
    ids, manifests, map_by_key = {}, {}, {}
    for p in metadata['packages']:
        key = identity(p)
        require(key in rows and key not in map_by_key and p['id'] not in ids,
                'metadata-lock-mismatch')
        ids[p['id']], map_by_key[key] = key, p
        if not key[2]:
            path = Path(p['manifest_path']).resolve(strict=True)
            require(path.name == 'Cargo.toml' and path.is_relative_to(root), 'out-of-tree-path-dep')
            manifests[key] = path.relative_to(root).as_posix()
    dirs = {key: Path(path).parent.as_posix() for key, path in manifests.items()}
    ambient, trees, tracked = tracked_inputs(root, set(dirs.values()) - {'.'}, budget)
    require({'Cargo.toml', 'Cargo.lock', *manifests.values()} <= tracked, 'untracked-manifest')
    global_digest = digest([SCHEMA, context, rustc, cargo, ambient, lock['version']])
    nodes, edges = {}, {}
    for node in metadata['resolve']['nodes']:
        key = ids[node['id']]
        deps = [
            [d['name'], ids[d['pkg']], sorted(d['dep_kinds'], key=canonical)] for d in node['deps']
        ]
        require(key not in nodes, 'duplicate-resolve-node')
        resolved = {d[1] for d in deps}
        require(resolved == {ids[i] for i in node['dependencies']}, 'incomplete-metadata-edges')
        nodes[key] = [sorted(node['features']), sorted(deps, key=canonical)]
        edges[key] = sorted(resolved | set(lock_edges[key]))
    for key in rows.keys() - nodes.keys():
        edges[key] = lock_edges[key]

    hashes = {}
    for i in metadata['workspace_members']:
        key = ids[i]
        name = key[0]
        require(key in nodes and key in manifests and PACKAGE.fullmatch(name) and name not in hashes,
                'invalid-workspace-member')
        inputs = []
        for dep in closure(key, edges, budget):
            require(dep[2] or dep in manifests, 'unresolved-local-lock-dep')
            path = manifests.get(dep)
            row = dict(rows[dep])
            if 'dependencies' in row:
                row['dependencies'] = sorted(row['dependencies'])
            inputs.append([dep, row, nodes.get(dep), path, trees.get(dirs.get(dep))])
        hashes[name] = digest([SCHEMA, global_digest, key, inputs])
    require(hashes, 'empty-workspace')
    budget.remaining()
    return global_digest, hashes


def plan(root, context, index_path, enabled=True):
    result = {'run-all': 'true', 'reason': 'disabled', 'test-crates': [], 'skip-crates': [],
              'candidate-index': {}}
    if not enabled:
        return result
    budget = Budget()
    try:
        domain, hashes = compute(root, context, budget)
        candidate = {'schema': SCHEMA, 'context-digest': domain, 'crates': hashes}
        require(len(canonical(candidate)) <= 150_000, 'index-too-large')
        result.update({'candidate-index': candidate, 'test-crates': sorted(hashes),
                       'reason': 'no-verified-index'})
        if not index_path:
            return result
        with os.fdopen(os.open(index_path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as f:
            require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), 'non-regular-index')
            payload = f.read(150_001)
        budget.remaining()
        require(len(payload) <= 150_000, 'index-too-large')
        old = json.loads(payload)
        require(old['schema'] == SCHEMA and old['context-digest'] == domain, 'index-context-miss')
        green = old['crates']
        require(isinstance(green, dict) and all(PACKAGE.fullmatch(n) and
                isinstance(h, str) and HEX.fullmatch(h) for n, h in green.items()), 'invalid-index')
        hits = sorted(n for n, h in hashes.items() if green.get(n) == h)
        if hits:
            result.update({'run-all': 'false', 'test-crates': sorted(hashes.keys() - set(hits)),
                           'skip-crates': hits, 'reason': 'verified-hits'})
        else:
            result['reason'] = 'all-cache-miss'
    except (OSError, ValueError, UnicodeError, KeyError, TypeError, AttributeError,
            subprocess.SubprocessError) as error:
        result['reason'] = str(error) if isinstance(error, Unsafe) else 'input-unavailable'
    return result


def main():
    outputs = plan(Path.cwd(), os.environ.get('CI_HASH_CONTEXT', ''),
                   os.environ.get('CI_HASH_INDEX', ''), os.environ.get('CI_HASH_ENABLED') == 'true')
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as out:
        for name, value in outputs.items():
            print(f'{name}={value if isinstance(value, str) else canonical(value)}', file=out)
    print(f"crate-input-hash-cache: {outputs['reason']} ({len(outputs['skip-crates'])} verified hits)")


if __name__ == '__main__':
    main()
