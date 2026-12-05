# `runner-select`

Centralized priority-runner selector for transitional GitHub Actions workflows (`DM #712`).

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

## Priority Policy (Single SSOT)
- Priority dispatch (`-merge` when provisioned for the calling org in `policy/merge-runner-labels.json`) activates automatically for `merge_group`, `push`, `release`, `workflow_dispatch`, and pull requests carrying `priority:p0`, `priority:revenue`, `ci:priority`, `sev0`, or `sev-0`.
- Public repositories automatically resolve to `ubuntu-latest`.
- `scripts/merge_lane.py` statically evaluates `${{ needs.<plan>.outputs.<key> }}` wired to `runner-select@*`, preserving full R8 merge-lane and `no-pr-xlarge-gate` verification.
