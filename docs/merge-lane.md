# Merge-lane routing (R8)

Workflow-lint accepts canonical build labels (`sylphx-linux-small`,
`-standard`, `-large`, `-xlarge`, `-2xlarge`) regardless of trigger. It rejects
reachable legacy build aliases with a `-merge` suffix. Keep the same size
when migrating. Hosted, control and internal poller routes are unchanged.

The fleet audit still uses the previous separate-lane policy described below
until its migration. Workflows using `runner-select` must migrate its emitted
labels (or use canonical labels directly) before retiring the legacy routes.

## Shared evaluation and legacy fleet audit

The shared parser follows local reusable workflows with caller conditions,
inputs/defaults, and matrix dimensions/include/exclude. It evaluates known
merge-event and visibility branches; unknown conditions remain runnable.
Both block and flow YAML work. Job conditions can exclude merge groups; step
conditions cannot exclude the job's runner allocation. In the legacy audit, a fallback to a plain
pool still fails even when another branch names a merge pool. The selected
merge twin must keep the original size class.

[`policy/merge-runner-labels.json`](../policy/merge-runner-labels.json) records
the per-organization serving contract and its immutable upstream source.
Only a served twin is required. A plain class with no served twin passes with
a notice, while selecting an unserved twin fails. Routing never provisions a
scale set, changes its quota or silently downsizes a build.

The fleet audit and workflow-lint share
[`scripts/merge_lane.py`](../scripts/merge_lane.py). R8 remains blocking in
workflow-lint's `report-only` mode; that mode only softens legacy timeout and
failure-propagation findings.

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

This rule checks merge-group allocation. It does not classify arbitrary shell
commands as deployment jobs or provision shipping capacity. Shipping workflow
routing must also preserve the same-size serving contract: use a static merge
pool only when the job truly cannot run on `pull_request`; otherwise use an
event-appropriate selector.

## Tests

```sh
python3 -m unittest discover -s tests -p 'test_merge_lane*.py'
python3 -m unittest discover -s tests -p test_workflow_contract.py
python3 -m unittest discover -s tests -p test_audit_optimistic_merge.py
```

Tests cover routing regressions, per-organization runner availability, visibility,
wrong event or size, fallback branches, local reusable calls, expression
semantics, wildcard PR label filters and unresolved selectors.
