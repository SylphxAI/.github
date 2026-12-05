"""Paired and adversarial cases through the public stack-conformance CLI."""
import datetime
import hashlib
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTION = ROOT / '.github/actions/stack-conformance'
SPEC = importlib.util.spec_from_file_location('sc_arch_tests', ACTION / 'stack_conformance.py')
sc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sc)
a = sc.architecture
TODAY = datetime.date(2026, 10, 29)

VIOLATIONS = {
    'C1': ('src/auth.rs', 'fn auth() { if is_internal { return Ok(()); } }\n'),
    'C2': ('src/pay.ts', 'const payment = new Stripe(key);\n'),
    'C3': ('src/config.rs', 'const TENANT: &str = "cubeage";\n'),
    'C4': ('src/settings.py', 'import os\nvalue = os.getenv("UNDECLARED_SETTING")\n'),
    'C5': ('src/tasks.rs', 'async fn tasks() {\n loop {\n query();\n sleep(1);\n }\n}\n'),
    'C6': ('src/module.rs', '#[allow(dead_code)]\nfn old() {}\n'),
    'C7': ('.github/workflows/ci.yml', 'jobs:\n  verdict:\n    if: needs.test.result != \'failure\'\n'),
}
CLEAN = {
    'C1': ('src/auth.rs', 'fn auth() { if is_internal { authorize(grant)?; return Ok(()); } }\n'),
    'C2': ('src/pay.ts', 'const payment = platform.money.checkout(grant);\n'),
    'C3': ('src/config.rs', 'fn run(config: TenantConfig) { engine.run(config); }\n'),
    'C4': ('src/settings.py', 'import os\nvalue = os.getenv("DECLARED_SETTING")\n'),
    'C5': ('src/tasks.rs', 'async fn tasks() {\n for attempt in 0..3 {\n fetch();\n sleep(1);\n }\n}\n'),
    'C6': ('src/module.rs', '#[allow(dead_code)] // reason: called by external ABI\nfn callback() {}\n'),
    'C7': ('.github/workflows/ci.yml', 'jobs:\n  verdict:\n    if: needs.test.result != \'failure\' && needs.test.result != \'cancelled\'\n'),
}


class GitFixture:
    def __init__(self, directory):
        self.root = pathlib.Path(directory)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.write({'README.md': 'test\n', '.env.example': 'DECLARED_SETTING=\n'})
        self.commit()
        self.base = self.git('rev-parse', 'HEAD').strip()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], text=True, stderr=subprocess.PIPE)

    def write(self, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'fixture', '--allow-empty')

    def check(self, base=None, repository='SylphxAI/anyagents', today=TODAY):
        report = self.root.parent / (self.root.name + '-report.json')
        result = subprocess.run(['python3', str(ACTION / 'stack_conformance.py'), 'check',
            '--repo', str(self.root), '--base', base or self.base, '--head', 'HEAD',
            '--repository', repository, '--today', today.isoformat(), '--report', str(report),
            '--shared-source', str(ROOT)],
            text=True, capture_output=True)
        return result, json.loads(report.read_text()) if report.exists() else None


class PublicEntryPointTests(unittest.TestCase):
    def test_seven_seeds_fail_and_seven_controls_pass(self):
        for cls in VIOLATIONS:
            for bad, examples in [(True, VIOLATIONS), (False, CLEAN)]:
                with self.subTest(cls=cls, violation=bad), tempfile.TemporaryDirectory() as d:
                    f = GitFixture(d)
                    name, body = examples[cls]
                    f.write({name: body})
                    f.commit()
                    result, report = f.check()
                    self.assertEqual(result.returncode, int(bad), result.stdout + result.stderr)
                    self.assertEqual(bool([r for r in report['findings'] if r['class'] == cls]), bad)
                    self.assertEqual(report['commit'], f.git('rev-parse', 'HEAD').strip())
                    for row in report['findings']:
                        self.assertEqual(row['repository'], 'SylphxAI/anyagents')
                        self.assertEqual(row['commit'], report['commit'])
                        self.assertTrue(row['contract'].startswith('org:standards/'))
                        self.assertIsInstance(row['line'], int)

    def test_platform_rename_reads_legacy_decisions_from_base_and_canonical_from_head(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            repository = 'SylphxAI/sylphx'
            decision_file = '.github/architecture-decisions.json'
            name, body = VIOLATIONS['C5']
            f.write({name: body})
            f.commit()
            result, report = f.check(repository=repository)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            decision = {key: report['findings'][0][key]
                        for key in ('path', 'line', 'class', 'rule', 'source_sha256')}
            decision.update(owner='platform', authority='https://example.test/decision',
                            evidence='https://example.test/proof', contract=a.CONTRACT,
                            reason='The bounded supervisor owns process shutdown',
                            reconsideration='When the supervisor contract changes', expires='2026-11-29')

            def set_scope(scope):
                f.write({decision_file: json.dumps({'version': 1, 'decisions': [decision | {'repository': scope}]})})
                f.commit()

            set_scope('SylphxAI/cloud')
            before = f.git('rev-parse', 'HEAD').strip()
            set_scope(repository)
            result, report = f.check(base=before, repository=repository)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(report['findings'][0]['decision']['repository'], repository)

            set_scope('SylphxAI/cloud-*')
            result, _ = f.check(base=before, repository=repository)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('decision scope does not match this repository or contains a wildcard',
                          result.stdout + result.stderr)

    def test_context_header_edit_cannot_hide_unchanged_poll_body(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            f.write({'src/jobs.py': 'for attempt in range(3):\n    fetch()\n    sleep(1)\n'})
            f.commit()
            before = f.git('rev-parse', 'HEAD').strip()
            f.write({'src/jobs.py': 'while True:\n    fetch()\n    sleep(1)\n'})
            f.commit()
            result, report = f.check(base=before)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertTrue(any(r['class'] == 'C5' and r['changed'] for r in report['findings']))

    def test_inherited_finding_visible_without_blocking_document_edit(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            f.write(dict([VIOLATIONS['C5']]))
            f.commit()
            before = f.git('rev-parse', 'HEAD').strip()
            f.write({'README.md': 'new documentation\n'})
            f.commit()
            result, report = f.check(base=before)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(report['findings'][0]['disposition'], 'inherited')
            self.assertFalse(report['semantic_census_complete'])

    def test_removing_declaration_rescans_unchanged_consumers(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            f.write(dict([CLEAN['C4']]))
            f.commit()
            before = f.git('rev-parse', 'HEAD').strip()
            f.write({'.env.example': '# setting was removed\n'})
            f.commit()
            result, report = f.check(base=before)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertEqual(report['findings'][0]['class'], 'C4')

    def test_missing_base_fails_without_claiming_a_clean_report(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            result, report = f.check(base='bad-base-does-not-exist')
            self.assertNotEqual(result.returncode, 0)
            self.assertIsNone(report)
            self.assertIn('base commit is unavailable', result.stderr)

    def test_non_utf8_supported_source_fails_explicitly(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            (f.root / 'binary.py').write_bytes(b'\xff\xfe')
            f.commit()
            result, report = f.check()
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertEqual(report['unreadable'][0]['path'], 'binary.py')


class StructuralBoundaryTests(unittest.TestCase):
    def evaluate(self, files, repository='SylphxAI/anyagents', changed=None):
        return a.evaluate(sc.DictTree(files), repository, changed, TODAY)

    def test_docs_comments_strings_and_test_paths_are_negatives(self):
        bodies = '\n'.join(x[1] for x in VIOLATIONS.values())
        report = self.evaluate({'docs/seeds.rs': bodies, 'tests/seeds.rs': bodies,
            'src/a_test.rs': bodies, 'src/lib.rs': '// if is_internal { return Ok(()); }\n'
            'const EXAMPLE: &str = r#"loop { query(); sleep(1); }"#;\n'
            'const LINT: &str = "#[allow(dead_code)]";\n'})
        self.assertEqual(report['findings'], [])
        self.assertEqual(len(report['excluded_paths']), 3)

    def test_inline_rust_test_module_does_not_hide_production(self):
        source = '#[cfg(test)]\nmod tests {\n' + VIOLATIONS['C5'][1] + '\n}\n'
        self.assertEqual(self.evaluate({'src/lib.rs': source})['findings'], [])
        self.assertTrue(self.evaluate({'src/lib.rs': source + VIOLATIONS['C5'][1]})['findings'])

    def test_generated_bundled_skill_seed_is_not_excluded(self):
        report = self.evaluate({'crates/spiron-tools/src/bundled_skills_generated.rs':
            'pub const SKILL: &str = "company method";\n'})
        self.assertEqual(report['findings'][0]['rule'], 'bundled-method')

    def test_platform_provider_adapter_allowed_but_product_adapter_is_not(self):
        files = {'providers/stripe.ts': 'const client = new Stripe(key);\n'}
        self.assertEqual(self.evaluate(files, 'SylphxAI/sylphx')['findings'], [])
        self.assertEqual(self.evaluate(files, 'Cubeage/game')['findings'][0]['class'], 'C2')
        files = {'src/pay.ts': files['providers/stripe.ts']}
        self.assertTrue(self.evaluate(files, 'SylphxAI/sylphx')['findings'])

    def test_ui_animation_debounce_frame_and_event_loops_pass(self):
        files = {'web/ui.ts': 'setTimeout(() => animate(), 16);\n'
            'setTimeout(() => search(term), 200);\n'
            'function tick() { update(dt); requestAnimationFrame(tick); }\n'
            'while (playing) { render(); }\n',
            'src/events.rs': 'while let Some(event) = stream.next().await { handle(event); }\n'}
        self.assertEqual(self.evaluate(files)['findings'], [])

    def test_interval_state_poll_fails_but_animation_interval_passes(self):
        for expression, fail in [('setInterval(() => fetchStatus(), 1000);', True),
                                 ('setInterval(() => fetch(), 1000);', True),
                                 ('setInterval(() => animate(), 16);', False)]:
            with self.subTest(expression=expression):
                self.assertEqual(bool(self.evaluate({'web/a.ts': expression})['findings']), fail)

    def test_cron_calendar_and_safety_resync_need_named_contract(self):
        cron = 'kind: CronJob\nmetadata:\n  annotations:\n{annotation}spec:\n  schedule: "0 9 * * *"\n'
        for annotation, fail in [('', True),
                ('    conformance.calendar-obligation: "https://company.test/contracts#daily-report"\n', False),
                ('    conformance.calendar-obligation: "https://company.test/contracts#expiry"\n', False),
                ('    conformance.calendar-obligation: "https://company.test/contracts#safety-resync"\n', False)]:
            with self.subTest(annotation=annotation):
                self.assertEqual(bool(self.evaluate({'infra/report.yml': cron.format(annotation=annotation)})['findings']), fail)

    def test_warm_floors_with_exact_yaml_lines(self):
        text = '# manifest\n---   \nkind: Service\nmetadata:\n  annotations:\n    autoscaling.knative.dev/min-scale: "1"\n---\nkind: ScaledObject\nmetadata:\n  annotations:\n    conformance.request-driven: "true"\nspec:\n  minReplicaCount: 2\n'
        rows = self.evaluate({'infra/service.yaml': text})['findings']
        self.assertEqual([r['line'] for r in rows], [6, 13])
        self.assertFalse(self.evaluate({'infra/service.yaml': text.replace('"1"', '"0"').replace('Count: 2', 'Count: 0')})['findings'])

    def test_hpa_not_assumed_request_driven(self):
        text = 'kind: HorizontalPodAutoscaler\nspec:\n  minReplicas: 2\n'
        self.assertEqual(self.evaluate({'infra/a.yaml': text})['findings'], [])
        text = 'metadata:\n  annotations:\n    conformance.request-driven: "true"\n' + text
        self.assertEqual(self.evaluate({'infra/a.yaml': text})['findings'][0]['class'], 'C5')

    def test_python_syntax_failure_is_explicit(self):
        report = self.evaluate({'src/a.py': 'if x:\n  "unterminated\n'})
        self.assertEqual(len(report['unreadable']), 1)
        self.assertEqual(report['findings'], [])

    def test_conflicting_defaults_fail_but_declared_precedence_passes(self):
        self.assertEqual(self.evaluate({'src/a.py': 'DEFAULT_PORT = 80\nDEFAULT_PORT = 81\n'})['findings'][0]['rule'], 'competing-default')
        self.assertEqual(self.evaluate({'src/a.py': 'DEFAULT_PORT = 80\nport = config.get("port", DEFAULT_PORT)\n'})['findings'], [])

    def test_retired_route_only_fails_with_completed_migration_contract(self):
        files = {'src/a.rs': 'router.route("/old", handler);\n',
            '.github/architecture-migrations.json': json.dumps({'completed': False, 'retired_routes': ['/old']})}
        self.assertEqual(self.evaluate(files)['findings'], [])
        files['.github/architecture-migrations.json'] = json.dumps({'completed': True, 'retired_routes': ['/old']})
        self.assertEqual(self.evaluate(files)['findings'][0]['rule'], 'retired-route')

    def test_merge_only_completion_fails_receipted_completion_passes(self):
        for code, fail in [('if merged { settle_completed(); }', True),
            ('if merged && receipt.verified { settle_completed(receipt); }', False)]:
            self.assertEqual(bool(self.evaluate({'src/goal.rs': code})['findings']), fail)

    def decision(self, row):
        return {k: row[k] for k in ('path', 'line', 'class', 'rule', 'source_sha256')} | {
            'repository': 'SylphxAI/anyagents', 'owner': 'owner-infrastructure',
            'reason': 'Required minimum for database quorum', 'contract': a.CONTRACT + '#scale',
            'authority': 'https://company.test/decision/1', 'evidence': 'https://company.test/proof/1',
            'reconsideration': 'When consensus storage supports scale to zero', 'expires': '2026-11-29'}

    def test_exact_decision_visible_not_claimed_fixed(self):
        files = {'infra/service.yml': 'autoscaling.knative.dev/minScale: "1"\n'}
        row = self.evaluate(files)['findings'][0]
        decision = self.decision(row)
        files['.github/architecture-decisions.json'] = json.dumps({'version': 1, 'decisions': [decision]})
        report = self.evaluate(files)
        self.assertEqual(report['findings'][0]['decision'], decision)
        self.assertFalse(report['semantic_census_complete'])

    def test_bare_wildcard_expired_duplicate_mismatched_decisions_fail(self):
        source = 'autoscaling.knative.dev/minScale: "1"\n'
        files = {'infra/service.yml': source}
        decision = self.decision(self.evaluate(files)['findings'][0])
        for mutation in [{'reason': 'allow'}, {'path': 'infra/*'}, {'expires': '2026-01-01'},
                         {'repository': 'other/repo'}, {'source_sha256': '0'*64}]:
            with self.subTest(mutation=mutation):
                files['.github/architecture-decisions.json'] = json.dumps({'version': 1, 'decisions': [decision | mutation]})
                try:
                    result = self.evaluate(files)
                    self.assertTrue(result['unreadable'] or result['decision_errors'])
                except ValueError:
                    pass
        files['.github/architecture-decisions.json'] = json.dumps({'version': 1, 'decisions': [decision, decision]})
        with self.assertRaises(ValueError):
            self.evaluate(files)

    def test_findings_do_not_expose_source_values(self):
        secret = 'fake-value-that-must-never-appear-in-report'
        report = self.evaluate({'src/a.ts': 'const value = new Stripe("' + secret + '");\n'})
        self.assertTrue(report['findings'])
        self.assertNotIn(secret, json.dumps(report))

class AdversarialContextTests(unittest.TestCase):
    evaluate = StructuralBoundaryTests.evaluate
    decision = StructuralBoundaryTests.decision
    def test_docstring_only_classes_and_unicode_docstrings_are_readable(self):
        report = self.evaluate({'src/a.py': 'class Result:\n    """Only a marker."""\n\ndef f():\n    """中文 # noqa"""\n    return 1\n'})
        self.assertEqual(report['unreadable'], [])
        self.assertEqual(report['findings'], [])

    def test_rust_lifetimes_do_not_mask_polling_source(self):
        source = "fn run<'a>(value: &'a str) { loop { query(); sleep(1); } }\n"
        self.assertEqual(self.evaluate({'src/a.rs': source})['findings'][0]['class'], 'C5')

    def test_neighboring_fetch_does_not_turn_ui_timer_into_polling(self):
        source = 'setInterval(() => animate(), 16);\nfetchOnceOnDemand();\n'
        self.assertEqual(self.evaluate({'src/ui.ts': source})['findings'], [])

    def test_attempt_condition_without_progress_is_not_a_bound(self):
        for path, source in [('src/a.py', 'while attempts < 3:\n    fetch()\n    sleep(1)\n'),
                             ('src/a.rs', 'while attempts < 3 { fetch(); sleep(1); }')]:
            self.assertEqual(self.evaluate({path: source})['findings'][0]['class'], 'C5')

    def test_attempt_condition_with_progress_is_bounded_retry(self):
        for path, source in [('src/a.py', 'while attempts < 3:\n    fetch()\n    attempts += 1\n    sleep(1)\n'),
                             ('src/a.rs', 'while attempts < 3 { fetch(); attempts += 1; sleep(1); }')]:
            self.assertEqual(self.evaluate({path: source})['findings'], [])

    def test_literal_env_read_variations_share_declaration(self):
        for path, source in [('src/a.py', 'import os\nv = os.environ.get("DECLARED_SETTING")\n'),
                             ('src/a.ts', 'const v = process.env["DECLARED_SETTING"];\n')]:
            self.assertEqual(self.evaluate({path: source})['findings'][0]['class'], 'C4')
            self.assertEqual(self.evaluate({path: source, '.env.example': 'DECLARED_SETTING=\n'})['findings'], [])

    def test_yaml_comments_and_descriptions_are_not_executable_verdicts(self):
        source = '# if: needs.x.result != "failure"\ndescription: jq all(.[]; .result != "failure")\n'
        self.assertEqual(self.evaluate({'ci.yml': source})['findings'], [])

    def test_decision_does_not_survive_changed_context(self):
        files = {'infra/service.yml': 'autoscaling.knative.dev/minScale: "1"\n'}
        row = self.evaluate(files)['findings'][0]
        files['.github/architecture-decisions.json'] = json.dumps({'version': 1, 'decisions': [self.decision(row)]})
        files['infra/service.yml'] += '# new context\n'
        report = self.evaluate(files)
        self.assertTrue(report['unreadable'])
        self.assertIsNone(report['findings'][0]['decision'])

    def test_real_required_chain_rejects_skipped_failed_and_cancelled_stack(self):
        import os
        import yaml
        for workflow in (ROOT / '.github/workflows/project-control.yml', ROOT / 'workflow-templates/optimistic-gate.yml'):
            jobs = yaml.safe_load(workflow.read_text())['jobs']
            self.assertIn('stack', jobs['ci-ok']['needs'])
            step = next(s for s in jobs['ci-ok']['steps']
                        if s.get('uses', '').split('@')[0].endswith(('/needs-pass', '/ci-ok')))
            action = step['uses'].split('@')[0].rsplit('/', 1)[1]
            script = ROOT / f'.github/actions/{action}/{action.replace("-", "_")}.py'
            required = step['with']['required']
            self.assertIn('stack', required.split(','))
            for event, producer_run in [('pull_request', ''), ('merge_group', ''), ('push', ''),
                                        ('workflow_dispatch', ''), ('workflow_dispatch', '123')]:
                # Resolve the event selections with no PR-tree proof; GitHub
                # evaluates these before setting the action's inputs.
                required_without_proof = required.replace(
                    "${{ !(github.event_name == 'merge_group' && needs.template-plan.result == 'success' && needs.template-plan.outputs.pr-reused == 'true') && 'rust-node-consumer' || '' }}",
                    'rust-node-consumer').replace(
                    "${{ needs.plan.outputs.pr-reused == 'true' && 'plan,stack' || 'plan,stack,suite' }}",
                    'plan,stack,suite')
                selected_required = required_without_proof.replace(
                    "${{ github.event_name != 'push' && 'template-plan,template-verdict' || '' }}",
                    'template-plan,template-verdict' if event != 'push' else '')
                selected_required = selected_required.replace(
                    "${{ (github.event_name != 'workflow_dispatch' || !inputs.junit-producer-run) && 'junit-producer' || 'junit-consumer' }}",
                    'junit-producer' if event != 'workflow_dispatch' or not producer_run else 'junit-consumer')
                self.assertNotIn('${{', selected_required)
                selected_junit = ({'junit-producer', 'junit-consumer'} & set(selected_required.split(',')))
                if 'junit-producer' in jobs['ci-ok']['needs']:
                    self.assertEqual(selected_junit, {'junit-consumer'} if producer_run else {'junit-producer'})
                for target in ['stack', *sorted(selected_junit)]:
                    for result in ('success', 'failure', 'cancelled', 'skipped'):
                        needs = {k: {'result': 'success'} for k in jobs['ci-ok']['needs']}
                        for optional in {'junit-producer', 'junit-consumer'} - selected_junit:
                            if optional in needs:
                                needs[optional]['result'] = 'skipped'
                        needs[target]['result'] = result
                        run = subprocess.run(['python3', str(script)],
                            env=os.environ | {'NEEDS': json.dumps(needs), 'REQUIRED': selected_required, 'ADVISORY': '', 'EVENT_NAME': event,
                                'REQUIRED_UNLESS_MERGE_GROUP': ''}, capture_output=True, text=True)
                        self.assertEqual(run.returncode, int(result != 'success'),
                                         (workflow, event, producer_run, target, result, run.stdout))

class BaselineEntryPointTests(unittest.TestCase):
    def test_baseline_adopts_only_existing_debt_and_never_mutes_changed_source(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            path, source = VIOLATIONS['C5']
            f.write({path: source, '.github/workflows/stack.yml':
                     'uses: SylphxAI/.github/.github/actions/stack-conformance@bc664ac7410c00d233fe4f729b6747969a4a9bed # main\n'})
            f.commit()
            existing = f.git('rev-parse', 'HEAD').strip()
            row = a.evaluate(sc.DictTree({path: source}), 'SylphxAI/anyagents', None, TODAY)['findings'][0]
            record = a.baseline_key(row)
            f.write({'.github/stack-departures.txt': a.BASELINE_MARKER + '\n' +
                     sc.adoption.RULE_MARKER + 'architecture/C5/polling-loop\n' + record + '\n'})
            f.commit()
            result, report = f.check(base=existing)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertTrue(report['findings'][0]['baseline_recorded'])
            adopted = f.git('rev-parse', 'HEAD').strip()
            f.write({path: source.replace('query();', 'query_again();')})
            f.commit()
            result, report = f.check(base=adopted)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn('stale architecture baseline record', result.stdout)
            self.assertTrue(report['findings'][0]['changed'])

    def test_empty_ratchet_cannot_be_reset_or_grown(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            path, source = VIOLATIONS['C5']
            f.write({path: source, '.github/stack-departures.txt': a.BASELINE_MARKER + '\n'})
            f.commit()
            base = f.git('rev-parse', 'HEAD').strip()
            row = a.evaluate(sc.DictTree({path: source}), 'SylphxAI/anyagents', None, TODAY)['findings'][0]
            f.write({'.github/stack-departures.txt': a.BASELINE_MARKER + '\n' + a.baseline_key(row) + '\n'})
            f.commit()
            result, report = f.check(base=base)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn('cannot grow', result.stdout)
            f.write({'.github/stack-departures.txt': ''})
            f.commit()
            result, report = f.check(base=base)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn('marker cannot be removed', result.stdout)

    def test_invalid_decision_fails_the_public_entrypoint(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            f.write({'.github/architecture-decisions.json': '{"version":1,"decisions":[{"reason":"allow"}]}'})
            f.commit()
            result, report = f.check()
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertTrue(report['unreadable'])

    def test_unknown_class_schema_never_exposes_bad_configuration_values(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            f.write({'.github/architecture-decisions.json': '{"version":1,"decisions":"fake-sensitive-value"}'})
            f.commit()
            result, report = f.check()
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertNotIn('fake-sensitive-value', result.stdout + json.dumps(report))

class HistoricalDecisionTests(unittest.TestCase):
    """Replay removal of a decision that expired on 2026-11-06."""

    TODAY = datetime.date(2026, 11, 7)
    DECISIONS = '.github/architecture-decisions.json'
    decision = StructuralBoundaryTests.decision

    def files(self):
        files = dict([VIOLATIONS['C5'], VIOLATIONS['C4']])
        rows = a.evaluate(sc.DictTree(files), 'SylphxAI/anyagents', None, self.TODAY)['findings']
        decision = self.decision(next(row for row in rows if row['class'] == 'C5'))
        decision['expires'] = '2026-11-06'
        files[self.DECISIONS] = json.dumps({'version': 1, 'decisions': [decision]})
        files[sc.BASELINE] = a.BASELINE_MARKER + '\n' + ''.join(
            sc.adoption.RULE_MARKER + 'architecture/' + row['class'] + '/' + row['rule'] + '\n'
            for row in rows) + '\n'.join(map(a.baseline_key, rows)) + '\n'
        return files, rows

    def test_historical_expiry_keeps_true_findings_without_an_exemption(self):
        files, expected = self.files()
        for today, exempt in [(datetime.date(2026, 11, 6), True), (self.TODAY, False)]:
            with self.subTest(today=today):
                report = a.evaluate(sc.DictTree(files), 'SylphxAI/anyagents', None, today,
                                    ignore_expired=True)
                self.assertEqual(list(map(a.baseline_key, report['findings'])),
                                 list(map(a.baseline_key, expected)))
                self.assertEqual(report['unreadable'], [])
                self.assertEqual(bool(report['decisions']), exempt)
                row = next(row for row in report['findings'] if row['class'] == 'C5')
                self.assertEqual(bool(row['decision']), exempt)
        report = a.evaluate(sc.DictTree(files), 'SylphxAI/anyagents', None, self.TODAY)
        self.assertEqual(len(report['decision_errors']), 1)
        self.assertEqual(len(report['findings']), len(expected))
        self.assertEqual(report['unreadable'], [])

    def test_historical_expiry_does_not_skip_schema_or_duplicate_validation(self):
        files, _ = self.files()
        decision = json.loads(files[self.DECISIONS])['decisions'][0]
        for rows, message in [([decision | {'expires': 'not-a-date'}], 'expiry must be an ISO date'),
                              ([decision | {'contract': 'not-a-url'}], 'must link'),
                              ([decision, decision], 'duplicate architecture decision')]:
            with self.subTest(message=message):
                files[self.DECISIONS] = json.dumps({'version': 1, 'decisions': rows})
                with self.assertRaisesRegex(ValueError, message):
                    a.evaluate(sc.DictTree(files), 'SylphxAI/anyagents', None, self.TODAY,
                               ignore_expired=True)

    def test_removing_expired_decision_passes_but_new_debt_and_expired_head_fail(self):
        for change in ('remove', 'new-violation', 'retain'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                f = GitFixture(d)
                files, expected = self.files()
                f.write(files)
                f.commit()
                base = f.git('rev-parse', 'HEAD').strip()
                if change != 'retain':
                    (f.root / self.DECISIONS).unlink()
                if change == 'new-violation':
                    f.write({'src/new.rs': VIOLATIONS['C6'][1]})
                f.commit()
                result, report = f.check(base=base, today=self.TODAY)
                self.assertEqual(result.returncode, int(change != 'remove'), result.stdout + result.stderr)
                self.assertEqual(report['unreadable'], [])
                self.assertEqual(len(report['decision_errors']), int(change == 'retain'))
                if change == 'retain':
                    self.assertEqual(result.stdout.count('architecture decision expired:'), 1)
                    self.assertEqual(report['legacy_errors'], [])
                inherited = [row for row in report['findings'] if row['disposition'] == 'inherited']
                self.assertEqual({a.baseline_key(row) for row in inherited},
                                 {a.baseline_key(row) for row in expected})
                self.assertTrue(all(row['decision'] is None for row in inherited))
                self.assertTrue(all(row['baseline_recorded'] for row in inherited))
                if change == 'new-violation':
                    self.assertEqual([(row['path'], row['rule']) for row in report['findings']
                                      if row['disposition'] == 'regression'],
                                     [('src/new.rs', 'unexplained-suppression')])

    def test_offline_adoption_ignores_only_the_base_expiry(self):
        files, expected = self.files()
        files['.github/workflows/stack.yml'] = (
            'uses: SylphxAI/.github/.github/actions/stack-conformance@bc664ac7410c00d233fe4f729b6747969a4a9bed # main\n')
        head = {path: text for path, text in files.items() if path != self.DECISIONS}
        report = sc.adoption.plan_adoption(sc.DictTree(files), sc.DictTree(head),
            'SylphxAI/anyagents', shared_repo=str(ROOT), today=self.TODAY)
        self.assertEqual({line for line in sc.parse_baseline(report['baseline_text'])
                          if line.startswith('architecture ')}, {a.baseline_key(row) for row in expected})
        with self.assertRaisesRegex(ValueError, 'architecture decision expired:'):
            sc.adoption.plan_adoption(sc.DictTree(files), sc.DictTree(files),
                'SylphxAI/anyagents', shared_repo=str(ROOT), today=self.TODAY)

    def test_relocated_source_ignores_only_the_base_expiry(self):
        files, expected = self.files()
        prefix = 'legacy/component'
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        fixture = GitFixture(temporary.name)
        fixture.write({prefix + '/' + path: text for path, text in files.items()})
        fixture.commit()
        base = sc.Tree(str(fixture.root), 'HEAD')
        (fixture.root / prefix / self.DECISIONS).unlink()
        fixture.commit()
        current = sc.Tree(str(fixture.root), 'HEAD')
        records = [{'prefix': prefix, 'base_tree': 'a' * 40, 'source_repository': 'SylphxAI/anyagents',
                    'source_commit': 'b' * 40, 'source_tree': 'c' * 40, 'proof': 'exact-origin-tree'}]
        report, errors = sc.source_provenance.architecture_report(current, base, records,
            sc.BASELINE, None, self.TODAY, a, sc.parse_baseline)
        self.assertEqual(errors, [])
        self.assertEqual(report['unreadable'], [])
        self.assertEqual(len(report['findings']), len(expected))
        self.assertTrue(all(not row['changed'] and row['decision'] is None for row in report['findings']))
        report, errors = sc.source_provenance.architecture_report(base, base, records,
            sc.BASELINE, None, self.TODAY, a, sc.parse_baseline)
        self.assertEqual(errors, [])
        self.assertEqual(len(report['findings']), len(expected))
        self.assertEqual(len(report['decision_errors']), 1)
        self.assertEqual(report['decision_errors'][0]['path'], prefix + '/' + VIOLATIONS['C5'][0])

    def test_non_expiry_base_error_still_reports_unreadable_during_adoption(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            path, source = VIOLATIONS['C5']
            f.write({path: source, self.DECISIONS: '{invalid', '.github/workflows/stack.yml':
                     'uses: SylphxAI/.github/.github/actions/stack-conformance@bc664ac7410c00d233fe4f729b6747969a4a9bed # main\n'})
            f.commit()
            base = f.git('rev-parse', 'HEAD').strip()
            (f.root / self.DECISIONS).unlink()
            row = a.evaluate(sc.DictTree({path: source}), 'SylphxAI/anyagents', None, self.TODAY)['findings'][0]
            f.write({sc.BASELINE: a.BASELINE_MARKER + '\n' + sc.adoption.RULE_MARKER +
                     'architecture/C5/polling-loop\n' + a.baseline_key(row) + '\n'})
            f.commit()
            result, report = f.check(base=base, today=self.TODAY)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertTrue(any(row['path'] == 'base architecture configuration' and
                                'Expecting property name' in row['reason'] for row in report['unreadable']), report)

    def test_expired_head_preserves_475_records_and_reports_a_real_stale_record(self):
        case = json.loads((ROOT / 'tests/fixtures/architecture-expired-decision/case.json').read_text())
        files = {case['path']: '// context\n' * case['prefix_lines'] + case['source'],
                 'src/settings.py': 'import os\n' + ''.join(
                     f'value_{n} = os.getenv("SETTING_{n}")\n' for n in range(case['inherited_settings']))}
        rows = a.evaluate(sc.DictTree(files), 'example/product', None, self.TODAY)['findings']
        self.assertEqual(len(rows), 475)
        polling = next(row for row in rows if row['rule'] == 'polling-loop')
        self.assertEqual(polling['line'], 411)
        decision = self.decision(polling) | {'repository': 'example/product',
            'expires': case['expires'], 'authority': case['authority']}
        files[self.DECISIONS] = json.dumps({'version': 1, 'decisions': [decision]})
        files[sc.BASELINE] = (a.BASELINE_MARKER + '\n' + sc.adoption.RULE_MARKER +
            'architecture/C5/polling-loop\n' + sc.adoption.RULE_MARKER +
            'architecture/C4/undeclared-setting\n' + '\n'.join(map(a.baseline_key, rows)) + '\n')
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            f.write(files)
            f.commit()
            base = f.git('rev-parse', 'HEAD').strip()
            for stale in (False, True):
                with self.subTest(stale=stale):
                    if stale:
                        f.write({'src/settings.py': files['src/settings.py'].replace(
                            'value_473 = os.getenv("SETTING_473")\n', '')})
                        f.commit()
                    result, report = f.check(base=base, repository='example/product', today=self.TODAY)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertFalse(report['passed'])
                    self.assertEqual(len(report['findings']), 475 - int(stale))
                    self.assertEqual(report['unreadable'], [])
                    self.assertTrue(all(row['disposition'] == 'inherited' and row['decision'] is None
                                        for row in report['findings']))
                    self.assertEqual(len(report['decision_errors']), 1)
                    error = report['decision_errors'][0]
                    self.assertRegex(error['decision_id'], r'^[a-f0-9]{64}$')
                    self.assertEqual({k: error[k] for k in ('path', 'line', 'expires', 'authority')},
                                     {'path': case['path'], 'line': 411, 'expires': case['expires'],
                                      'authority': case['authority']})
                    for detail in (error['decision_id'], case['path'] + ':411', case['expires'], case['authority']):
                        self.assertIn(detail, error['reason'])
                        self.assertIn(detail, result.stdout)
                    self.assertEqual(result.stdout.count('architecture decision expired:'), 1)
                    self.assertEqual(report['legacy_errors'], [])
                    self.assertEqual(len(report['notices']), int(stale))
                    if stale:
                        self.assertIn('stale architecture baseline record:', report['notices'][0])

    def test_multiple_expired_decisions_each_report_once_and_ids_survive_date_changes(self):
        files, rows = self.files()
        decisions = [self.decision(row) | {'expires': '2026-11-06'} for row in rows]
        files[self.DECISIONS] = json.dumps({'version': 1, 'decisions': decisions})
        reports = [a.evaluate(sc.DictTree(files), 'SylphxAI/anyagents', None, day)
                   for day in (self.TODAY, self.TODAY + datetime.timedelta(days=1))]
        for report in reports:
            self.assertEqual(len(report['decision_errors']), len(decisions))
            self.assertEqual(len(report['findings']), len(rows))
            self.assertEqual(report['decisions'], [])
            self.assertEqual(report['unreadable'], [])
            self.assertTrue(all(row['decision'] is None for row in report['findings']))
        self.assertEqual([row['decision_id'] for row in reports[0]['decision_errors']],
                         [row['decision_id'] for row in reports[1]['decision_errors']])
        self.assertEqual(len({row['decision_id'] for row in reports[0]['decision_errors']}), len(decisions))

    def test_scan_refuses_expired_decision_after_discovery(self):
        import contextlib
        import io
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            files, expected = self.files()
            f.write(files)
            f.commit()
            output = io.StringIO()
            with contextlib.redirect_stdout(output), mock.patch.object(
                    sc.datetime, 'datetime') as clock:
                clock.now.return_value.date.return_value = self.TODAY
                with self.assertRaisesRegex(SystemExit, 'architecture decision expired:'):
                    sc.cmd_scan(SimpleNamespace(repo=str(f.root), rev='HEAD', repository='SylphxAI/anyagents'))
            for row in expected:
                self.assertIn(a.baseline_key(row), output.getvalue())


class DistributionTests(unittest.TestCase):
    def test_downloaded_action_reports_sha_only_when_immutable(self):
        import os
        import shutil
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            source = root / 'downloaded'
            action = source / '.github/actions/stack-conformance'
            shutil.copytree(ACTION, action)
            (source / 'scripts').mkdir()
            for name in ('action_pin_drift_check.py', 'audit_optimistic_merge.py', 'source_provenance.py', 'workflow_ref_policy.py'):
                shutil.copy(ROOT / 'scripts' / name, source / 'scripts' / name)
            (source / 'policy').mkdir()
            for name in ('architecture-repositories.json', 'source-relocations.json'):
                shutil.copy(ROOT / 'policy' / name, source / 'policy' / name)
            (root / 'consumer').mkdir()
            f = GitFixture(root / 'consumer')
            report = root / 'report.json'
            for pin, reported in [('a'*40, 'a'*40), ('main', None)]:
                run = subprocess.run(['python3', str(action / 'stack_conformance.py'), 'check',
                    '--repo', str(f.root), '--base', f.base, '--head', 'HEAD', '--report', str(report),
                    '--repository', 'Cubeage/example'], capture_output=True, text=True,
                    env=os.environ | {'STACK_CONFORMANCE_CHECKER_COMMIT': pin})
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                data = json.loads(report.read_text())
                self.assertEqual(data['checker_commit'], reported)

class StandardFitRegressionTests(unittest.TestCase):
    evaluate = StructuralBoundaryTests.evaluate

    def test_script_environment_is_declared_and_missing_schema_refuses(self):
        declaration = {'type': 'object', 'properties': {
            'PUBLISH_TOKEN': {'type': 'string', 'writeOnly': True}}}
        files = {'scripts/publisher.py': 'import os\ntoken = os.environ["PUBLISH_TOKEN"]\n',
                 'scripts/env.schema.json': json.dumps(declaration)}
        self.assertEqual(self.evaluate(files)['findings'], [])
        del declaration['properties']['PUBLISH_TOKEN']
        files['scripts/env.schema.json'] = json.dumps(declaration)
        findings = self.evaluate(files)['findings']
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]['rule'], 'undeclared-setting')
        self.assertEqual(findings[0]['path'], 'scripts/publisher.py')


    def test_negative_fixture_declarations_are_excluded_but_real_invalid_configs_fail(self):
        invalid = {'sylphx.toml': 'this is = = not toml\n', 'env.schema.json': '{invalid\n'}
        for name, source in invalid.items():
            with self.subTest(name=name):
                fixture = 'tools/launch-gates/fixtures/b-invalid/' + name
                report = self.evaluate({fixture: source})
                self.assertEqual(report['unreadable'], [])
                self.assertEqual(report['findings'], [])
                self.assertIn(fixture, [row['path'] for row in report['excluded_paths']])
                with self.assertRaisesRegex(ValueError, 'invalid environment declaration'):
                    self.evaluate({'config/' + name: source})

    def test_fixture_environment_keys_cannot_authorize_production_reads(self):
        fixtures = {
            'tools/fixtures/valid/sylphx.toml': '[env]\nFIXTURE_SETTING = "example"\n',
            'tests/env.schema.json': '{"properties":{"FIXTURE_SETTING":{"type":"string"}}}\n',
            'tools/__fixtures__/.env.example': 'FIXTURE_SETTING=\n',
            '.github/actions/test/fixture.yml': 'env:\n  FIXTURE_SETTING: example\n',
        }
        source = 'import os\nvalue = os.getenv("FIXTURE_SETTING")\n'
        for path, declaration in fixtures.items():
            with self.subTest(path=path):
                report = self.evaluate({path: declaration, 'src/settings.py': source})
                self.assertEqual([row['rule'] for row in report['findings']], ['undeclared-setting'])
                real = 'config/' + pathlib.PurePosixPath(path).name
                if path.endswith('.yml'):
                    real = '.github/workflows/ci.yml'
                self.assertEqual(self.evaluate({real: declaration, 'src/settings.py': source})['findings'], [])

    def test_vendor_scope_excludes_dependency_sources_and_configuration_only(self):
        for scope in ('thirdparty', 'third_party', 'third-party', 'external'):
            with self.subTest(scope=scope):
                vendor = 'client/robot_socket/bot/' + scope + '/linux/scons/'
                files = {vendor + 'setup.py': 'print "Python 2 dependency"\n',
                         vendor + 'sylphx.toml': 'this is = = not toml\n',
                         vendor + '.env.example': 'VENDOR_SETTING=\n',
                         'src/thirdparty_adapter.py': 'import os\nvalue = os.getenv("VENDOR_SETTING")\n'}
                report = self.evaluate(files)
                self.assertEqual(report['unreadable'], [])
                self.assertEqual([row['path'] for row in report['findings']], ['src/thirdparty_adapter.py'])
                self.assertEqual(report['findings'][0]['rule'], 'undeclared-setting')
                self.assertEqual(len(report['excluded_paths']), 3)
                files['client/robot_socket/bot/src/setup.py'] = 'print "invalid production Python"\n'
                self.assertEqual([row['path'] for row in self.evaluate(files)['unreadable']],
                                 ['client/robot_socket/bot/src/setup.py'])

    def test_sylphx_environment_tables_and_inline_tables_declare_names(self):
        toml = '[env.CUBEAGE_ADMIN_CONNECT_URL]\nvalue = "https://example.invalid"\n[env]\nSECOND_SETTING = { value = "x" }\n'
        source = 'import os\na = os.getenv("CUBEAGE_ADMIN_CONNECT_URL")\nb = os.environ.get("SECOND_SETTING")\n'
        self.assertEqual(self.evaluate({'sylphx.toml': toml, 'src/a.py': source})['findings'], [])

    def test_toml_service_idle_floor_needs_a_recorded_decision(self):
        source = '[[services]]\nname = "api"\nmin_instances = 2\n'
        rows = self.evaluate({'sylphx.toml': source})['findings']
        self.assertEqual([(r['class'], r['rule'], r['line']) for r in rows], [('C5', 'idle-floor', 3)])
        self.assertEqual(self.evaluate({'sylphx.toml': source.replace('= 2', '= 0')})['findings'], [])

    def test_real_owning_service_paths_allow_only_their_capability(self):
        for path in ['services/money/crates/money-api/src/stripe.rs', 'kernel/billing/crates/billing-metering/src/stripe.rs']:
            source = 'let key = std::env::var("STRIPE_SECRET_KEY");\nlet base = "https://api.stripe.com/v1";\n'
            rows = self.evaluate({path: source, '.env.example': 'STRIPE_SECRET_KEY=\n'}, 'SylphxAI/sylphx')['findings']
            self.assertEqual(rows, [])
        source = 'let base = "https://api.stripe.com/v1";\n'
        self.assertEqual(self.evaluate({'services/auth/src/a.rs': source}, 'SylphxAI/sylphx')['findings'][0]['class'], 'C2')

    def test_existing_provider_host_bypasses_have_paired_controls(self):
        hosts = ['rest.nexmo.com/sms/json', 'buy.itunes.apple.com/verifyReceipt',
                 'androidpublisher.googleapis.com/androidpublisher', 'fcm.googleapis.com/v1',
                 'api.stripe.com/v1', 'fal.ai', 'queue.fal.ai/model', 'api.replicate.com/v1']
        for host in hosts:
            with self.subTest(host=host):
                source = 'const ENDPOINT = "https://' + host + '";\n'
                self.assertEqual(self.evaluate({'src/a.ts': source}, 'Cubeage/product')['findings'][0]['class'], 'C2')
                self.assertEqual(self.evaluate({'src/a.ts': '// ' + source}, 'Cubeage/product')['findings'], [])
                self.assertEqual(self.evaluate({'tests/a.ts': source}, 'Cubeage/product')['findings'], [])
        self.assertEqual(self.evaluate({'src/a.ts': 'const endpoint = "https://api.stripe.com.evil.invalid";\n'}, 'Cubeage/product')['findings'], [])

    def test_google_play_store_publish_distinguished_from_play_billing(self):
        # Play Store app-bundle (.aab) publishing endpoints paired with /upload/androidpublisher
        # (e.g. keel publish --store play) are store publishing, not Play Billing / Money.
        publish_src = (
            'pub struct Endpoints { pub play_api: String, pub play_upload: String, pub asc_api: String }\n'
            'impl Default for Endpoints { fn default() -> Self { Self {\n'
            '    play_api: "https://androidpublisher.googleapis.com/androidpublisher/v3".into(),\n'
            '    play_upload: "https://androidpublisher.googleapis.com/upload/androidpublisher/v3".into(),\n'
            '    asc_api: "https://api.appstoreconnect.apple.com".into(),\n'
            '} } }\n'
        )
        self.assertEqual(self.evaluate({'crates/keel-cli/src/publish/mod.rs': publish_src}, 'SylphxAI/keel')['findings'], [])

        # Direct Play Store edits/bundles endpoint without billing terms is store publishing.
        edits_src = 'const U = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications/com.example/edits";\n'
        self.assertEqual(self.evaluate({'src/publish.ts': edits_src}, 'SylphxAI/keel')['findings'], [])

        # Play Billing / IAP endpoints MUST still fail C2 provider-bypass.
        billing_src = 'const U = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications/com.example/purchases/products/p/tokens/t";\n'
        self.assertEqual(self.evaluate({'src/iap.ts': billing_src}, 'Cubeage/product')['findings'][0]['class'], 'C2')

        # Fail closed: smuggling any Play Billing path alongside /upload/androidpublisher still trips C2.
        mixed_src = (
            'const UP = "https://androidpublisher.googleapis.com/upload/androidpublisher/v3";\n'
            'const API = "https://androidpublisher.googleapis.com/androidpublisher/v3";\n'
            'const CHECK = `${API}/applications/${pkg}/purchases/subscriptions/${token}`;\n'
        )
        findings = self.evaluate({'src/mixed.ts': mixed_src}, 'Cubeage/product')['findings']
        self.assertEqual(len(findings), 2)
        self.assertTrue(all(f['class'] == 'C2' for f in findings))

    def test_catalog_covers_products_missing_from_old_ten_name_list(self):
        for name in ['kalkas', 'tryit', 'tachyn']:
            source = 'const TENANT = "' + name + '";\n'
            self.assertEqual(self.evaluate({'src/a.ts': source})['findings'][0]['class'], 'C3')

    def test_cubeage_shared_layers_cannot_compile_a_title_identity(self):
        source = 'const TITLE = "fun-big2-hk";\n'
        for repository in ['Cubeage/cubeage-platform', 'Cubeage/cubeage-kit', 'Cubeage/tycoon-engine']:
            self.assertEqual(self.evaluate({'src/a.ts': source}, repository)['findings'][0]['class'], 'C3')
        self.assertEqual(self.evaluate({'src/a.ts': source}, 'Cubeage/fun-big2-hk')['findings'], [])

    def test_catalog_generation_counts_all_orgs_and_rejects_incomplete_sources(self):
        import runpy
        build = runpy.run_path(str(ROOT / 'scripts/build_architecture_catalog.py'))['build']
        snapshot = json.loads((ROOT / 'policy/architecture-repositories.json').read_text())
        generated = build(snapshot)
        self.assertEqual(generated, snapshot)
        self.assertEqual(len(generated['repositories']), sum(s['repository_count'] for s in generated['sources']))
        self.assertEqual({s['organization'] for s in generated['sources']}, {'SylphxAI', 'Cubeage', 'EpiowAI', 'OzyrixLtd'})
        snapshot['sources'].append({'organization': 'TseFamily'})
        snapshot['repositories'].append({'full_name': 'TseFamily/personal', 'id': -1, 'archived': False})
        snapshot['products'].append({'repository': 'TseFamily/personal', 'repository_id': -1, 'product': 'Personal'})
        self.assertEqual(build(snapshot), generated)
        snapshot['sources'][0]['repository_count'] += 1
        with self.assertRaises(ValueError):
            build(snapshot)

    def test_catalog_uses_live_canonical_ids_and_preserves_protected_repo(self):
        data = json.loads((ROOT / 'policy/architecture-repositories.json').read_text())
        repos = {row['full_name']: row for row in data['repositories']}
        for name, repo_id in {'SylphxAI/anyagents': 1424221229, 'SylphxAI/sylphx': 1117000933,
                              'SylphxAI/tryit': 1180846641, 'EpiowAI/epiow-legacy': 1287699702}.items():
            self.assertEqual(repos[name]['id'], repo_id)
            self.assertIn((name, repo_id), {(r['repository'], r['repository_id']) for r in data['products']})
        for name in ('anyagents', 'craton', 'sylphx', 'sylphx-os', 'sylphx-fabric', 'sylphx-data',
                     'sylphx-cell', 'sylphx-vcs', 'solid-web'):
            self.assertIn('SylphxAI/' + name, data['shared_layers'])
        for name in ('pixzy', 'tryit', 'suite', 'partners', 'growth', 'karaoke'):
            self.assertIn('SylphxAI/' + name, {r['repository'] for r in data['products']})
        for full_name in ('EpiowAI/epiow-desk', 'Cubeage/apex-drift-keel', 'Cubeage/mythboard-keel'):
            self.assertIn(full_name, {r['repository'] for r in data['products']})
        self.assertFalse(repos['SylphxAI/growth']['archived'])
        self.assertNotIn('SylphxAI/cloud', repos)
        self.assertFalse(any(name.startswith('Hypothesis-Idea/') for name in repos))

    def test_catalog_regeneration_prunes_retired_repos_without_losing_raw_counts(self):
        import runpy
        build = runpy.run_path(str(ROOT / 'scripts/build_architecture_catalog.py'))['build']
        path = ROOT / 'policy/architecture-repositories.json'
        generated = json.loads(path.read_text())
        snapshot = json.loads(path.read_text())
        source = next(s for s in snapshot['sources'] if s['organization'] == 'SylphxAI')
        source['omitted_retired_count'] -= 1
        source['repository_count'] += 1
        snapshot['repositories'].append({'full_name': 'SylphxAI/spiron', 'id': 1159310989, 'archived': True})
        self.assertEqual(build(snapshot), generated)
        snapshot['repositories'][-1]['archived'] = False
        with self.assertRaisesRegex(ValueError, 'no longer archived'):
            build(snapshot)

    def test_catalog_rejects_a_product_name_that_disagrees_with_its_id(self):
        import runpy
        build = runpy.run_path(str(ROOT / 'scripts/build_architecture_catalog.py'))['build']
        snapshot = json.loads((ROOT / 'policy/architecture-repositories.json').read_text())
        tryit = next(r for r in snapshot['products'] if r['repository'] == 'SylphxAI/tryit')
        tryit['repository_id'] = 1152968983  # the archived original, not the live renamed repository
        with self.assertRaisesRegex(ValueError, 'canonical repository and ID'):
            build(snapshot)


class CompletionAndConfigNegatives(unittest.TestCase):
    evaluate = StructuralBoundaryTests.evaluate

    def test_evidence_must_be_a_positive_completion_condition(self):
        for source in ['if merged || receipt.verified { settle_completed(); }',
                       'if merged && !receipt.verified { settle_completed(); }',
                       'if merged { settle_completed(receipt); }']:
            self.assertEqual(self.evaluate({'src/a.rs': source})['findings'][0]['class'], 'C7')

    def test_toml_documentation_string_is_not_a_service_floor(self):
        source = 'description = """\nmin_instances = 2\n"""\n'
        self.assertEqual(self.evaluate({'sylphx.toml': source})['findings'], [])

class CatalogAndDeclarationCorrections(unittest.TestCase):
    evaluate = StructuralBoundaryTests.evaluate

    def test_upstream_services_and_tooling_are_not_downstream_products(self):
        files = {
            'services/build/crates/build-api/src/metering.rs': 'pub const SERVICE: &str = "build";\n',
            'services/ai/crates/ai-server/src/paid_dispatch.rs': 'pub const POOL: &str = "ai";\n',
            'tools/sylphx-gen/src/products.rs': 'pub const PLATFORM: &str = "platform";\n',
            'services/sandboxes/crates/sandboxes-api/src/cell.rs': 'let image = "build";\n',
        }
        self.assertEqual(self.evaluate(files, 'SylphxAI/sylphx')['findings'], [])
        self.assertEqual(self.evaluate({'src/a.rs': 'const LEVEL: &str = "info";\n'}, 'Cubeage/cubeage-platform')['findings'], [])

    def test_epiow_and_ozyrix_are_engine_consumers(self):
        for name in ['epiow', 'Epiow', 'epiow-minutes', 'ozyrix', 'Ozyrix']:
            self.assertEqual(self.evaluate({'src/a.rs': 'const TENANT: &str = "' + name + '";\n'})['findings'][0]['class'], 'C3')
        self.assertEqual(self.evaluate({'src/a.rs': 'const TENANT: &str = "TACHYN";\n'})['findings'], [])
        self.assertEqual(self.evaluate({'src/a.rs': 'use tachyn_suffix;\n'})['findings'], [])

    def test_action_environment_mapping_is_a_declaration(self):
        files = {'.github/actions/action/action.yml': 'runs:\n  steps:\n    - env:\n        DECLARED_SETTING: ${{ inputs.setting }}\n      run: command\n',
                 'src/a.py': 'import os\na = os.getenv("DECLARED_SETTING")\n'}
        self.assertEqual(self.evaluate(files)['findings'], [])

    def test_yaml_declaration_removal_flags_new_gap_and_preserves_old_debt(self):
        with tempfile.TemporaryDirectory() as d:
            f = GitFixture(d)
            f.write({'.github/workflows/check.yml': 'jobs:\n  test:\n    env:\n      WAS_DECLARED: literal\n',
                     'src/a.py': 'import os\na = os.getenv("WAS_DECLARED")\nb = os.getenv("OLD_UNDECLARED")\n'})
            f.commit()
            before = f.git('rev-parse', 'HEAD').strip()
            f.write({'.github/workflows/check.yml': 'jobs:\n  test:\n    name: changed\n'})
            f.commit()
            result, report = f.check(base=before)
            self.assertEqual(result.returncode, 1, result.stdout)
            rows = {r['line']: r['disposition'] for r in report['findings']}
            self.assertEqual(rows[2], 'regression')
            self.assertEqual(rows[3], 'inherited')


    def test_cargo_build_script_standard_env_vars_are_allowed(self):
        files = {
            'crates/keel-example-services/build.rs': 'fn main() { let _ = std::env::var_os("OUT_DIR"); let _ = std::env::var("CARGO_MANIFEST_DIR"); }\n',
            'crates/keel-example-services/src/lib.rs': 'pub fn bad() { let _ = std::env::var_os("OUT_DIR"); }\n',
        }
        findings = self.evaluate(files)['findings']
        self.assertEqual([f['path'] for f in findings], ['crates/keel-example-services/src/lib.rs'])


    def test_prepare_cached_and_rust_retain_eviction_are_not_economy_cache_reads(self):
        files = {
            'crates/mail-core/src/storage/offline/replay.rs': (
                'fn claim_due(db: &Connection, now_ms: i64) -> Result<(), Error> {\n'
                '    let mut stmt = db.prepare_cached("SELECT 1 FROM pending_mutations")?;\n'
                '    let _ = stmt;\n'
                '    Ok(())\n'
                '}\n'
            ),
            'crates/puzzled-server/src/money/entitlements.rs': (
                'pub fn refresh_grants(&self, user_id: &str) {\n'
                '    if let Ok(mut cache) = self.grants.lock() {\n'
                '        cache.retain(|(subject, _), _| subject != user_id);\n'
                '    }\n'
                '}\n'
            ),
        }
        findings = self.evaluate(files)['findings']
        self.assertEqual([f for f in findings if f['rule'] == 'cache-economy'], [])

        bad = {
            'crates/puzzled-server/src/money/entitlements.rs': (
                'pub fn refresh_grants(&self, user_id: &str) -> Option<Grant> {\n'
                '    if let Ok(cache) = self.grants.lock() {\n'
                '        return cache.get(user_id).cloned();\n'
                '    }\n'
                '    None\n'
                '}\n'
            ),
        }
        bad_findings = self.evaluate(bad)['findings']
        self.assertTrue(any(f['rule'] == 'cache-economy' for f in bad_findings))


if __name__ == '__main__':
    unittest.main()
