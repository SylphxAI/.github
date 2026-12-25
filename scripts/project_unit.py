"""Run the repository's unittest discovery across existing Project control jobs.

Each Linux runner discovers *all* cases. Keep module/class fixtures together;
only split known slow modules with independent per-test fixtures. Fork after
collection to keep unittest's actual objects, imports, ordering and semantics.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import io
import json
import multiprocessing
import os
import subprocess
import sys
import unittest

JOBS = ('stack', 'tests', 'ci-range-consumer', 'project-control')
# Keep native consumers with their setup. Spread the longest modules and
# start them early; hints affect scheduling only, never discovery/selection.
EARLY = {
    'test_stack_conformance': 'stack',
    'test_stack_conformance_action': 'project-control',
    'test_run_store_retention': 'tests',
    'test_tenant_reads': 'tests',
    'test_reusable_runner_spend': 'project-control',
    'test_ci_range_reuse': 'ci-range-consumer',
    'test_rust_sccache_backend': 'ci-range-consumer',
    'test_run_store_capacity': 'project-control',
    'test_web_smoke': 'project-control',
    'test_git_relay': 'stack',
    'test_red_main_window': 'stack',
    'test_secret_scan': 'ci-range-consumer',
    'test_red_main_unavailable': 'project-control',
    'test_architecture_conformance': 'ci-range-consumer',
    'test_platform_ratchets': 'project-control',
    'test_release_download': 'tests',
    'test_ci_test_runners': 'tests',
    'test_layer_repin': 'tests',
    'test_keel_repin': 'ci-range-consumer',
    'test_publish_npm_cwd': 'tests',
}
INDEPENDENT = {
    'test_run_store', 'test_red_main_broker', 'test_ci_range',
    'test_staged_retirement', 'test_project_portability_gate', 'test_rule_adoption',
    'test_rust_portability_adoption', 'test_released_checker_adoption',
}
# Long network deadline fixtures first. No stored results or timings.
LONG = (
    'test_manifest_commit_failure_is_never_success',
    'test_anchor_deletion_keeps_binding_and_visible_finding_until_all_inputs_are_gone',
    'test_published_model_checkers_allow_only_new_cache_rule_adoption',
    'test_raw_byte_and_c_token_envelopes_migrate_exact_old_quoted_body',
    'test_anchor_deletion_with_change_or_addition_cannot_be_adopted_or_manually_unbound',
    'test_manifest_race_requires_the_existing_graph_to_be_readable',
    'test_unavailable_part_is_not_missing',
    'test_retained_retry_and_root_race_keep_original_bytes_and_deadline',
    'test_put_part_survives_silent_commit_after_continue',
    'test_large_repeats_replace_dev_and_preserve_protected_root',
    'test_global_configuration_keeps_unavailable_base_fail_closed',
    'test_lane_exclusions_through_entrypoint',
    'test_push_with_an_unreadable_forge_runs_every_lane',
    'test_joint_propagation_stages_complete_or_report_failure_inside_caller_budget',
    'test_broker_exchange_retries_only_key_not_yet_propagated_within_margin',
)


# Existing optional fixtures in the hosted job. An available dependency still
# runs its tests; an unexpected skip (including a native runner) is a failure.
OPTIONAL = {
    'test_ci_composites.CompositeTests.test_top_level_projection_passes_actionlint_when_available':
        'actionlint not installed',
    'test_native_bridge_contract.ReleasedArtifactTests.test_witnessed_restore_regression_against_published_bytes':
        'set published android.tgz for real artifact acceptance',
    **{'test_web_smoke.' + case: 'needs the brotli module' for case in (
        'ServedQ11.test_a_copy_that_does_not_decode_to_the_module_fails',
        'ServedQ11.test_a_q11_copy_passes',
        'ServedQ11.test_a_weaker_copy_fails_over_the_bound',
        'ServedQ11.test_assets_and_a_pack_without_wasm_are_left_alone',
        'ServedQ11.test_no_copy_is_a_note_unless_precompressed_is_required',
        'ServedQ11InTheRun.test_a_black_boot_fails_and_says_which_check',
        'ServedQ11InTheRun.test_a_directory_without_a_page_is_refused',
        'ServedQ11InTheRun.test_a_hung_check_fails_instead_of_hanging',
        'ServedQ11InTheRun.test_a_precompressed_q11_title_passes_and_the_row_is_in_the_summary',
        'ServedQ11InTheRun.test_a_title_that_boots_passes_and_both_checks_ran',
        'ServedQ11InTheRun.test_an_on_the_fly_title_fails_when_precompressed_is_required',
        'ServedQ11InTheRun.test_delayed_boot_is_functional_premerge_but_fails_exact_postmerge_budget',
        'ServedQ11InTheRun.test_keel_scripts_older_than_the_standard_are_refused_not_skipped',
        'ServedQ11InTheRun.test_pack_base_is_used_by_host_and_both_browsers',
        'ServedQ11InTheRun.test_premerge_still_rejects_blank_frames_and_panics',
        'ServedQ11InTheRun.test_slow_3g_off_runs_only_the_boot_check',
        'ServedQ11InTheRun.test_the_default_does_not_fail_a_pack_with_no_copy',
        'ServedQ11InTheRun.test_the_server_is_stopped_afterwards',
    )},
}


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def priority(suite):
    first = next(cases(suite))
    method = getattr(first, '_testMethodName', None)
    if method in LONG:
        return LONG.index(method)
    module = type(first).__module__
    return len(LONG) + (0 if module in EARLY else 1 if module in INDEPENDENT else 2)


def independent(test):
    cls = type(test)
    return (cls.__module__ in INDEPENDENT
            and getattr(cls.setUpClass, '__func__', None) is unittest.TestCase.setUpClass.__func__
            and getattr(cls.tearDownClass, '__func__', None) is unittest.TestCase.tearDownClass.__func__
            and not any(hasattr(sys.modules[cls.__module__], f) for f in ('setUpModule', 'tearDownModule')))


def partition(discovery):
    plan = {job: [] for job in JOBS}
    singles = []
    for suite in discovery:
        first = next(cases(suite), None)
        if first is None:
            continue
        module = type(first).__module__
        if module in INDEPENDENT and all(map(independent, cases(suite))):
            singles.extend(unittest.TestSuite([test]) for test in cases(suite))
        else:
            bucket = int(hashlib.sha256(module.encode()).hexdigest(), 16) % len(JOBS)
            plan[EARLY.get(module, JOBS[bucket])].append(suite)
    for i, unit in enumerate(sorted(singles, key=priority)):
        plan[JOBS[i % len(JOBS)]].append(unit)
    return plan


class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = []
        self.finished = []

    def startTest(self, test):
        self.started.append(test.id())
        super().startTest(test)

    def stopTest(self, test):
        self.finished.append(test.id())
        super().stopTest(test)


# Inherited read-only input. Never pickle/reload tests by name.
work = []


def run(index):
    suite = work[index]
    log = io.StringIO()
    result = unittest.TextTestRunner(stream=log, resultclass=Result).run(suite)
    skips = [(t.id(), reason) for t, reason in result.skipped]
    ok = result.wasSuccessful() and all(case in OPTIONAL and OPTIONAL[case] == reason for case, reason in skips)
    return result.started, result.finished, ok, skips, log.getvalue()


def collect():
    loader = unittest.TestLoader()
    discovery = loader.discover('tests')
    if loader.errors:
        raise RuntimeError('\n'.join(loader.errors))
    plan = partition(discovery)
    manifest = {name: [[t.id() for t in cases(s)] for s in suites]
                for name, suites in plan.items()}
    all_ids = [t.id() for t in cases(discovery)]
    if not all(manifest.values()) or sorted(all_ids) != sorted(
            case for groups in manifest.values() for group in groups for case in group):
        raise RuntimeError('incomplete partition')
    digest = hashlib.sha256(json.dumps(manifest).encode()).hexdigest()
    return plan, digest, len(all_ids)


def execute(job):
    plan, digest, total = collect()
    work[:] = sorted(plan[job], key=priority)
    failed = False
    count = 0
    with ProcessPoolExecutor(max_workers=8, mp_context=multiprocessing.get_context('fork')) as pool:
        for suite, (started, finished, ok, skips, log) in zip(work, pool.map(run, range(len(work))), strict=True):
            expected = [t.id() for t in cases(suite)]
            for case, reason in skips:
                print(f'SKIP {case}: {reason}')
            if not ok or started != expected or finished != expected:
                print(f'Failed or incomplete: {expected}\n{log}', file=sys.stderr)
                failed = True
            count += len(finished)
    print(f'{job}: {count} of {total} tests; plan {digest}')
    if failed:
        raise SystemExit(1)
    return digest


def prefix(job):
    return ':'.join([job, os.environ['GITHUB_RUN_ID'], os.environ['GITHUB_RUN_ATTEMPT'],
                     subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(), ''])


def verify(needs):
    # Consensus alone does not bind four matching receipts to the actual suite.
    _, expected, _ = collect()
    for job in JOBS:
        entry = needs.get(job, {})
        if entry.get('result') != 'success' or entry.get('outputs', {}).get('unit') != prefix(job) + expected:
            raise SystemExit(f'Invalid unit receipt for {job}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('job', choices=(*JOBS, 'verify'))
    job = parser.parse_args().job
    if job == 'verify':
        verify(json.loads(os.environ['NEEDS']))
    else:
        digest = execute(job)
        if 'GITHUB_OUTPUT' in os.environ:
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                print('unit=' + prefix(job) + digest, file=output)
