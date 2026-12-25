# Reuse an exact-tree PR check in the merge queue

Use `SylphxAI/.github/.github/actions/tree-verified-check@main` before expensive,
**tree-only** checks. A miss (including API errors) runs normal CI. Keep the
required aggregate job and any checks that depend on history, the event, PR
metadata, or external state running normally.

```yaml
permissions:
  contents: read
  pull-requests: read
  checks: read

jobs:
  tests:
    runs-on: ${{ github.event.repository.visibility == 'public' && 'ubuntu-latest' || github.event_name == 'merge_group' && 'sylphx-linux-merge' || 'sylphx-linux-standard' }}
    steps:
      - id: tree
        uses: SylphxAI/.github/.github/actions/tree-verified-check@main
        with:
          check-name: ci-ok
          max-age-minutes: '120'
      # Give checkout/setup steps needed only by this suite the same condition.
      - if: steps.tree.outputs.short-circuit != 'true'
        run: ./ci/test
```

The workflow must run on `pull_request` and `merge_group: {types: [checks_requested]}`.
Provide the repository's normal checkout and setup before running its test
script; the proof step itself needs only Bash, Python 3.9+, and GitHub.com API
access. For job-level conditions, export the step output from a small job and
check it through `needs`. Skip work only on the literal `'true'`, including
when a job output is missing.

## What counts as proof

- The native queue ref locates an open PR targeting the event's base. The event
  head matches the workflow head. The queue commit is either a direct child of
  the base (squash or single-commit rebase) or a merge with the base and PR head
  as its two parents. A stacked or unrecognized parent shape takes full CI.
- GitHub reports identical tree SHAs for the queue commit and PR head. The
  PR still points at the checked head, and the base branch still points at the
  event's base when verification completes.
- On the **PR head SHA**, the configured app owns a completed successful check
  with the exact configured name. Its completion is recent and not in the
  future. An in-progress run or a newer failure prevents reuse. The action
  reads all matching check runs (up to 500) and refuses incomplete or changing
  evidence.

**Caller trust requirement:** The check must certify that the skipped suite ran
on the PR **head tree**, not on some other checkout. The GitHub Actions app ID
identifies GitHub Actions, not an individual workflow or the code it checked
out. Use the default app only where repository rules ensure untrusted changes
cannot manufacture the configured successful verdict, or configure a separate
trusted check-producing App. If you cannot make that guarantee, leave full CI
on. For native PR merge-checkout or workflow-provenance verification, use
`ci-range` merge-group mode instead.

The four inputs are `check-name` (`ci-ok`), `app-id` (`15368`), `max-age-minutes`
(`120`), and `token` (the workflow's GitHub token by default). On success the
outputs are `short-circuit=true`, `matched-commit` (the PR head SHA), `tree-sha`,
and `reason=tree_verified`. On a miss the first output is `false`, both SHA
outputs are empty, and `reason` explains why (for example `non_merge_group`,
`base_changed`, `tree_mismatch`, or `api_unavailable`).
