"""Repository-only policy test scheduler and attempt-bound verdict."""

import copy
import unittest
from unittest.mock import patch

from scripts import project_unit as unit


class ProjectUnitTests(unittest.TestCase):
    def test_partition_covers_nested_discovery_and_reserves_native_consumers(self):
        discovery = unittest.TestSuite()
        for name in ('test_ci_test_runners', 'test_run_store', 'test_future_module'):
            case = type('Tests', (unittest.TestCase,), {
                '__module__': name, **{f'test_{i}': lambda self: None for i in range(10)}})
            discovery.addTest(unittest.defaultTestLoader.loadTestsFromTestCase(case))
        with patch.dict(unit.sys.modules, test_run_store=object()):
            plan = unit.partition(discovery)
        assigned = {job: [case.id() for suite in suites for case in unit.cases(suite)]
                    for job, suites in plan.items()}
        self.assertCountEqual([case.id() for case in unit.cases(discovery)],
                              [case for tests in assigned.values() for case in tests])
        for job, tests in assigned.items():
            self.assertTrue(any(t.startswith('test_run_store.') for t in tests))
            self.assertEqual(sum(t.startswith('test_ci_test_runners.') for t in tests),
                             10 if job == 'tests' else 0)

    def test_subtest_failure_and_new_skip_fail_the_worker(self):
        class Fixture(unittest.TestCase):
            def test_bad(self):
                with self.subTest(case=1):
                    self.fail('fixture failure')

            def test_missing_tool(self):
                self.skipTest('unexpected')

        for method in ('test_bad', 'test_missing_tool'):
            fixture = Fixture(method)
            with patch.object(unit, 'work', [unittest.TestSuite([fixture])]):
                started, finished, ok, _, _ = unit.run(0)
            self.assertEqual(started, [fixture.id()])
            self.assertEqual(finished, started)
            self.assertFalse(ok)

    @patch.dict(unit.os.environ, GITHUB_RUN_ID='102', GITHUB_RUN_ATTEMPT='2')
    @patch.object(unit, 'collect', return_value=({}, 'c' * 64, 1))
    def test_failed_missing_swapped_stale_and_divergent_receipts_are_red(self, _collect):
        needs = {job: {'result': 'success', 'outputs': {'unit': unit.prefix(job) + 'c' * 64}}
                 for job in unit.JOBS}
        unit.verify(needs)
        unanimous = copy.deepcopy(needs)
        for job in unit.JOBS:
            unanimous[job]['outputs']['unit'] = unit.prefix(job) + 'a' * 64
        with self.assertRaises(SystemExit):
            unit.verify(unanimous)
        for job in unit.JOBS:
            with self.subTest(job=job):
                partial = copy.deepcopy(needs)
                partial.pop(job)
                with self.assertRaises(SystemExit):
                    unit.verify(partial)
                failed = copy.deepcopy(needs)
                failed[job]['result'] = 'failure'
                with self.assertRaises(SystemExit):
                    unit.verify(failed)
                receipt = needs[job]['outputs']['unit']
                for invalid in ('', 'another' + receipt, receipt[:-1], receipt[:-1] + 'a',
                                receipt.replace(':102:', ':101:'), receipt.replace(':2:', ':1:'),
                                unit.prefix(job).rsplit(':', 2)[0] + ':old:' + 'c' * 64):
                    broken = copy.deepcopy(needs)
                    broken[job]['outputs']['unit'] = invalid
                    with self.assertRaises(SystemExit):
                        unit.verify(broken)
