# Workflow pin check

Remote actions and reusable workflows require a full commit SHA, except the four
enterprise `.github` sources listed in [shared-action pin provenance](action-pin-drift-check.md),
which can also use `@main`. Pinning the head of that repository's *unmerged* pull request
works while the branch lives. When the pull request is squash-merged and its branch deleted, the
commit is unreachable, and the next `merge_group` run fails at startup with no job and no annotation
(the case that stopped a title's merge queue on a pin to a studio pull request head).

`workflow-pin-check` fails the pull request that adds such a pin, while it is still open. It also
rejects a main-branch commit that lacks the referenced action or reusable workflow. Main ancestry
alone does not prove the target existed when that commit was made.

## What it decides

For every `uses: owner/repo[/path]@<40-hex>` in `.github/workflows/` and `.github/actions/`, where
`owner` is one of our organizations (the `orgs` of `policy/optimistic-merge.json`, or the `owners`
input), it captures the repository's default-branch commit, compares that immutable anchor with the
pin, and reads the pinned commit's complete Git tree:

| Compare says | Result |
| --- | --- |
| `identical`, `behind`, with the exact target present | pass |
| `ahead`, `diverged` (the pin is on a branch or pull request, not the default branch) | fail |
| unknown commit (404), repository or token unreadable | fail |
| action directory has neither `action.yml` nor `action.yaml` | fail |
| reusable workflow's exact `.github/workflows/*.yml` or `*.yaml` file is absent | fail |
| truncated or unreadable target tree | fail |

Only regular files count as targets; a symlink or submodule does not provide action metadata.
Each repository's anchor and each distinct commit's proof are read once per run, even when several
files reference different actions at that commit. The source reader and target resolution are shared
with the installed stack-conformance guard.

For enterprise `.github` sources, both entrypoints also inspect the referenced action or workflow's shared
dependencies at their pinned commits. A valid parent workflow cannot conceal a missing action or
off-main pin in an older source revision. Failures name the caller's file and line, the failing source
file and line, and the dependency chain. Nested source references retain the source repository's
version-comment exemption.

Local reusable workflows and `$/` self-repository actions are read at the running source commit.
Ordinary `./` actions resolve in the caller's checked-out workspace and are not read from the remote
source. This follows [GitHub's workflow syntax](https://docs.github.com/en/actions/reference/workflow-syntax-for-github-actions)
(read 2026-10-30). Immutable source blobs are cached, and repeated dependencies are inspected once per
root reference.

A failure prints the file and line. Third-party SHA **format** is checked; remote
ancestry is checked for our repositories. Local `./` calls have no remote ref.

## Using it

`stack-conformance` checks reference format only, offline. Use this checker when
remote ancestry and exact target proof are needed. Set `shared-only: 'true'` to
limit remote reads to the four enterprise `.github` sources, while still requiring
SHA format for other remote references. The token needs read access to each
referenced shared repository. This mode ignores the `owners` input.

Copy `workflow-templates/shared-pin-check.yml` for that mode and require the job
on both pull requests and merge groups. No SHA substitution is needed.

The equivalent local invocation is:

```
python3 scripts/workflow_pin_check.py check --shared-only --dir REPO
```

For a standalone installation, copy `workflow-templates/workflow-pin-check.yml` to the repository's `.github/workflows/` and add the `workflow-pin-check` job
to the required checks. The token must read every repository the workflows pin (the reader App the
repin and web-smoke workflows already use). It runs on our own runners only.

## Fleet sweep

```
python3 scripts/workflow_pin_check.py audit --org SylphxAI --org Cubeage --json report.json
```

reads every non-archived repository's workflows and nested composite actions (hands-off repositories of the policy are skipped) and
lists each offender by repository, file and line. It is read-only, and exits 1 on any offender.

## Tests

`tests/test_workflow_pin_check.py` runs on a fake GitHub: an off-default pin and a missing action on
main fail with file and line; a valid action or exact reusable workflow on main passes; an unknown
commit or truncated tree fails; the default branch name is read rather than assumed; and each distinct
commit's proof is read once.
`tests/test_shared_pin_action.py` runs the actual installed action shell in shared-only mode with a
read-only GitHub fixture, including malformed refs, missing comments, incomplete acquisition,
direct and nested violations, a clean YAML target, and an unrelated private reference.
