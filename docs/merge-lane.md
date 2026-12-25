# Merge-lane routing (R8)

Private Linux jobs use `sylphx-linux-small`, `-standard`, `-large` or
`-xlarge` except on `merge_group`, where all four resolve to the one
`sylphx-linux-merge` queue lane. Replace control with small, large-main
with large and 2xlarge with xlarge. Keep hardware requirements, including
KVM and macOS, distinct. Do not select priority with labels or action inputs.
Public jobs must preserve their hosted/fork policy.

Neither lint nor fleet audit proves listener readiness. Before releasing,
require registered serving capacity, migrate all pinned and floating callers
(including required workflow refs and removed selector outputs), and drain
queued, running and rerunnable old revisions before removing old capacity.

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
