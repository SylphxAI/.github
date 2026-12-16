"""Resolve one immutable train from a private sparse index. Never execute consumer code."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess as sp
import tomllib

INDEX = 'sparse+https://raw.githubusercontent.com/SylphxAI/cargo-index/main/'
SOURCES = {'craton': 'craton-', 'keel': 'sylphx-keel-'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def version(text):
    require(re.fullmatch(r'(?:0|[1-9][0-9]*)(?:[.](?:0|[1-9][0-9]*)){2}', text), 'not a stable version')
    return tuple(map(int, text.split('.')))


def train(index, project):
    source = 'SylphxAI/' + project
    prefix = SOURCES[project]
    proofs = {}
    for path in (index / 'provenance').glob('*.json'):
        proof = json.loads(path.read_bytes())
        if proof['source_repository'] == source:
            v = proof['version']
            require(v == path.stem and v not in proofs, 'ambiguous provenance')
            proofs[v] = proof
    v = max(proofs, key=version)
    proof = proofs[v]
    require(proof['schema'] == 1 and proof['tag'] == 'cargo-v' + v and
            proof['registry'] == 'https://github.com/SylphxAI/cargo-index.git' and
            re.fullmatch('[a-f0-9]{40}', proof['source_sha']), 'unexpected provenance')
    entries = proof['entries']
    required = {'craton-core'} if project == 'craton' else {'sylphx-keel-engine', 'sylphx-keel-cli'}
    require(required <= entries.keys(), 'incomplete train')
    for name, row in entries.items():
        require(name.startswith(prefix) and re.fullmatch('[a-z0-9_-]+', name), 'unexpected package')
        rows = (index / name[:2] / name[2:4] / name).read_bytes().splitlines()
        require([r for r in map(json.loads, rows) if r['vers'] == v] == [row]
                and row['name'] == name and row['yanked'] is False, 'invalid index row: ' + name)
        crate = index / 'artifacts' / name / v / f'{name}-{v}.crate'
        require(crate.resolve() == crate.absolute() and hashlib.sha256(crate.read_bytes()).hexdigest()
                == row['cksum'], 'archive mismatch: ' + name)
        for dep in row['deps']:
            package = dep.get('package', dep['name'])
            if package.startswith(prefix):
                require(package in entries and dep['req'] == '=' + v, 'mixed train: ' + package)
    return proof


def manifest(text, prefix, proof):
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if prefix not in line or '=' not in line or line.lstrip().startswith('#'):
            continue
        try:
            parsed = tomllib.loads(line)
        except tomllib.TOMLDecodeError:
            continue
        for key, spec in parsed.items():
            if not isinstance(spec, dict) or spec.get('workspace'):
                continue
            name = spec.get('package', key)
            if not name.startswith(prefix):
                continue
            require(spec.get('registry') == 'sylphx-private' and name in proof['entries']
                    and not {'git', 'path'} & spec.keys(), 'not a private pin: ' + name)
            old = spec['version']
            require(old.startswith('=') and version(old[1:]) <= version(proof['version']), 'unsafe bump')
            require(line.count(old) == 1, 'ambiguous version')
            lines[i] = line.replace(old, '=' + proof['version'])
    return ''.join(lines)


def tracked(root):
    files = sp.check_output(['git', 'ls-files', '-z'], cwd=root).decode().split(chr(0))
    return [root / name for name in files if name]


def update(root, project, proof):
    prefix, v = SOURCES[project], proof['version']
    files = tracked(root)
    changes = {}
    locks = []
    for file in files:
        if file.name not in ('Cargo.toml', 'Cargo.lock'):
            continue
        require(file.absolute() == file.resolve(), 'symlinked Cargo input')
        text = file.read_text()
        if prefix not in text:
            continue
        if file.name == 'Cargo.toml':
            updated = manifest(text, prefix, proof)
            if updated != text:
                changes[file] = updated
        else:
            # Bayside is an archived replay of an external package, not the
            # producer checkout. Its manifest deliberately requires a separately
            # unpacked physics 0.1.7701, so changing its lock falsifies the fixture.
            if (project == 'craton' and file.relative_to(root).as_posix() == 'benches/bayside/Cargo.lock'
                    and 'path="physics"' in file.with_name('Cargo.toml').read_text()):
                continue
            locks.append(file)
    if not changes:
        return []
    require(locks, 'no tracked lockfiles')
    if project == 'keel':
        for path, value in [('KEEL_PIN', v), ('deps/keel.version', v), ('deps/keel.rev', proof['source_sha'])]:
            file = root / path
            if file in files:
                require(file.absolute() == file.resolve(), 'symlinked pin')
                if path.endswith('.rev'):
                    require(re.fullmatch('[0-9a-f]{40}', file.read_text().strip()), 'bad revision pin')
                else:
                    require(version(file.read_text().strip()) <= version(v), 'pin downgrade')
                changes[file] = value + chr(10)
    for file, text in changes.items():
        file.write_text(text)
    for lock in locks:
        args = ['cargo', 'update', '--workspace', '--manifest-path', str(lock.with_name('Cargo.toml'))]
        sp.run(args, cwd=root, check=True)
        sp.run([*args, '--locked'], cwd=root, check=True)
        check_lock(lock, prefix, proof)
    return list(changes) + locks


def check_lock(lock, prefix, proof):
    packages = [p for p in tomllib.loads(lock.read_text())['package'] if p['name'].startswith(prefix)]
    require(packages and len(packages) == len({p['name'] for p in packages}), 'empty or duplicate train')
    for p in packages:
        require(p['version'] == proof['version'] and p.get('source') == INDEX and
                p['checksum'] == proof['entries'][p['name']]['cksum'], 'wrong locked train: ' + p['name'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('index', type=Path)
    parser.add_argument('project', choices=SOURCES)
    args = parser.parse_args()
    proof = train(args.index.resolve(), args.project)
    files = update(Path.cwd(), args.project, proof)
    print(f"{args.project} {proof['version']} from {proof['source_sha']}: {len(files)} pin/lock inputs")
