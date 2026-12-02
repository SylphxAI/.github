#!/usr/bin/env python3
"""Check packed browser extensions without extracting them."""

import glob
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import zlib
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import BadZipFile, ZipFile

MIB = 1024 * 1024
WEIGHT_SUFFIXES = ('.onnx', '.gguf', '.safetensors', '.pt', '.bin')
BLOCKED_COMPONENTS = {'.env', '.ds_store', '.git', '__macosx', 'node_modules'}
TEXT_SUFFIXES = {
    '', '.txt', '.text', '.json', '.manifest', '.webmanifest', '.html', '.htm', '.xhtml',
    '.js', '.mjs', '.cjs', '.css', '.svg', '.xml', '.md', '.csv', '.yaml', '.yml',
}
ALLOWLIST_INPUTS = {
    'permissions': 'ALLOWED_PERMISSIONS',
    'host_permissions': 'ALLOWED_HOST_PERMISSIONS',
    'content_script_matches': 'ALLOWED_CONTENT_SCRIPT_MATCHES',
}
ZIP_ERRORS = (OSError, EOFError, BadZipFile, NotImplementedError, RuntimeError, zlib.error)


def lines(value):
    return [line.strip() for line in value.splitlines() if line.strip()]


def zip_paths(value, label):
    paths = {
        Path(name).resolve()
        for pattern in lines(value)
        for name in glob.iglob(pattern, recursive=True)
        if Path(name).suffix.lower() == '.zip' and Path(name).is_file()
    }
    if not paths:
        raise ValueError(f'{label} matched no ZIP files')
    return paths


def boolean(env, name):
    value = env.get(name, 'false')
    if value not in ('true', 'false'):
        raise ValueError(f"{name.lower().replace('_', '-')} must be 'true' or 'false'")
    return value == 'true'


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key {key!r}')
        result[key] = value
    return result


def invalid_constant(value):
    raise ValueError(f'{value} is not valid JSON')


def read_json(data):
    try:
        return json.loads(data, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as error:
        raise ValueError(f'invalid JSON ({error})') from error


def string_set(value, label):
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ValueError(f'{label} must be a JSON array of non-empty strings')
    return set(value)


def allowlist(env):
    path = env.get('ALLOWED_PERMISSIONS_FILE', '')
    if path:
        if any(env.get(name) for name in ALLOWLIST_INPUTS.values()):
            raise ValueError('use allowed-permissions-file or inline allowlists, not both')
        try:
            data = read_json(Path(path).read_bytes())
        except ValueError as error:
            raise ValueError(f'{path!r}: {error}') from error
        if not isinstance(data, dict) or data.keys() - ALLOWLIST_INPUTS.keys():
            raise ValueError('allowed-permissions-file must be an object with only these keys: '
                             + ', '.join(ALLOWLIST_INPUTS))
    else:
        data = {}
        for key, name in ALLOWLIST_INPUTS.items():
            try:
                data[key] = read_json(env.get(name) or '[]')
            except ValueError as error:
                raise ValueError(f"{name.lower().replace('_', '-')}: {error}") from error
    return {key: string_set(data.get(key, []), key) for key in ALLOWLIST_INPUTS}


def manifest_findings(data, label, allowed):
    try:
        manifest = read_json(data)
        if not isinstance(manifest, dict):
            raise ValueError('manifest must be a JSON object')
        version = manifest.get('manifest_version')
        if type(version) is not int or version not in (2, 3):
            raise ValueError('manifest_version must be the integer 2 or 3')

        findings = []
        for field in ('permissions', 'optional_permissions', 'host_permissions', 'optional_host_permissions'):
            for value in sorted(string_set(manifest.get(field, []), field)):
                # MV2 lists host patterns in permissions. Classify them by scope
                # even if they are misplaced in an MV3 permission array.
                is_host = field.endswith('host_permissions') or value == '<all_urls>' or '://' in value
                key = 'host_permissions' if is_host else 'permissions'
                if value not in allowed[key]:
                    findings.append(f'{label}: {field}: {value!r} is not in the {key} allowlist')

        scripts = manifest.get('content_scripts', [])
        if not isinstance(scripts, list) or any(not isinstance(script, dict) for script in scripts):
            raise ValueError('content_scripts must be a JSON array of objects')
        for index, script in enumerate(scripts):
            field = f'content_scripts[{index}].matches'
            for value in sorted(string_set(script.get('matches'), field) - allowed['content_script_matches']):
                findings.append(f'{label}: {field}: {value!r} is not in the content_script_matches allowlist')
        return findings
    except ValueError as error:
        return [f'{label}: {error}']


def contains_forbidden_text(archive, member, terms):
    # Retain enough text to catch a match split across two reads.
    overlap = max(map(len, terms)) - 1
    tail = ''
    with archive.open(member) as stream:
        encoding = 'utf-16' if stream.peek(2).startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
        with io.TextIOWrapper(stream, encoding=encoding, errors='replace') as text:
            while chunk := text.read(65536):
                block = tail + chunk.casefold()
                if any(term in block for term in terms):
                    return True
                tail = block[-overlap:] if overlap else ''
    return False


def zip_findings(path, ceiling, allowed, large_weights, terms):
    label = repr(str(path))
    findings = []
    try:
        size = path.stat().st_size
        mib = Decimal(size) / MIB
        if mib > ceiling:
            return [f'{label}: ZIP is {mib:f} MiB ({size} bytes), over the {ceiling:f} MiB limit']

        with ZipFile(path) as archive:
            seen = set()
            for member in archive.infolist():
                name = member.orig_filename
                label_member = f'{label} / {name!r}'
                logical_path = name.removesuffix('/')
                parts = logical_path.lower().split('/')
                if ('\\' in name or '\0' in name or any(part in ('', '.', '..') for part in parts)
                        or logical_path in seen or stat.S_ISLNK(member.external_attr >> 16)):
                    findings.append(f'{label_member}: invalid, duplicate, or symlink ZIP member')
                    continue
                seen.add(logical_path)
                suffix = Path(parts[-1]).suffix
                if parts[-1].endswith('.map') or any(part in BLOCKED_COMPONENTS or part.startswith('.env.') for part in parts):
                    findings.append(f'{label_member}: forbidden ZIP member')
                elif member.is_dir():
                    continue
                elif not large_weights and parts[-1].endswith(WEIGHT_SUFFIXES) and member.file_size > 10 * MIB:
                    findings.append(f'{label_member}: model weights are {Decimal(member.file_size) / MIB:f} MiB, '
                                    'over the 10 MiB limit')
                elif terms and suffix in TEXT_SUFFIXES and contains_forbidden_text(archive, member, terms):
                    findings.append(f'{label_member}: contains a forbidden string')
            try:
                data = archive.read('manifest.json')
            except KeyError:
                findings.append(f'{label}: missing root manifest.json')
            else:
                findings.extend(manifest_findings(data, f'{label} / manifest.json', allowed))
    except ZIP_ERRORS as error:
        findings.append(f'{label}: could not read ZIP ({str(error)!r})')
    return findings


def lint_firefox(paths):
    executable = shutil.which('web-ext')
    if executable is None:
        raise ValueError('run-web-ext-lint requires an installed web-ext on PATH')
    findings = []
    for path in sorted(paths):
        result = subprocess.run(
            [executable, 'lint', '--source-dir', str(path), '--output', 'json',
             '--no-config-discovery', '--no-input'],
            capture_output=True, check=False,
        )
        try:
            report = json.loads(result.stdout)
            count = report['summary']['errors']
            if type(count) is not int or count < 0:
                raise ValueError('invalid error count')
        except (ValueError, TypeError, KeyError, RecursionError):
            findings.append(f'{str(path)!r}: web-ext lint did not return a valid JSON report (exit {result.returncode})')
            continue
        if count or result.returncode:
            findings.append(f'{str(path)!r}: web-ext lint reported {count} errors (exit {result.returncode})')
            issues = report.get('errors')
            if isinstance(issues, list):
                for issue in issues:
                    if isinstance(issue, dict):
                        findings.append(f'  {issue.get("code")!r} in {issue.get("file")!r}')
    return findings


def main(env):
    try:
        try:
            ceiling = Decimal(env.get('MAX_ZIP_MIB', '45'))
            if not ceiling.is_finite() or ceiling <= 0:
                raise InvalidOperation
        except InvalidOperation:
            raise ValueError('max-zip-mib must be a positive finite number') from None
        allowed = allowlist(env)
        large_weights = boolean(env, 'ALLOW_LARGE_WEIGHTS')
        paths = zip_paths(env.get('ZIP_PATHS', ''), 'zip-paths')
        firefox = set()
        if boolean(env, 'RUN_WEB_EXT_LINT'):
            firefox = zip_paths(env.get('FIREFOX_ZIP_PATHS', ''), 'firefox-zip-paths')
        terms = [term.casefold() for term in lines(env.get('FORBIDDEN_STRINGS', ''))]
        findings = []
        for path in sorted(paths | firefox):
            findings.extend(zip_findings(path, ceiling, allowed, large_weights, terms))
        if manifest := env.get('MANIFEST_PATH'):
            findings.extend(manifest_findings(Path(manifest).read_bytes(), repr(manifest), allowed))
        if firefox and not findings:
            findings.extend(lint_firefox(firefox))
        if not findings:
            print(f'Checked {len(paths | firefox)} extension ZIP(s); web-ext lint checked {len(firefox)}.')
            return 0
    except (ValueError, OSError, RuntimeError) as error:
        findings = [str(error)]
    for finding in findings:
        print(f'Extension store gate: {finding}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main(os.environ))
