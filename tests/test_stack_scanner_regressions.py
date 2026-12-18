"""Real sparse Git input, large negative inputs, and polling syntax witnesses."""
import base64
import datetime
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTION = ROOT / '.github/actions/stack-conformance'
SPEC = importlib.util.spec_from_file_location('scanner_regressions', ACTION / 'stack_conformance.py')
sc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sc)


class PollingSyntaxTests(unittest.TestCase):
    def polling(self, suffix, source):
        return [row for row in sc.architecture.scan_file('src/input' + suffix, source, 'example/app', set(), [])
                if row['rule'] in {'polling-loop', 'polling-timer'}]

    def test_unbounded_reads_fail_in_each_supported_language(self):
        cases = {
            '.rs': 'fn run() { loop { query(); sleep(1); } }',
            '.go': 'func run() { for { query(); sleep(1); } }',
            '.ts': 'async function run() { while (true) { await fetchStatus(); } }',
            '.js': 'function run() { for (;;) { query(); } }',
            '.py': 'while True:\n query()\n',
            '.sh': 'while true; do query; sleep 1; done\n',
        }
        for suffix, source in cases.items():
            with self.subTest(suffix=suffix):
                self.assertTrue(self.polling(suffix, source))

    def test_collection_and_finite_iteration_pass_in_each_language(self):
        cases = {
            '.rs': 'fn run(items: Items) { for item in items { query(item); } }',
            '.go': 'func run() { for _, item := range items { query(item) } }',
            '.ts': 'async function run() { for (const item of items) { await query(item); } }',
            '.js': 'function run() { for (let i = 0; i < 12; i++) { query(i); } }',
            '.py': 'for item in items:\n query(item)\n',
            '.sh': 'for item in a b c; do query; sleep 1; done\n',
        }
        for suffix, source in cases.items():
            with self.subTest(suffix=suffix):
                self.assertEqual(self.polling(suffix, source), [])

    def test_trait_poll_methods_and_unbraced_fixture_inserts_are_not_loops(self):
        for implementation in ('BoxedIap', 'CatalogIap'):
            with self.subTest(implementation=implementation):
                self.assertEqual(self.polling('.rs', 'impl IapPort for ' + implementation +
                    ' { fn poll(&mut self) -> Poll { self.inner.poll() } }'), [])
        source = '''async function run() {
  for (let uid = 1; uid <= 12; uid++)
    await db.query(`INSERT INTO users VALUES($1)`, [uid]);
  for (const [uid, time, device] of rows)
    await db.query(`INSERT INTO registrations VALUES($1,$2,$3)`, [uid, time, device]);
  const query = "SELECT * FROM report()";
  const result = (await db.query(query)).rows;
}'''
        self.assertEqual(self.polling('.mjs', source), [])

    def test_finite_cleanup_collections_do_not_poll(self):
        source = '''const clients = [admin, application, ddl];
const databases = [emptyName, partialName, occupiedName];
try {
  await verifyRelease();
} finally {
  for (const client of clients.filter((client) => client !== admin)) await client.end();
  if (admin) {
    for (const name of databases) await admin.query(`DROP DATABASE ${name}`);
    await admin.end();
  }
}'''
        self.assertEqual(self.polling('.mjs', source), [])

    def test_literal_sql_negative_controls_do_not_poll(self):
        source = '''for (const query of [
  "SELECT id FROM example.mail",
  "INSERT INTO example.mail (id, uid, payload) VALUES (4,48,'blocked')",
  "UPDATE example.mail SET payload = 'blocked' WHERE id = 2",
]) {
  await assert.rejects(application.query(query), (error) => error.code === "57014");
}'''
        self.assertEqual(self.polling('.mjs', source), [])

    def test_const_finite_array_iteration_does_not_poll(self):
        source = '''const queries = ["SELECT 1", "SELECT 2", "SELECT 3"];
for (const query of queries) { await application.query(query); }'''
        for suffix in ('.js', '.mjs', '.ts'):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.polling(suffix, source), [])

    def test_finite_outer_loop_does_not_hide_unbounded_transport_poll(self):
        source = '''const clients = [application, ddl];
for (const client of clients) {
  while (true) { await client.query("SELECT 1"); }
}'''
        for suffix in ('.js', '.mjs', '.ts'):
            with self.subTest(suffix=suffix):
                findings = self.polling(suffix, source)
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0]['rule'], 'polling-loop')
                self.assertEqual(findings[0]['line'], 3)

    def test_exit_and_event_conditions_are_not_proven_unbounded(self):
        for suffix, source in (
                ('.rs', 'fn run() { loop { query(); if done { break; } } }'),
                ('.go', 'func run() { for { query(); if done { return } } }'),
                ('.ts', 'while (active) { query(); }'),
                ('.py', 'while True:\n query()\n if done:\n  break\n'),
                ('.sh', 'while true; do query; break; done')):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.polling(suffix, source), [])

    def test_timer_rearm_without_exit_fails_but_guarded_rearm_passes(self):
        source = 'async function refresh() { await fetchStatus(); setTimeout(refresh, 1000); }'
        self.assertTrue(self.polling('.ts', source))
        self.assertEqual(self.polling('.ts', source.replace('await fetchStatus();',
            'if (stopped) return; await fetchStatus();')), [])
        self.assertEqual(self.polling('.ts', 'function tick() { animate(); setTimeout(tick, 16); }'), [])


class CompilerSourceScopeTests(unittest.TestCase):
    COMPILER_HEADERS = ('// @generated by buffa-codegen. DO NOT EDIT.\n',
                        '// @generated by connectrpc-build. DO NOT EDIT.\n',
                        '// @generated by connectrpc-codegen. DO NOT EDIT.\n')
    BODY = 'fn poll() { loop { query(); sleep(1); } }\nconst MODEL: &str = "gpt-9";\n'

    def reports(self, files):
        tree = sc.DictTree(files)
        return (sc.architecture.evaluate(tree, 'example/app', None, datetime.date(2026, 11, 3)),
                sc.model_pins.scan(tree, 'example/app', None, sc.architecture.source_views))

    def test_protocol_headers_exclude_compiler_output_from_both_scanners(self):
        for header in self.COMPILER_HEADERS:
            for prefix in ('', '// @generated by sylphx-gen. Do not edit.\n\n'):
                with self.subTest(header=header, prefix=prefix):
                    source = prefix + header + '// source: example.proto\n\n' + self.BODY
                    self.assertTrue(sc.architecture.source_scope.compiler_generated(source))
                    self.assertTrue(sc.model_pins.source_scope.compiler_generated(source))
                    architecture, models = self.reports({'src/example.rs': source})
                    self.assertEqual(architecture['findings'], [])
                    self.assertEqual(models['findings'], [])
                    self.assertEqual(architecture['reviewed_paths'], [])
                    for exclusions in (architecture['excluded_paths'], models['exemptions']):
                        self.assertEqual(exclusions, [{'path': 'src/example.rs',
                            'reason': 'protocol compiler output; scan its authored schema instead'}])

    def test_existing_protocol_compiler_headers_remain_excluded(self):
        for header in ('// Generated by the protocol buffer compiler. DO NOT EDIT!\n',
                       '// automatically generated by the FlatBuffers compiler, do not modify\n'):
            with self.subTest(header=header):
                architecture, models = self.reports({'src/example.rs': header + self.BODY})
                self.assertEqual(architecture['findings'], [])
                self.assertEqual(models['findings'], [])
                self.assertEqual(len(architecture['excluded_paths']), 1)
                self.assertEqual(len(models['exemptions']), 1)

    def test_lookalikes_and_non_header_markers_keep_authored_source_checked(self):
        for header in self.COMPILER_HEADERS:
            cases = {
                'no header': '',
                'generic marker': '// @generated\n',
                'other generator': '// @generated by sylphx-gen. DO NOT EDIT.\n',
                'no warning': header.replace(' DO NOT EDIT.', ''),
                'split warning': header.replace(' DO NOT EDIT.', '\n// DO NOT EDIT.'),
                'quoted': 'const NOTE: &str = "' + header.strip() + '";\n',
                'raw string': 'const NOTE: &str = r#"\n' + header + '"#;\n',
                'after code': 'fn authored() {}\n' + header,
                'body comment': 'fn authored() {\n' + header + '}\n',
                'comment example': '// Example: ' + header,
                'doc comment': '/' + header,
                'block comment': '/*\n' + header + '*/\n',
                'trailing prose': header.rstrip() + ' example\n',
                'late marker': ('// padding\n' * 52) + header,
            }
            for name, prefix in cases.items():
                with self.subTest(header=header, name=name):
                    source = prefix + self.BODY
                    self.assertFalse(sc.architecture.source_scope.compiler_generated(source))
                    self.assertFalse(sc.model_pins.source_scope.compiler_generated(source))
                    architecture, models = self.reports({'src/policy.generated.rs': source})
                    self.assertEqual([row['rule'] for row in architecture['findings']], ['polling-loop'])
                    self.assertEqual([row['model'] for row in models['findings']], ['gpt-9'])
                    self.assertEqual(architecture['reviewed_paths'], ['src/policy.generated.rs'])
                    self.assertEqual(architecture['excluded_paths'], [])
                    self.assertEqual(models['exemptions'], [])

    def test_compiler_output_does_not_exempt_adjacent_authored_schema_or_source(self):
        architecture, models = self.reports({
            'src/example.rs': self.COMPILER_HEADERS[0] + self.BODY,
            'src/_connectrpc.rs': self.COMPILER_HEADERS[1] + self.BODY,
            'src/example.__connect.rs': self.COMPILER_HEADERS[2] + self.BODY,
            'schema/example.proto': 'option model = "gpt-9";\n',
            'src/policy.generated.rs': self.BODY,
        })
        self.assertEqual([row['path'] for row in architecture['findings']], ['src/policy.generated.rs'])
        self.assertEqual({row['path'] for row in models['findings']},
                         {'schema/example.proto', 'src/policy.generated.rs'})


    def test_protoc_gen_es_and_connect_es_headers_exclude_compiler_output(self):
        headers = (
            '// @generated by protoc-gen-es v2.2.3 with parameter "target=ts"\n'
            '// @generated from file epiow/v1/webhooks.proto (package epiow.v1, syntax proto3)\n',
            '// @generated by protoc-gen-connect-es v1.6.1 with parameter "target=ts"\n'
            '// @generated from file epiow/v1/webhooks.proto (package epiow.v1, syntax proto3)\n',
            '// @generated by protoc-gen-es v2.2.3\n'
            '// @generated from file example.proto (syntax proto2)\n',
        )
        body = 'while (true) { await fetch("https://example.invalid"); }\nconst MODEL = "gpt-9";\n'
        for header in headers:
            with self.subTest(header=header):
                source = header + body
                self.assertTrue(sc.architecture.source_scope.compiler_generated(source))
                self.assertTrue(sc.model_pins.source_scope.compiler_generated(source))
                architecture, models = self.reports({'src/example_pb.ts': source})
                self.assertEqual(architecture['findings'], [])
                self.assertEqual(models['findings'], [])

    def test_protoc_gen_es_lookalikes_remain_checked(self):
        body = 'while (true) { await fetch("https://example.invalid"); }\nconst MODEL = "gpt-9";\n'
        cases = (
            '// @generated by protoc-gen-es v2.2.3\n',
            '// @generated from file epiow/v1/webhooks.proto (package epiow.v1, syntax proto3)\n',
            '// @generated by protoc-gen-es v2.2.3\n// middle\n// @generated from file a.proto (syntax proto3)\n',
            '// @generated by protoc-gen-es v2.2.3 example\n// @generated from file a.proto (syntax proto3)\n',
            '// @generated by protoc-gen-es v2.2.3\n// @generated from file a.txt (syntax proto3)\n',
        )
        for prefix in cases:
            with self.subTest(prefix=prefix):
                source = prefix + body
                self.assertFalse(sc.architecture.source_scope.compiler_generated(source))
                self.assertFalse(sc.model_pins.source_scope.compiler_generated(source))
                architecture, models = self.reports({'src/policy_pb.ts': source})
                self.assertEqual([row['rule'] for row in architecture['findings']], ['polling-loop'])
                self.assertEqual([row['model'] for row in models['findings']], ['gpt-9'])


class GitFetchAuthTests(unittest.TestCase):
    token = 'fixture-only'
    header = 'AUTHORIZATION: basic ' + base64.b64encode(('x-access-token:' + token).encode()).decode()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = pathlib.Path(temp.name)
        env = mock.patch.dict(os.environ, {
            'GH_TOKEN': self.token, 'GITHUB_SERVER_URL': 'https://github.com',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_COUNT': '1',
            'GIT_CONFIG_KEY_0': 'core.abbrev', 'GIT_CONFIG_VALUE_0': '12',
        })
        env.start()
        self.addCleanup(env.stop)
        self.git('init', '-q')
        self.git('remote', 'add', 'origin', 'https://github.com/example/private.git')
        self.git('config', 'remote.origin.promisor', 'true')
        self.config = self.repo / '.git/config'

    def git(self, *args):
        subprocess.run(['git', '-C', self.repo, *args], check=True, capture_output=True)

    def transport(self, *, authenticated, status=0, existing=False):
        real_run = subprocess.run

        def run(args, **kwargs):
            if 'fetch' not in args:
                return real_run(args, **kwargs)
            env = kwargs['env']
            settings = {env[f'GIT_CONFIG_KEY_{i}']: env[f'GIT_CONFIG_VALUE_{i}']
                        for i in range(int(env['GIT_CONFIG_COUNT']))}
            self.assertEqual(settings['core.abbrev'], '12')
            self.assertNotIn('GH_TOKEN', env)
            server = os.environ['GITHUB_SERVER_URL']
            if authenticated and not existing:
                self.assertEqual(settings[f'http.{server}/.extraHeader'], self.header)
                self.assertEqual(settings[f'http.{server}/.followRedirects'], 'false')
            else:
                self.assertEqual(settings, {'core.abbrev': '12'})
            self.assertNotIn(self.token, args)
            self.assertNotIn(self.header, args)
            self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
            self.assertEqual(kwargs['stdout'], subprocess.DEVNULL)
            return subprocess.CompletedProcess(args, status, stderr=self.header + ' ' + self.token)

        return mock.patch.object(sc.subprocess, 'run', side_effect=run)

    def test_github_fetch_uses_only_child_environment(self):
        # Cover the public GitHub default and an Actions enterprise server.
        for server in ('https://github.com', 'https://git.example.invalid:8443'):
            with self.subTest(server=server), mock.patch.dict(os.environ, GITHUB_SERVER_URL=server):
                self.git('remote', 'set-url', 'origin', server + '/example/private.git')
                before = self.config.read_bytes()
                with self.transport(authenticated=True):
                    sc.fetch_objects(self.repo, 'origin', '--depth=1', '--filter=blob:none',
                                     refs=('a' * 40,), failure='base fetch failed')
                    sc.fetch_missing_blobs(self.repo, 'a' * 40, {'b' * 40})
                self.assertEqual(self.config.read_bytes(), before)
                self.assertEqual(os.environ['GIT_CONFIG_COUNT'], '1')

    def test_off_host_and_rewritten_remotes_get_no_token(self):
        for url in ('https://github.com.example.invalid/example/private.git',
                    'http://github.com/example/private.git', 'git@github.com:example/private.git'):
            with self.subTest(url=url):
                self.git('remote', 'set-url', 'origin', url)
                with self.transport(authenticated=False):
                    sc.fetch_missing_blobs(self.repo, 'a' * 40, {'b' * 40})
        self.git('remote', 'set-url', 'origin', 'https://github.com/example/private.git')
        self.git('config', 'url.https://mirror.example.invalid/.insteadOf', 'https://github.com/')
        with self.transport(authenticated=False):
            sc.fetch_missing_blobs(self.repo, 'a' * 40, {'b' * 40})

    def test_existing_auth_is_not_replaced(self):
        self.git('config', 'http.https://github.com/.extraHeader', 'Authorization: Basic existing-fixture')
        before = self.config.read_bytes()
        with self.transport(authenticated=True, existing=True):
            sc.fetch_missing_blobs(self.repo, 'a' * 40, {'b' * 40})
        self.assertEqual(self.config.read_bytes(), before)

    def test_fetch_failure_withholds_transport_diagnostics(self):
        with self.transport(authenticated=True, status=128):
            with self.assertRaisesRegex(sc.GitObjectFetchError, r'\(exit 128\); source was not reviewed') as error:
                sc.fetch_missing_blobs(self.repo, 'a' * 40, {'b' * 40})
        self.assertNotIn(self.token, str(error.exception))
        self.assertNotIn(self.header, str(error.exception))


class ScannerWalkTests(unittest.TestCase):
    def test_large_candidate_free_data_does_not_enter_model_regex(self):
        tree = sc.DictTree({'assets/animation.json': '{"frames":[' + '123456789,' * 100000 + '0]}'})
        with mock.patch.object(sc.model_pins, 'TOKEN') as token:
            token.search.side_effect = AssertionError('full model regex should not scan candidate-free data')
            token.finditer.side_effect = AssertionError('full model regex should not scan candidate-free data')
            report = sc.model_pins.scan(tree, 'example/app', None, sc.architecture.source_views)
        self.assertEqual(report['findings'], [])

    def test_model_prefilter_preserves_every_family_and_reasoning_id(self):
        models = [name + '-9' for name in sc.model_pins.FAMILIES] + ['o1', 'o3', 'o4']
        source = '\n'.join('const model = "' + model + '";' for model in models)
        report = sc.model_pins.scan(sc.DictTree({'src/models.ts': source}), 'example/app', None,
                                    sc.architecture.source_views)
        self.assertEqual({row['model'] for row in report['findings']}, set(models))

    def test_late_model_in_large_authored_data_is_still_checked(self):
        source = '{"frames":[' + '123456789,' * 100000 + '0],"model":"gpt-9"}'
        report = sc.model_pins.scan(sc.DictTree({'assets/config.json': source}), 'example/app', None,
                                    sc.architecture.source_views)
        self.assertEqual([row['model'] for row in report['findings']], ['gpt-9'])

    def test_compiler_output_is_exposed_but_authored_schema_and_generated_filename_are_checked(self):
        header = '// Generated by the protocol buffer compiler. DO NOT EDIT!\n'
        tree = sc.DictTree({'src/Messages.java': header + 'class Messages {}\n',
                           'schema/messages.proto': 'option model = "gpt-9";\n',
                           'src/policy.generated.ts': 'const model = "gpt-9";\n'})
        report = sc.model_pins.scan(tree, 'example/app', None, sc.architecture.source_views)
        self.assertEqual({row['path'] for row in report['findings']},
                         {'schema/messages.proto', 'src/policy.generated.ts'})
        self.assertEqual([row['path'] for row in report['exemptions']], ['src/Messages.java'])
        self.assertFalse(sc.model_pins.source_scope.compiler_generated(
            'const note = "Generated by the protocol buffer compiler. DO NOT EDIT!";\n'))

    def test_vendor_case_variants_do_not_exempt_adjacent_authored_source(self):
        for directory in ('ThirdParty', 'THIRD_PARTY', 'Vendor', 'EXTERNAL'):
            with self.subTest(directory=directory):
                path = 'src/' + directory + '/dependency.ts'
                self.assertTrue(sc.architecture.excluded(path))
                self.assertTrue(sc.model_pins.excluded(path))
        self.assertFalse(sc.architecture.excluded('src/authored.ts'))
        self.assertFalse(sc.model_pins.excluded('src/authored.ts'))

    def test_cache_parser_skips_unrelated_function_bodies_without_changing_reads(self):
        source = 'class Example {\n public int ordinary() { return 1; }\n public int purchase() { return cache.get(); }\n}'
        clean, code, _ = sc.architecture.source_views(source, '.java')
        self.assertEqual(len(list(sc.architecture.economy_cache_reads(clean, code, '.java'))), 1)
        with mock.patch.object(sc.architecture, 'matching_end', side_effect=AssertionError('unrelated body walked')):
            self.assertEqual(list(sc.architecture.named_bodies(clean, code, '.java', lambda name: False)), [])

    def test_branch_command_inputs_are_bulk_candidates_before_content_filtering(self):
        paths = ['tests/publish' + suffix for suffix in sc.no_force_push.SHELL | sc.no_force_push.SOURCE]
        paths += ['docs/example.py', 'tests/fixtures/action.yml', 'tests/fixtures/package.json',
                  'tools/Makefile', 'tools/justfile', 'tools/Dockerfile']
        for path in paths:
            with self.subTest(path=path):
                self.assertTrue(sc.blob_candidate(path))
        self.assertFalse(sc.blob_candidate('assets/image.png'))

    def test_sparse_blobless_clone_bulk_fetches_candidates_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            origin = self.blobless_origin(root)
            for layout in ('ordinary', 'renamed', 'linked'):
                with self.subTest(layout=layout):
                    clone = root / layout
                    self.clone_blobless(origin, clone, sparse=True)
                    if layout != 'ordinary':
                        self.git(clone, 'remote', 'rename', 'origin', 'upstream')
                    repository = clone
                    if layout == 'linked':
                        repository = root / 'worktree'
                        self.git(clone, 'worktree', 'add', '--no-checkout', '-b', 'linked', str(repository))
                    result, fetches = self.run_blobless_check(root, repository)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(len(fetches), 1)
                    self.assertIn('--stdin', fetches[0]['argv'])
                    self.assertIn('bulk-fetching', result.stderr)
                    with sc.Tree(str(repository), 'HEAD') as tree:
                        self.assertEqual(tree.read('src/input-0.ts'), 'export const value = 2; // input 0\n')
                        self.assertIsNone(tree.read('absent.ts'))
                    missing = self.git(repository, 'rev-list', '--objects', '--missing=print', '--no-walk', 'HEAD')
                    self.assertIn('?', missing)  # Unscanned binary assets stay absent.

    def test_checkout_blob_none_depth_one_compares_unmaterialized_base(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            origin = self.blobless_origin(root)
            base = self.git(origin, 'rev-parse', 'HEAD~1').strip()
            clone = root / 'clone'
            self.clone_blobless(origin, clone, sparse=False)
            # The shared workflow materializes HEAD, then acquires the base
            # using blob:none. Its historical source/baseline are still absent.
            self.git(clone, 'fetch', '--depth=1', '--filter=blob:none', 'origin', base)
            head_missing = self.git(clone, 'rev-list', '--objects', '--missing=print', '--no-walk', 'HEAD')
            base_missing = self.git(clone, 'rev-list', '--objects', '--missing=print', '--no-walk', base)
            self.assertNotIn('?', head_missing)
            self.assertGreaterEqual(base_missing.count('?'), 33)
            result, fetches = self.run_blobless_check(root, clone, base)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(fetches), 1)
            self.assertIn('--stdin', fetches[0]['argv'])
            self.assertIn('reading the base Git tree', result.stderr)
            with sc.Tree(str(clone), base) as tree:
                self.assertEqual(tree.read('.github/stack-departures.txt'), '# base baseline\n')
                for index in range(32):
                    self.assertEqual(tree.read(f'src/input-{index}.ts'), f'export const value = 1; // input {index}\n')

    def test_checkout_blob_none_diffs_changed_markdown_without_lazy_fetch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            origin = self.blobless_origin(root)
            base = self.git(origin, 'rev-parse', 'HEAD~1').strip()
            clone = root / 'clone'
            self.clone_blobless(origin, clone, sparse=False)
            self.git(clone, 'fetch', '--depth=1', '--filter=blob:none', 'origin', base)
            result, fetches = self.run_blobless_check(root, clone, base, repository='Cubeage/hk-mahjong-tycoon')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(fetches), 1)
            self.assertIn('--stdin', fetches[0]['argv'])
            missing = self.git(clone, 'rev-list', '--objects', '--missing=print', '--no-walk', base)
            base_doc_oid = self.git(clone, 'rev-parse', f'{base}:docs/api/v2-protocol.md').strip()
            base_readme_oid = self.git(clone, 'rev-parse', f'{base}:README.md').strip()
            self.assertNotIn('?' + base_doc_oid, missing)
            self.assertNotIn('?' + base_readme_oid, missing)

    def test_unavailable_promisor_fails_after_one_explicit_fetch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            origin = self.blobless_origin(root)
            clone = root / 'clone'
            self.clone_blobless(origin, clone, sparse=True)
            self.git(clone, 'remote', 'set-url', 'origin', str(root / 'unavailable'))
            result, fetches = self.run_blobless_check(root, clone)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('bulk-fetch of required Git blobs failed', result.stderr)
            self.assertIn('source was not reviewed', result.stderr)
            self.assertEqual(len(fetches), 1)
            self.assertIn('--stdin', fetches[0]['argv'])

    @staticmethod
    def git(path, *args):
        return subprocess.check_output(['git', '-C', str(path), *args], text=True, stderr=subprocess.PIPE)

    def blobless_origin(self, root):
        origin = root / 'origin'
        origin.mkdir()
        self.git(origin, 'init', '-q', '-b', 'main')
        self.git(origin, 'config', 'user.name', 'Test')
        self.git(origin, 'config', 'user.email', 'test@example.invalid')
        self.git(origin, 'config', 'uploadpack.allowFilter', 'true')
        for revision, value in (('base', 1), ('head', 2)):
            files = {'.github/workflows/check.yml': 'name: Check\n',
                     '.github/stack-departures.txt': f'# {revision} baseline\n',
                     'assets/image.png': f'binary asset {revision}'}
            files.update({f'src/input-{i}.ts': f'export const value = {value}; // input {i}\n' for i in range(32)})
            # The branch-command scanner reads these before content filtering,
            # even when architecture/model rules exclude fixtures or docs.
            files.update({f'tests/publish{suffix}': f'# harmless {revision} {suffix}\n'
                          for suffix in sc.no_force_push.SHELL | sc.no_force_push.SOURCE})
            files.update({'docs/example.py': f'print("{revision}")\n',
                          'docs/api/v2-protocol.md': f'# V2 Protocol ({revision})\n',
                          'README.md': f'# Sample Repo ({revision})\n',
                          'tests/fixtures/action.yml': f'name: {revision}\n',
                          'tests/fixtures/package.json': json.dumps({'name': revision})})
            for name, content in files.items():
                target = origin / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            self.git(origin, 'add', '.')
            self.git(origin, 'commit', '-qm', revision)
        return origin

    def clone_blobless(self, origin, clone, *, sparse):
        self.git(origin, 'clone', '--filter=blob:none', '--depth=1', '--no-checkout',
                 origin.as_uri(), str(clone))
        if sparse:
            self.git(clone, 'sparse-checkout', 'set', '--cone', '.github')
        else:
            self.git(clone, 'sparse-checkout', 'disable')
        self.git(clone, 'checkout', '--force', 'main')

    def run_blobless_check(self, root, clone, base='', *, repository='example/app'):
        trace = root / (clone.name + '-trace.jsonl')
        started = time.monotonic()
        result = subprocess.run(['python3', str(ACTION / 'stack_conformance.py'), 'check', '--repo', str(clone),
            '--base', base, '--head', 'HEAD', '--repository', repository, '--shared-source', str(ROOT),
            '--report', str(root / 'report.json')], capture_output=True, text=True, timeout=5,
            env={**os.environ, 'GIT_TRACE2_EVENT': str(trace)})
        self.assertLess(time.monotonic() - started, 5)
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        self.assertFalse([event for event in events if event.get('event') == 'child_start'
                          and 'fetch' in event.get('argv', [])], 'unexpected per-blob lazy fetch')
        fetches = [event for event in events if event.get('event') == 'start'
                   and 'fetch' in event.get('argv', [])]
        return result, fetches


if __name__ == '__main__':
    unittest.main()
