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

Private and internal repositories get bare `sylphx-linux-*` labels of the
requested size. Public repositories get `ubuntu-latest`. The `priority`
output still reflects the triggering event, but does not change the label.
The old `repository-owner` input is retained for existing calls and has no
routing effect. Workflow-lint resolves local and enterprise `@main` calls
without executing workflow code.
