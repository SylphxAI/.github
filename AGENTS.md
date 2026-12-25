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

## Agent-native skill routing

Canonical contract: [docs/standards/agent-native-standards.md](docs/standards/agent-native-standards.md)
([policy/agent-native-standards.json](policy/agent-native-standards.json)),
paired with the [90/10 verification ratchet](docs/standards/ci-5-gate-standard.md).

- **`agent-native-velocity`**: parallel disjoint fan-out, speculative N-way
  tournaments, zero passive queue waiting, same-commit removal.
- **`agent-native-verification`**: 5-layer pyramid (L1–L5), 90/10 anti-bloat
  law, ephemeral `JiTTests`, mutation adequacy, `<3 min` CAS merge path + async
  deep-verification fleet, zero mock-testing-mock, fail-closed CI.
- **`agent-native-immune-system`**: 5 sacred public surface budgets (env vars,
  public API/MCP routes, config/SDK contracts, core DB entities, dependency
  DAG), 10 adversarial lenses, `F1–F12`/`P1–P5` cures, 4-gate damper, `(X, Y)`
  counter-metrics.
- **`frontier-transcendence`**: live 6-channel scan, breakthrough vs ceiling,
  absorb/subtract/transcend, irreversible spine, head-to-head vertical slice.

## Landing and the desk

- Work in your own worktree under `/scratch/wt/`, never in a shared clone; no
  `git stash`, no `--no-verify`. The desk is IO-bound, so run only the narrowest
  test locally and leave full runs to CI.
- Follow the [fleet delivery policy](docs/build-once-ci-policy.md). Open a PR
  for every change, including docs. Wait for green `ci-ok` on its current head,
  then call GraphQL `enqueuePullRequest` with `expectedHeadOid` set to that SHA.
  The merge queue requires `ci-ok` again on `merge_group` and squash-merges
  with zero required approvals. Never push to `main` or bypass the queue.
  Verify the merged commit and changed files on `main` before closing the task.
- Before removing or renaming a shared action or workflow, check callers across
  all four organizations: `gh search code "<name>" --owner SylphxAI --owner
  Cubeage --owner EpiowAI --owner OzyrixLtd`.
