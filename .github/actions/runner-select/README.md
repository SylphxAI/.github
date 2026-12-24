# `runner-select`

Call `runner-select@main` once in `plan`. Use `runs-on: ${{ needs.plan.outputs.runner-control }}`
for control jobs that require a successful plan, and the selected size for builds.
Don't hard-code build `-merge` labels (`no-hardcoded-merge-runner` in
`stack-conformance`) or route by PR labels such as `priority:p0`.

Bootstrap `plan` and the [`if: always()` verdict](../../../docs/ci-ok.md) with the
same `runs-on` expression from the [standard CI template](../../../workflow-templates/standard-ci.yml).
The plan cannot use its own outputs, and the verdict must run even when a failed
or skipped plan produces no outputs:

```yaml
jobs:
  plan:
    runs-on: >-
      ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' ||
          (github.event_name == 'merge_group' || ((github.event_name == 'push' || github.event_name == 'workflow_dispatch') && github.ref == 'refs/heads/main' && github.ref_protected)) &&
          (github.repository_owner == 'SylphxAI' || github.repository_owner == 'Cubeage' || github.repository_owner == 'EpiowAI' || github.repository_owner == 'OzyrixLtd') &&
          'sylphx-linux-control-merge' || 'sylphx-linux-control' }}
    outputs:
      runner-control: ${{ steps.runners.outputs.control }}
      runner-standard: ${{ steps.runners.outputs.standard }}
      runner-large: ${{ steps.runners.outputs.large }}
    steps:
      - id: runners
        uses: SylphxAI/.github/.github/actions/runner-select@main

  test:
    needs: plan
    runs-on: ${{ needs.plan.outputs.runner-standard }}
```

For workflows confined to private repositories in the four served organizations,
the equivalent bootstrap and `always()` verdict selector is:

```yaml
runs-on: ${{ (github.event_name == 'merge_group' || ((github.event_name == 'push' || github.event_name == 'workflow_dispatch') && github.ref == 'refs/heads/main' && github.ref_protected)) && 'sylphx-linux-control-merge' || 'sylphx-linux-control' }}
```

Use `steps.runners.outputs.runner-2xlarge` for the 2xlarge scalar: GitHub expression properties cannot start with a digit. The JSON map still keys this size as `2xlarge`.

## Labels and priority

Only explicit `public` visibility selects `ubuntu-latest` for every runner.
Private, internal, missing and unknown visibility stay self-hosted:

- **Control:** `sylphx-linux-control-merge` is [served](../../../policy/merge-runner-labels.json)
  for `SylphxAI`, `Cubeage`, `EpiowAI` and `OzyrixLtd` on `merge_group` (no ref
  check), or on `push` or `workflow_dispatch` to protected `refs/heads/main`
  (`ref-protected: true`). All other cases, including unknown or unserved
  owners, use `sylphx-linux-control`.
- **Builds:** On `merge_group`, each size uses its own `-merge` label only if
  listed for the owner in the capacity policy. On protected-main `push` or
  `workflow_dispatch`, only `large` switches to `sylphx-linux-large-main`
  for the four organizations above. Otherwise sizes keep `sylphx-linux-<size>`.

The independent `priority` output is true for `merge_group`, `push`, `release`
and `workflow_dispatch`. It does not select a runner.
