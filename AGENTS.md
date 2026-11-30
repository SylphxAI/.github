# SylphxAI/.github

Organization-level GitHub configuration: community health files, the profile,
templates, brand references, reusable workflows, and shared actions used by
more than one repository. [PROJECT.md](PROJECT.md) states the boundary.
See [the seven architecture classes](docs/stack-conformance.md#architecture-classes-c1c7)
for the checks implemented here. Group architecture policy lives in Org OS
Knowledge: `org:governance/agents-full`.

- Enterprise `.github` actions and reusable workflows may track `@main`. Other
  remote actions and workflows require full commit SHAs. Shared SHA pins must
  be reachable from `main`; `# main` tells Renovate to update them.
- Keep secrets, tokens, and `.env` files out of the repository.
- Test with `python -m pytest`, narrowest target first.

## Landing and the desk

- Work in your own worktree under `/scratch/wt/`, never in a shared clone; no
  `git stash`, no `--no-verify`. The desk is IO-bound, so run only the narrowest
  test locally and leave full runs to CI.
- Routine changes land through the merge queue on green deterministic CI, without
  a manual diff-review gate. Arm with
  `gh pr merge --auto --squash --match-head-commit <sha> <N>` and read back
  `isInMergeQueue`. Keep `OrganizationAdmin` break-glass (`always`) in GitHub
  rulesets for incident and governance recovery, not routine merges. See the
  [merge-queue runbook](https://github.com/SylphxAI/sylphx/blob/main/docs/runbooks/merge-queue.md).
- Before removing or renaming a shared action or workflow, check callers across
  all four organizations: `gh search code "<name>" --owner SylphxAI --owner
  Cubeage --owner EpiowAI --owner OzyrixLtd`.
