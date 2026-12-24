# Merge-lane routing (R8)

Workflow-lint accepts canonical build labels (`sylphx-linux-small`,
`-standard`, `-large`, `-xlarge`, `-2xlarge`) regardless of trigger. It rejects
reachable legacy build aliases with a `-merge` suffix. Keep the same size
when migrating. `sylphx-linux-control-merge` is a [control runner](../.github/actions/runner-select/README.md#labels-and-priority),
not a retired build alias. Hosted and internal poller routes are unchanged.

The fleet audit applies the same label rule to merge-group routes. Neither
check provisions capacity, proves that a label is serving, or authorizes
removing a runner scale set.

## Shared evaluation

[`scripts/merge_lane.py`](../scripts/merge_lane.py) follows local reusable
workflows, caller conditions, inputs/defaults, and matrix dimensions. It
resolves selector branches for each event and treats unknown job conditions as
runnable. Job conditions can exclude an event; step conditions cannot. An
unresolved runner selector remains blocking even in workflow-lint `report-only`
mode; retired build `-merge` aliases warn (exit 0) under `report-only` and fail
(exit 1) under `enforce`.

## Exclusions and boundaries

Workflow-lint excludes repositories with confirmed delivered-customer status as
well as hands-off, frozen-legacy and paused repositories. Exclusions are not
counted as coverage. [policy/merge-lane-scope.json](../policy/merge-lane-scope.json)
records paused or stopped repositories. A complete, unexpired
`static-runner-policy` entry waives R8 specifically; `no-build` and
`suite-is-gate` audit entries do not. If the delivery property cannot be
read, workflow-lint skips routing checks to protect customer repositories.
That skip is not proof of coverage.

Workflow-lint follows local reusable workflows. External reusable providers
must check their own routing; linting a caller does not establish coverage of
unavailable private sources.

## Tests

```sh
python3 -m unittest discover -s tests -p 'test_merge_lane*.py'
python3 -m unittest discover -s tests -p test_workflow_contract.py
python3 -m unittest discover -s tests -p test_audit_optimistic_merge.py
```

Tests cover routing regressions, canonical size labels, retired aliases, visibility,
event-dependent and fallback branches, local reusable calls, expression
semantics, wildcard PR label filters and unresolved selectors.
