import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import yaml

ACTION = Path(__file__).resolve().parents[1] / '.github/actions/extension-store-gate'
MIB = 1024 * 1024
HOST = 'https://api.example.test/*'
MATCH = 'https://app.example.test/*'


class ExtensionStoreGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='extension store gate ')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {
            'PATH': os.defpath,
            'ZIP_PATHS': 'dist/*.zip',
            'ALLOWED_PERMISSIONS': '["storage", "activeTab"]',
            'ALLOWED_HOST_PERMISSIONS': json.dumps([HOST]),
            'ALLOWED_CONTENT_SCRIPT_MATCHES': json.dumps([MATCH]),
        }
        self.manifest = {
            'manifest_version': 3,
            'name': 'Gate fixture',
            'version': '1.0',
            'permissions': ['storage'],
            'optional_permissions': ['activeTab'],
            'host_permissions': [HOST],
            'content_scripts': [{'matches': [MATCH], 'js': ['bundle.js']}],
        }

    def pack(self, name='chrome.zip', manifest=None, extras=None):
        path = self.root / 'dist' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if manifest is None:
            manifest = self.manifest
        with ZipFile(path, 'w', compression=ZIP_DEFLATED) as archive:
            if manifest is not False:
                data = manifest if isinstance(manifest, bytes) else json.dumps(manifest)
                archive.writestr('manifest.json', data)
            archive.writestr('bundle.js', 'console.log("fixture");')
            for filename, body in (extras or {}).items():
                archive.writestr(filename, body)
        return path

    def run_gate(self, **env):
        return subprocess.run(
            [sys.executable, str(ACTION / 'extension_store_gate.py')],
            cwd=self.root, env={**self.env, **env}, capture_output=True, text=True,
        )

    def assert_rejected(self, result, *details):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        for detail in details:
            self.assertIn(detail, result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_composite_step_checks_two_mv3_packages_with_a_committed_allowlist(self):
        self.pack('chrome.zip')
        self.pack('firefox extra.zip', {**self.manifest, 'browser_specific_settings': {
            'gecko': {'id': 'gate@example.test'},
        }})
        (self.root / 'policy.json').write_text(json.dumps({
            'permissions': ['storage', 'activeTab'],
            'host_permissions': [HOST],
            'content_script_matches': [MATCH],
        }), encoding='utf-8')
        with (ACTION / 'action.yml').open() as stream:
            metadata = yaml.safe_load(stream)
        self.assertEqual(metadata['runs']['using'], 'composite')
        self.assertTrue(metadata['inputs']['zip-paths']['required'])
        self.assertEqual(metadata['inputs']['max-zip-mib']['default'], '45')
        inputs = {key: value.get('default', '') for key, value in metadata['inputs'].items()}
        inputs.update({'zip-paths': 'dist/chrome.zip\n dist/firefox*.zip\n dist/*.zip',
                       'allowed-permissions-file': 'policy.json'})
        step, = metadata['runs']['steps']
        expr = {'${{ inputs.' + key + ' }}': value for key, value in inputs.items()}
        self.assertEqual(set(step['env'].values()), set(expr))
        result = subprocess.run(
            [step['shell'], '-e', '-o', 'pipefail', '-c', step['run']], cwd=self.root,
            env={**{name: expr[value] for name, value in step['env'].items()},
                 'PATH': str(Path(sys.executable).absolute().parent) + os.pathsep + os.defpath,
                 'GITHUB_ACTION_PATH': str(ACTION)}, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Checked 2 extension ZIP(s)', result.stdout)

    def test_exact_packed_size_ceiling(self):
        path = self.pack()
        size = path.stat().st_size
        exact = Decimal(size) / MIB
        result = self.run_gate(MAX_ZIP_MIB=str(exact))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_rejected(self.run_gate(MAX_ZIP_MIB=str(Decimal(size - 1) / MIB)),
                             f'{exact:f} MiB ({size} bytes)', 'chrome.zip', 'over the')
        self.assert_rejected(self.run_gate(MAX_ZIP_MIB='NaN'), 'max-zip-mib')

    def test_unmatched_and_corrupt_archives(self):
        (self.root / 'dist').mkdir()
        (self.root / 'dist' / 'not-a-zip.txt').touch()
        self.assert_rejected(self.run_gate(ZIP_PATHS='dist/*'), 'zip-paths matched no ZIP files')
        (self.root / 'dist' / 'chrome.zip').write_bytes(b'not a ZIP')
        self.assert_rejected(self.run_gate(), 'could not read ZIP')

    def test_permission_fields_are_exact_and_separate(self):
        for field, value in (
            ('permissions', 'tabs'),
            ('optional_permissions', 'bookmarks'),
            ('host_permissions', 'https://*.example.test/*'),
            ('optional_host_permissions', 'https://extra.example.test/*'),
        ):
            with self.subTest(field=field):
                self.pack(manifest={**self.manifest, field: [value]})
                self.assert_rejected(self.run_gate(), field, value)
        self.pack(manifest={**self.manifest, 'content_scripts': [{'matches': [HOST]}]})
        self.assert_rejected(self.run_gate(), 'content_scripts[0].matches', HOST)

    def test_broad_patterns_need_explicit_approval_in_each_scope(self):
        for value in ('<all_urls>', '*://*/*'):
            with self.subTest(value=value):
                self.pack(manifest={**self.manifest, 'host_permissions': [value],
                                    'content_scripts': [{'matches': [value]}]})
                self.assert_rejected(self.run_gate(), 'host_permissions', 'content_scripts[0].matches', value)
                self.assert_rejected(self.run_gate(ALLOWED_HOST_PERMISSIONS=json.dumps([value])),
                                     'content_scripts[0].matches', value)
                result = self.run_gate(ALLOWED_HOST_PERMISSIONS=json.dumps([value]),
                                       ALLOWED_CONTENT_SCRIPT_MATCHES=json.dumps([value]))
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_mv2_hosts_in_permission_arrays_use_the_host_allowlist(self):
        self.pack(manifest={**self.manifest, 'manifest_version': 2,
                            'permissions': ['storage', HOST], 'optional_permissions': ['<all_urls>']})
        self.assert_rejected(self.run_gate(ALLOWED_PERMISSIONS='["storage", "<all_urls>"]'),
                             'optional_permissions', '<all_urls>')
        result = self.run_gate(ALLOWED_HOST_PERMISSIONS=json.dumps([HOST, '<all_urls>']))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_manifest_validation(self):
        for manifest, detail in (
            (False, 'missing root manifest.json'),
            (b'{"manifest_version":', 'invalid JSON'),
            (b'{"manifest_version": 3, "permissions": ["tabs"], "permissions": []}', 'duplicate JSON key'),
            (b'[]', 'manifest must be a JSON object'),
            ({}, 'manifest_version'),
            ({'manifest_version': '3'}, 'manifest_version'),
            ({'manifest_version': 4}, 'manifest_version'),
            ({'manifest_version': 3, 'permissions': 'storage'}, 'JSON array'),
        ):
            with self.subTest(manifest=manifest):
                self.pack(manifest=manifest)
                self.assert_rejected(self.run_gate(), 'manifest.json', detail)

    def test_explicit_manifest_does_not_hide_packed_permissions(self):
        explicit = self.root / 'built manifest.json'
        self.pack()
        explicit.write_text(json.dumps({**self.manifest, 'permissions': ['tabs']}), encoding='utf-8')
        self.assert_rejected(self.run_gate(MANIFEST_PATH=explicit.name), explicit.name, 'tabs')
        explicit.write_text(json.dumps(self.manifest), encoding='utf-8')
        result = self.run_gate(MANIFEST_PATH=explicit.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.pack(manifest={**self.manifest, 'permissions': ['tabs']})
        self.assert_rejected(self.run_gate(MANIFEST_PATH=explicit.name), 'chrome.zip', 'tabs')

    def test_allowlist_rejects_bad_schema_and_conflicting_sources(self):
        self.pack()
        self.assert_rejected(self.run_gate(ALLOWED_PERMISSIONS='"storage"'), 'JSON array')
        self.assert_rejected(self.run_gate(ALLOWED_PERMISSIONS='["storage",]'), 'allowed-permissions', 'invalid JSON')
        self.assert_rejected(self.run_gate(ALLOWED_PERMISSIONS_FILE='policy.json'), 'not both')
        (self.root / 'policy.json').write_text('{"hostPermission": []}', encoding='utf-8')
        self.assert_rejected(self.run_gate(ALLOWED_PERMISSIONS_FILE='policy.json', ALLOWED_PERMISSIONS='',
                                           ALLOWED_HOST_PERMISSIONS='', ALLOWED_CONTENT_SCRIPT_MATCHES=''),
                             'only these keys')

    def test_archive_hygiene_at_every_depth(self):
        members = ('js/bundle.JS.MAP', '.env', 'nested/.env.production', 'images/.DS_Store',
                   'nested/.git/config', '__MACOSX/icon', 'node_modules/', 'nested/node_modules/dependency.js')
        self.pack(extras=dict.fromkeys(members, b''))
        result = self.run_gate()
        self.assert_rejected(result, *members)
        self.assertEqual(result.stderr.count('forbidden ZIP member'), len(members))

    def test_larger_weights_use_uncompressed_size_and_require_opt_in(self):
        members = {f'model/weights.{suffix}': b'\x00' * (10 * MIB + 1)
                   for suffix in ('onnx', 'GGUF', 'safetensors', 'pt', 'bin')}
        self.pack(extras={**members, 'model/at-limit.onnx': b'\x00' * (10 * MIB)})
        result = self.run_gate()
        self.assert_rejected(result, *members)
        self.assertNotIn('at-limit', result.stderr)
        self.assertEqual(result.stderr.count('over the 10 MiB limit'), len(members))
        result = self.run_gate(ALLOW_LARGE_WEIGHTS='true')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_forbidden_text_is_case_insensitive_across_chunks_without_logging_it(self):
        term = 'Private Brand'
        self.pack(manifest={**self.manifest, 'description': term}, extras={
            'data.json': '{"label":"PRIVATE BRAND"}',
            'intro.html': '<title>Private Brand</title>'.encode('utf-16'),
            'docs/README': 'x' * 65532 + 'pRiVaTe BrAnD',
            'icon.png': term,
        })
        result = self.run_gate(FORBIDDEN_STRINGS=' Another term\n private brand \n')
        self.assert_rejected(result, 'manifest.json', 'data.json', 'intro.html', 'docs/README')
        self.assertNotIn(term.casefold(), result.stderr.casefold())
        self.assertNotIn('icon.png', result.stderr)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def fake_linter(self, stdout, exit_code=0):
        path = self.root / 'web-ext'
        path.write_text(f'#!/bin/sh\n'
                        'test "$*" = "lint --source-dir $PWD/dist/firefox extra.zip --output json '
                        '--no-config-discovery --no-input" || exit 99\n'
                        f'printf "%s\\n" {shlex.quote(stdout)}\nexit {exit_code}\n', encoding='utf-8')
        path.chmod(0o755)

    def test_firefox_lint_only_checks_selected_zips_and_allows_warnings(self):
        self.pack()
        self.pack('firefox extra.zip')
        self.fake_linter('{"summary":{"errors":0,"warnings":2}}')
        result = self.run_gate(ZIP_PATHS='dist/chrome.zip', RUN_WEB_EXT_LINT='true',
                               FIREFOX_ZIP_PATHS='dist/firefox *.zip', PATH=str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Checked 2 extension ZIP(s); web-ext lint checked 1', result.stdout)
        self.pack('firefox extra.zip', extras={'.env': ''})
        self.assert_rejected(self.run_gate(ZIP_PATHS='dist/chrome.zip', RUN_WEB_EXT_LINT='true',
                                           FIREFOX_ZIP_PATHS='dist/firefox *.zip', PATH=str(self.root)),
                             'forbidden ZIP member')

    def test_firefox_lint_fails_on_errors_even_with_zero_exit_and_on_bad_reports(self):
        self.pack('firefox extra.zip')
        env = dict(RUN_WEB_EXT_LINT='true', FIREFOX_ZIP_PATHS='dist/firefox*.zip', PATH=str(self.root))
        self.assert_rejected(self.run_gate(**env), 'requires an installed web-ext')
        for report, code, detail in (
            ('{"summary":{"errors":1},"errors":[{"code":"BAD_MANIFEST","file":"manifest.json"}]}', 0,
             'BAD_MANIFEST'),
            ('{"summary":{"errors":0}}', 2, '0 errors (exit 2)'),
            ('not JSON', 1, 'did not return a valid JSON report'),
        ):
            with self.subTest(report=report, code=code):
                self.fake_linter(report, code)
                self.assert_rejected(self.run_gate(**env), detail)
        self.assert_rejected(self.run_gate(RUN_WEB_EXT_LINT='true'), 'firefox-zip-paths matched no ZIP files')


if __name__ == '__main__':
    unittest.main()
