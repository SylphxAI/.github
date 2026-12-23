# `runner-select`

Canonical build runner selector for GitHub Actions.

Product repositories must not hand-code `-merge` runner labels or copy-paste `priority:p0` ternaries across workflow files (enforced at 0s by `no-hardcoded-merge-runner` in `stack-conformance`). Instead, call `runner-select@main` once inside a lightweight `sylphx-linux-control` `plan` job and pass the resolved outputs to downstream jobs:

```yaml
jobs:
  plan:
    runs-on: sylphx-linux-control
    outputs:
      runner-standard: ${{ steps.runners.outputs.standard }}
      runner-large: ${{ steps.runners.outputs.large }}
    steps:
      - id: runners
        uses: SylphxAI/.github/.github/actions/runner-select@main

  test:
    needs: plan
    runs-on: ${{ needs.plan.outputs.runner-standard }}
```

Use `steps.runners.outputs.runner-2xlarge` for the 2xlarge scalar: GitHub expression properties cannot start with a digit. The JSON map still keys this size as `2xlarge`.

## Labels and priority

Public repositories get `ubuntu-latest`. Private and internal repositories
use bare `sylphx-linux-*` labels except:
- on `merge_group`, when each size uses its dedicated `-merge` label if listed
  for `repository-owner` in [the capacity policy](../../../policy/merge-runner-labels.json);
- on `push` or `workflow_dispatch` against protected `refs/heads/main`
  (`ref-protected: true`), when `large` uses `sylphx-linux-large-main` for
  served organizations (`SylphxAI`, `EpiowAI`, `OzyrixLtd`, `Cubeage`).

Unknown owners, unprotected refs, and unserved sizes keep the bare label. The
control runner never switches. The independent `priority` output is true for
`merge_group`, `push`, `release` and `workflow_dispatch`.
