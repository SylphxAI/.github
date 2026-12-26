"""Third-party manifest edges. Never run a resolver or code from a scanned tree."""

import json
import re
import tomllib
from collections import Counter
from pathlib import PurePosixPath

ORGS = ('SylphxAI', 'EpiowAI', 'Cubeage')
OWNERS = {org.lower() for org in ORGS}
ECOSYSTEMS = ('rust', 'npm', 'go', 'python')
TIER_A = {'rust:' + name for name in (
    'serde_json sha2 blake3 hmac hex subtle base64 uuid chrono jiff tracing wasm-bindgen'
).split()} | {'npm:pino', 'npm:zod'}


def manifest(path):
    name = path.rsplit('/', 1)[-1]
    return name in {'Cargo.toml', 'package.json', 'go.mod', 'pyproject.toml'} or (
        name.startswith('requirements') and name.endswith(('.txt', '.in')))


def owned(source):
    match = re.match(r'(?:(?:git\+)?(?:https?|ssh|git)://)?(?:git@)?github\.com[/:]([^/]+)/', source, re.I)
    return match and match[1].lower() in OWNERS


def rust(doc):
    # Count workspace declarations once, not again at each inheritance site.
    for scope in (doc, doc.get('workspace', {}), *doc.get('target', {}).values()):
        for table in ('dependencies', 'dev-dependencies', 'build-dependencies',
                      'dev_dependencies', 'build_dependencies'):
            for alias, spec in scope.get(table, {}).items():
                opts = {} if isinstance(spec, str) else spec
                if opts.get('workspace') or opts.get('path'):
                    continue
                if opts.get('registry') in {'sylphx-private', 'sylphx', 'cubeage'} or owned(opts.get('git', '')):
                    continue
                name = opts.get('package', alias)
                if 'git' in opts or 'registry' in opts or name not in {'sylphx', 'sylphx-mcp-kit'}:
                    yield 'rust:' + name


def npm(doc):
    for table in ('dependencies', 'devDependencies', 'peerDependencies', 'optionalDependencies'):
        for name, spec in doc.get(table, {}).items():
            if spec.startswith(('workspace:', 'file:', 'link:', './', '../')) or owned(spec):
                continue
            if spec.startswith('npm:'):
                alias = re.fullmatch(r'npm:((?:@[^/@]+/)?[^/@]+)(?:@.*)?', spec)
                if not alias:
                    raise ValueError('unsupported npm alias')
                name = alias[1]
            elif '/' in spec or ':' in spec:
                yield 'npm:' + name
                continue
            if not name.startswith(('@sylphx/', '@cubeage/', '@epiow/')):
                yield 'npm:' + name


def go(text):
    block = False
    for line in text.splitlines():
        words = line.partition('//')[0].split()
        if not words:
            continue
        if words == ['require', '(']:
            block = True
        elif words == [')']:
            block = False
        elif block or words[0] == 'require':
            name, _version = words if block else words[1:]
            name = name.strip('"`')
            if not owned(name):
                yield 'go:' + name
    if block:
        raise ValueError('unterminated require')


def requirements(doc):
    project = doc.get('project', {})
    yield from project.get('dependencies', [])
    yield from doc.get('build-system', {}).get('requires', [])
    for group in project.get('optional-dependencies', {}).values():
        yield from group
    for group in doc.get('dependency-groups', {}).values():
        yield from (item for item in group if isinstance(item, str))


def python(lines, local):
    for line in lines:
        line = line.strip()
        if not line or line.startswith(('#', '-r ', '--requirement ', '--hash=', '-c ', '--index-url ',
                                        '--extra-index-url ', '--require-hashes', './', '../')):
            continue
        match = re.match(r'[A-Za-z0-9._-]+', line)
        if not match or line.startswith('-') or '://' in line.split('@', 1)[0]:
            raise ValueError('unsupported requirement')
        name = re.sub('[-_.]+', '-', match[0]).lower()
        if name not in local:
            yield 'python:' + name


def count(files):
    result = Counter()
    projects = [tomllib.loads(data) for path, data in files.items() if PurePosixPath(path).name == 'pyproject.toml']
    local = {re.sub('[-_.]+', '-', doc.get('project', {}).get('name', '')).lower() for doc in projects}
    for doc in projects:
        result.update(python(requirements(doc), local))
    for path, data in files.items():
        name = PurePosixPath(path).name
        if name == 'Cargo.toml':
            result.update(rust(tomllib.loads(data)))
        elif name == 'package.json':
            result.update(npm(json.loads(data)))
        elif name == 'go.mod':
            result.update(go(data))
        elif manifest(path) and name.startswith('requirements'):
            result.update(python(data.replace('\\\n', ' ').splitlines(), local))
    return result


def totals(edges):
    return {eco: sum(key.startswith(eco + ':') for key in edges) for eco in ECOSYSTEMS}


def check(base, head, repository, paths, notice):
    if repository.partition('/')[0].lower() not in OWNERS or not any(map(manifest, paths)):
        return []
    try:
        before, after = (count({p: tree.read(p) for p in tree.entries() if manifest(p)}) for tree in (base, head))
    except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
        return ['third-party: cannot audit all dependency manifests; check syntax and supported formats']
    old, new = totals(before), totals(after)
    notice('third-party repo/package edges: ' + ', '.join(f'{k} {old[k]}->{new[k]}' for k in ECOSYSTEMS)
           + f'; declarations {before.total()}->{after.total()}')
    return [f'third-party {key!a} {before[key]}->{after[key]}: use a first-party implementation instead'
            for key in sorted(after - before)]
