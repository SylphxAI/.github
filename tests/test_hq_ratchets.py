"""HQ #523 / #510 mechanical refusals, controls and Git diff boundaries."""
import json
from pathlib import Path
from textwrap import dedent

import pytest
import test_stack_conformance as stack_tests

sc = stack_tests.sc

arch = sc.architecture
deploy = arch.deployment_ratchets
STRICT = "strict-env-isolation-required"
MAX = "ha-no-public-max-instances-one"
MIN = "ha-tier1-min-instances-floor"
RECREATE = "ha-no-unwaived-recreate"
TTL = "k8s-job-ttl-required"
FLASH = "hq510-ssr-auth-theme-flash"


def rules(hits):
    return [rule for _, rule, _ in hits]


def run(scan, head, base="", added=None):
    if added is None:
        added = set(range(1, len(head.splitlines()) + 1))
    return rules(scan(head, base, added))


def ssr(head, base="", added=None):
    return run(lambda h, b, d: sc.ssr_flash.findings(h, b, ".tsx", d, arch), head, base, added)


SERVICE = 'version = "2"\n[[services]]\nname = "api"\npublic_networking = true\n'


@pytest.mark.parametrize("extra, expected", [
    ('max_instances = 1\n', [STRICT, MAX]),
    ('env_isolation = "strict"\nmax_instances = 0x1\n', [MAX]),
    ('env_isolation = "strict"\nmax_instances = 1 # ha-singleton-fenced: postgres lease\n', []),
    ('env_isolation = "strict"\n# ha-singleton-fenced: postgres lease\nmax_instances = 1\n', []),
    ('max_instances = 1 # ha-singleton-fenced:\n', [STRICT, MAX]),
    ('public_demo = "# ha-singleton-fenced: example"\nmax_instances = 1\n', [STRICT, MAX]),
    ('other = 1 # ha-singleton-fenced: different key\nmax_instances = 1\n', [STRICT, MAX]),
    ('env_isolation = "strict"\nmax_instances = 10\n', []),
    ('"max_instances" = 1\n', [STRICT, MAX]),
    ('env_isolation = "strict"\n[services.example]\nmax_instances = 1\n', []),
    ('example = """\n[[services]]\nmax_instances = 1\n"""\n', [STRICT]),
])
def test_manifest_scope_and_waivers(extra, expected):
    assert run(deploy.service_findings, SERVICE + extra) == expected


def test_manifest_legacy_private_and_unchanged():
    old = SERVICE + 'max_instances = 1\n'
    assert run(deploy.service_findings, old + 'cpu = 2\n', old, {6}) == []
    assert run(deploy.service_findings, old, "", {2}) == [STRICT]
    assert run(deploy.service_findings, old.replace('true', 'false')) == [STRICT]
    assert run(deploy.service_findings, old.replace('"2"', '"1"')) == [MAX]
    assert run(deploy.service_findings, old.replace('[[services]]', '[[ services ]]'), old, {2}) == []


@pytest.mark.parametrize("floor", [0, 1])
def test_tier1_downgrade_and_existing_elastic_floor(floor):
    prefix = SERVICE + 'env_isolation = "strict"\n'
    marked = prefix.replace('[[services]]', '[[services]] # ha-tier: 1')
    minimum = f'min_instances = {floor}\n'
    assert run(deploy.service_findings, marked + minimum) == [MIN]
    assert run(deploy.service_findings, prefix + minimum, marked + 'min_instances = 2\n', {6}) == [MIN]
    assert run(deploy.service_findings, prefix + minimum, prefix + 'min_instances = 2\n', {6}) == []
    assert run(deploy.service_findings, marked + minimum, marked + minimum, {6}) == []
    assert run(deploy.service_findings, marked + '# ha-tier1-downgrade-approved: policy ref\n' + minimum) == []
    assert run(deploy.service_findings, marked + minimum.rstrip() + ' # ha-tier1-downgrade-approved: policy ref\n') == []


DEPLOY = dedent('''\
    apiVersion: apps/v1
    kind: Deployment
    metadata:
      name: web
    spec:
      strategy:
        type: Recreate
    ''')
JOB = 'apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: worker\nspec:\n  backoffLimit: 2\n'


def test_recreate_requires_the_exact_deployment_strategy_and_line():
    scan = deploy.kubernetes_findings
    assert run(scan, DEPLOY) == [RECREATE]
    assert run(scan, DEPLOY.replace('type: Recreate', 'type: "Recreate" # ha-recreate-fenced: lease')) == []
    assert run(scan, DEPLOY.replace('type: Recreate', '# ha-recreate-fenced: lease\n    type: Recreate')) == []
    assert run(scan, DEPLOY.replace('type: Recreate', 'type: Recreate # ha-recreate-fenced:')) == [RECREATE]
    assert run(scan, DEPLOY, DEPLOY, {3}) == []
    assert run(scan, DEPLOY.replace('strategy:', 'template:')) == []
    assert run(scan, DEPLOY.replace('kind: Deployment', 'kind: StatefulSet')) == []
    assert run(scan, DEPLOY.replace('strategy:', 'example: |\n    strategy:')) == []


def test_ttl_is_only_on_a_new_top_level_batch_job():
    scan = deploy.kubernetes_findings
    assert run(scan, JOB) == [TTL]
    assert run(scan, JOB, JOB, {2}) == []
    assert run(scan, JOB + '  ttlSecondsAfterFinished: 0 # immediate cleanup\n') == []
    assert run(scan, JOB + '  # ttlSecondsAfterFinished: 300\n') == [TTL]
    assert run(scan, JOB + '  template:\n    ttlSecondsAfterFinished: 300\n') == [TTL]
    assert run(scan, JOB.replace('kind: Job', 'kind: CronJob')) == []
    assert run(scan, JOB.replace('batch/v1', 'example.net/v1')) == []
    assert run(scan, 'kind: List\nitems:\n' + '\n'.join('  ' + line for line in JOB.splitlines())) == []
    assert run(scan, JOB + '--- # second document\n' + JOB.replace('worker', 'other') + '  ttlSecondsAfterFinished: 60\n') == [TTL]
    assert run(scan, JOB.replace('spec:\n', 'spec: {ttlSecondsAfterFinished: 60, backoffLimit: 2}\n# ')) == []
    assert run(scan, JOB.replace('  backoffLimit: 2', '  <<: *commonConfig')) == []


HPA = dedent('''\
    apiVersion: autoscaling/v2
    kind: HorizontalPodAutoscaler
    metadata:
      name: autoscaler
      namespace: prod
      annotations:
        conformance.request-driven: "true"
    spec:
      minReplicas: 2
      scaleTargetRef:
        apiVersion: apps/v1
        kind: Deployment
        name: web
    ''')
WORKLOAD = DEPLOY.replace('  name: web', '  name: web\n  namespace: prod') + '''  template:
    metadata:
      labels:
        app: web
'''
BUDGET = dedent('''\
    apiVersion: policy/v1
    kind: PodDisruptionBudget
    metadata:
      name: web-availability
      namespace: prod
    spec:
      maxUnavailable: 1
      selector:
        matchLabels:
          app: web
    ''')


def idle(text, path='infra/scale.yaml'):
    return [r for r in arch.scan_file(path, text, 'sample/repo', set(), []) if r['rule'] == 'idle-floor']


def test_c5_intentional_ha_does_not_exempt_elastic_or_single_replica_floors():
    assert idle(HPA)
    annotation = HPA.replace('    conformance.request-driven:', '    ha-tier-1: "true"\n    conformance.request-driven:')
    assert not idle(annotation)
    assert idle(annotation.replace('minReplicas: 2', 'minReplicas: 1'))
    assert idle(annotation.replace('ha-tier-1: "true"', 'ha-tier-1: "false"'))
    assert not idle('# ha-tier: 1\n' + HPA)
    assert not idle(HPA.replace('HorizontalPodAutoscaler', 'ScaledObject').replace('minReplicas', 'minReplicaCount')
                    .replace('    conformance.request-driven:', '    conformance.always-on: true\n    conformance.request-driven:'))
    assert not idle(HPA + '---\n' + WORKLOAD + '---\n' + BUDGET)
    assert idle(HPA + '---\n' + WORKLOAD + '---\n' + BUDGET.replace('app: web', 'app: other'))
    assert idle(HPA + '---\n' + WORKLOAD + '---\n' + BUDGET.replace('namespace: prod', 'namespace: staging'))
    assert idle(HPA + '---\n' + BUDGET)
    assert not idle(SERVICE + '# ha-tier: 1\nmin_instances = 2\n', 'sylphx.toml')
    assert idle(SERVICE + 'min_instances = 2\n', 'sylphx.toml')


AUTH = dedent('''\
    export function Navbar(props: Props) {
      const [user, setUser] = createSignal<User | null>(null);
      createEffect(() => {
        setUser(props.user);
      });
      return <Header user={user()} />;
    }
    ''')


def test_ssr_auth_requires_both_added_constructs_and_the_same_setter():
    assert ssr(AUTH) == [FLASH]
    assert ssr(AUTH.replace('createSignal', 'useState').replace('createEffect', 'useEffect')) == [FLASH]
    assert ssr(AUTH.replace('createSignal', 'useState').replace('createEffect(() => {\n    setUser(props.user);\n  })',
                      'useEffect(() => setUser(props.user), [props.user])')) == [FLASH]
    assert ssr(AUTH, added={2}) == []
    assert ssr(AUTH, added={3, 4}) == []
    assert ssr(AUTH, AUTH, {1, 2, 3, 4, 5}) == []
    assert ssr(AUTH.replace('(null)', '(props.user)')) == []
    assert ssr(AUTH.replace('setUser(props.user);', 'setDifferentUser(props.user);')) == []
    assert ssr(AUTH.replace('setUser(props.user);', 'setUser(props.result);')) == []
    assert ssr(AUTH.replace('setUser(props.user);', '// setUser(props.user);')) == []
    assert ssr(AUTH.replace('setUser(props.user);', 'setUser(props.user);').replace('  createEffect', '  function later() {\n  createEffect').replace('  return', '  }\n  return')) == []
    assert ssr('const template = '+repr(AUTH)+';') == []


@pytest.mark.parametrize('storage', ['localStorage', 'window.localStorage', 'globalThis.localStorage'])
@pytest.mark.parametrize('key', ['theme', 'color-scheme', 'dark'])
def test_theme_reads_during_ssr_are_rejected(storage, key):
    read = f'{storage}.getItem("{key}")'
    assert ssr(f'const theme = {read};\n') == [FLASH]
    assert ssr(f'export function Navbar() {{\n  const theme = {read};\n  return <Header />;\n}}\n') == [FLASH]
    assert ssr(f'export function Navbar() {{\n  const theme = typeof window !== "undefined" ? {read} : "light";\n}}\n') == [FLASH]
    assert ssr(f'export function Navbar() {{\n  if (typeof window !== "undefined") {{\n    const theme = {read};\n  }}\n}}\n') == [FLASH]


@pytest.mark.parametrize('text', [
    'onMount(() => { const x = localStorage.getItem("theme"); });',
    'useEffect(() => localStorage.getItem("theme"), []);',
    'const readTheme = () => localStorage.getItem("theme");',
    'const t = typeof window !== "undefined" ? localStorage.getItem("theme") : "light";',
    'if (typeof window !== "undefined") {\n const t = localStorage.getItem("theme");\n}',
    'export function Head() { return <head><script>{"localStorage.getItem(\'theme\')"}</script></head>; }',
    'const x = someObject.localStorage.getItem("theme");',
    'const x = localStorage.getItem("session");',
    '// const t = localStorage.getItem("theme");',
    'const s = \x60const t = localStorage.getItem("theme");\x60;',
])
def test_safe_or_unrelated_theme_reads(text):
    assert ssr(text) == []


def test_theme_ignores_untouched_lines_and_inherited_occurrences():
    old = 'const theme = localStorage.getItem("theme");\n'
    assert ssr(old + 'export const a = 1;\n', old, {2}) == []
    assert ssr('\n' + old, old, {1, 2}) == []
    assert ssr(old + 'const alt = localStorage.getItem("theme");\n', old, {2}) == [FLASH]


class TestGitRatchets(stack_tests.GitTest):
    # Use the shared real-Git harness without re-running all its legacy cases.
    __test__ = False


@pytest.fixture
def repo():
    harness = TestGitRatchets()
    harness.setUp()
    try:
        yield harness
    finally:
        harness.tearDown()


def test_diff_gate_ci_annotations_report_and_scoping(repo):
    base = repo.commit({'README.md': '# test\n', 'deploy/sylphx.toml': SERVICE + 'max_instances = 1\n',
                        'infra/old.yaml': JOB})
    head = repo.commit({'deploy/sylphx.toml': SERVICE + 'max_instances = 1\ncpu = 2\n',
                        'infra/old.yaml': JOB + '  completions: 1\n',
                        'infra/new.yaml': DEPLOY + '---\n' + JOB,
                        'src/Navbar.jsx': AUTH,
                        '.github/workflows/sample.yml': DEPLOY + '---\n' + JOB,
                        'tests/no.yml': JOB, 'fixtures/sylphx.toml': SERVICE + 'max_instances = 1\n',
                        'src/__tests__/Sample.tsx': AUTH, 'src/testdata/Sample.tsx': AUTH,
                        'src/Sample.test.tsx': AUTH, 'src/Sample.spec.tsx': AUTH,
                        'src/Sample.stories.tsx': AUTH, 'stories/Sample.jsx': AUTH})
    status, stdout = repo.check(base, head)
    rows = json.loads((Path(repo.repo) / '.git/report.json').read_text())['new_line_ratchets']
    assert status == 1, stdout
    assert [(r['path'], r['line'], r['rule']) for r in rows] == [
        ('infra/new.yaml', 7, RECREATE), ('infra/new.yaml', 10, TTL), ('src/Navbar.jsx', 3, FLASH)]
    assert '::error file=infra/new.yaml,line=7::' in stdout
    status, stdout = repo.check('', head)
    assert status == 0, stdout
    assert not json.loads((Path(repo.repo) / '.git/report.json').read_text())['new_line_ratchets']


def test_git_new_service_header_only(repo):
    base = repo.commit({'sylphx.toml': SERVICE + 'max_instances = 1\n'})
    head = repo.commit({'sylphx.toml': SERVICE + 'max_instances = 1\n\n[[services]]\nname = "worker"\n'})
    status, stdout = repo.check(base, head)
    assert status == 1 and f'new {STRICT}' in stdout and MAX not in stdout, stdout


def test_web_ratchets_exact_diff_and_deletion_only_regressions(repo):
    from test_web_ratchets import CLIENT, HANDLER, META, ROUTE, STATIC, TIKTOK, post, web

    base = repo.commit({ROUTE: STATIC + 'export const revalidate = 60;\n' + HANDLER,
                        CLIENT: '"use server";\n' + post(META),
                        'apps/shop/src/old.ts': post(TIKTOK),
                        'assets/logo.71e1cf09.js': STATIC})
    route_x = 'apps/shop/src/app/(docs)/[slug]/route.tsx'
    head = repo.commit({ROUTE: STATIC + HANDLER, CLIENT: post(META),
                        route_x: STATIC + HANDLER,
                        'web/src/app/docs/helpers.ts': STATIC,
                        'web/src/docs/testdata/app/route.ts': STATIC,
                        'web/src/components/postback.test.ts': post(TIKTOK),
                        'web/src/server/postback.ts': post(META),
                        'apps/shop/src/old.ts': '// unrelated edit\n' + post(TIKTOK)})
    status, stdout = repo.check(base, head)
    report = json.loads((Path(repo.repo) / '.git/report.json').read_text())
    assert status == 1, stdout
    assert [(r['path'], r['line'], r['rule']) for r in report['new_line_ratchets']] == [
        (route_x, 1, web.CACHE_RULE), (ROUTE, 1, web.CACHE_RULE), (CLIENT, 1, web.CONVERSION_RULE)]
    assert f'::error file={ROUTE},line=1::' in stdout
    assert f'::error file={CLIENT},line=1::' in stdout
    assert repo.check('', head)[0] == 0
    assert repo.check(head, repo.commit({'README.md': '# unrelated\n'}))[0] == 0


CRON_BOUNDS = deploy.CRONJOB_BOUNDS_RULE
OPT_OUT_TTL = deploy.OPT_OUT_TTL_RULE


def test_hq713_cronjob_bounds_unit_positives_and_negatives():
    # Good bounded CronJob passes (Forbid + activeDeadlineSeconds + history limits).
    good = dedent("""\
        apiVersion: batch/v1
        kind: CronJob
        metadata:
          name: nightly-reconcile
        spec:
          schedule: "0 2 * * *"
          concurrencyPolicy: Forbid
          successfulJobsHistoryLimit: 1
          failedJobsHistoryLimit: 2
          jobTemplate:
            spec:
              activeDeadlineSeconds: 600
              template:
                spec:
                  restartPolicy: Never
    """)
    assert run(deploy.kubernetes_findings, good) == []

    # Good CronJob with ttlSecondsAfterFinished instead of explicit history limits passes.
    good_ttl = dedent("""\
        apiVersion: batch/v1
        kind: CronJob
        metadata:
          name: ttl-bounded
        spec:
          schedule: "*/15 * * * *"
          concurrencyPolicy: Replace
          jobTemplate:
            spec:
              activeDeadlineSeconds: 300
              ttlSecondsAfterFinished: 3600
    """)
    assert run(deploy.kubernetes_findings, good_ttl) == []

    # Kustomize patch without spec.schedule is skipped cleanly.
    kustomize_patch = dedent("""\
        apiVersion: batch/v1
        kind: CronJob
        metadata:
          name: etcd-snapshot
        spec:
          jobTemplate:
            spec:
              template:
                spec:
                  containers: []
    """)
    assert run(deploy.kubernetes_findings, kustomize_patch) == []

    # Missing activeDeadlineSeconds with Forbid (permanent self-deadlock hazard) fails.
    no_deadline = dedent("""\
        apiVersion: batch/v1
        kind: CronJob
        metadata:
          name: deadlocking-cron
        spec:
          schedule: "0 * * * *"
          concurrencyPolicy: Forbid
          successfulJobsHistoryLimit: 1
          failedJobsHistoryLimit: 2
          jobTemplate:
            spec:
              backoffLimit: 2
    """)
    assert run(deploy.kubernetes_findings, no_deadline) == [CRON_BOUNDS]

    # concurrencyPolicy: Allow or omitted fails.
    allow_cron = dedent("""\
        apiVersion: batch/v1
        kind: CronJob
        metadata:
          name: storm-cron
        spec:
          schedule: "* * * * *"
          concurrencyPolicy: Allow
          successfulJobsHistoryLimit: 1
          failedJobsHistoryLimit: 1
          jobTemplate:
            spec:
              activeDeadlineSeconds: 60
    """)
    assert run(deploy.kubernetes_findings, allow_cron) == [CRON_BOUNDS]

    # Missing both history limits and ttlSecondsAfterFinished fails.
    no_reclaim = dedent("""\
        apiVersion: batch/v1
        kind: CronJob
        metadata:
          name: zombie-cron
        spec:
          schedule: "0 3 * * *"
          concurrencyPolicy: Forbid
          jobTemplate:
            spec:
              activeDeadlineSeconds: 300
    """)
    assert run(deploy.kubernetes_findings, no_reclaim) == [CRON_BOUNDS]

    # Pre-existing untouched CronJob is not retroactively flagged on an unrelated edit.
    assert run(deploy.kubernetes_findings, no_deadline + "# comment\n", no_deadline, {13}) == []


def test_hq713_product_standard_opt_out_ttl_unit_and_git(repo):
    # Legacy schema without [gates]/[opt_outs] (e.g. EpiowAI/epiow) passes cleanly.
    epiow_style = 'repository = "EpiowAI/epiow"\n[console]\nframework = ["solid-js"]\n'
    assert run(deploy.product_standard_findings, epiow_style) == []

    # Valid <=90d decaying opt-out passes cleanly.
    valid = dedent("""\
        schema_version = 1
        product = "luzzy"
        [gates]
        subscription_7path = "required"
        [gates.runtime]
        "web.cold_start" = "opt_out"
        [opt_outs."web.cold_start"]
        reason = "Pure SSR web app, not a Keel WASM runtime"
        reviewed_at = "2026-11-29"
        expires_at = "2027-02-27"
    """)
    assert run(deploy.product_standard_findings, valid) == []

    # Missing [opt_outs.*] block fails.
    missing_block = dedent("""\
        schema_version = 1
        [gates]
        subscription_7path = "opt_out"
    """)
    assert run(deploy.product_standard_findings, missing_block) == [OPT_OUT_TTL]

    # Eternal opt-out (missing expires_at) fails.
    eternal = dedent("""\
        schema_version = 1
        [gates]
        subscription_7path = "opt_out"
        [opt_outs.subscription_7path]
        reason = "Single one-off pack"
    """)
    assert run(deploy.product_standard_findings, eternal) == [OPT_OUT_TTL]

    # >90d opt-out fails.
    too_long = dedent("""\
        schema_version = 1
        [gates]
        subscription_7path = "opt_out"
        [opt_outs.subscription_7path]
        reason = "Single one-off pack"
        reviewed_at = "2026-11-29"
        expires_at = "2027-06-01"
    """)
    assert run(deploy.product_standard_findings, too_long) == [OPT_OUT_TTL]

    # End-to-end Git diff: deletion-only removal of expires_at is caught cleanly.
    base = repo.commit({'product-standard.toml': valid})
    deleted_ttl = valid.replace('expires_at = "2027-02-27"\n', '')
    head = repo.commit({'product-standard.toml': deleted_ttl})
    status, stdout = repo.check(base, head)
    assert status == 1 and OPT_OUT_TTL in stdout, stdout
    # Unrelated edit to valid manifest passes cleanly.
    head_ok = repo.commit({'product-standard.toml': valid + '# refreshed\n'})
    assert repo.check(base, head_ok)[0] == 0

    # HQ #965 G0.8 [commercial] validation (zero opt-outs required).
    comm_ok = dedent("""\
        schema_version = 1
        [gates]
        autonomous_commercial_os = "required"
        [commercial]
        growth_level = 1
        holdout_pct_min = 5
    """)
    assert run(deploy.product_standard_findings, comm_ok) == []

    # growth_level >= 1 with holdout_pct_min < 5 fails.
    comm_low_holdout = comm_ok.replace('holdout_pct_min = 5', 'holdout_pct_min = 2')
    assert run(deploy.product_standard_findings, comm_low_holdout) == [OPT_OUT_TTL]

    # autonomous_commercial_os opt_out enforces <=30d bridge unless not_applicable = true.
    comm_opt_60d = dedent("""\
        schema_version = 1
        [gates]
        autonomous_commercial_os = "opt_out"
        [opt_outs.autonomous_commercial_os]
        reason = "Pre-launch staging bridge"
        reviewed_at = "2026-12-07"
        expires_at = "2027-02-05"
    """)
    assert run(deploy.product_standard_findings, comm_opt_60d) == [OPT_OUT_TTL]

    comm_opt_30d = comm_opt_60d.replace('2027-02-05', '2027-01-06')
    assert run(deploy.product_standard_findings, comm_opt_30d) == []

    comm_opt_na = dedent("""\
        schema_version = 1
        [gates]
        autonomous_commercial_os = "opt_out"
        [opt_outs.autonomous_commercial_os]
        reason = "Internal non-revenue infrastructure service"
        not_applicable = true
    """)
    assert run(deploy.product_standard_findings, comm_opt_na) == []
