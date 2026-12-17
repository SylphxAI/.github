# Keel pin check

The Keel consumer guide says a title pins a weekly tag, never a moving main and never an arbitrary
commit. The `keel-pin-check` action enforces that on every pull request, so a pin cannot drift off
Keel's trunk or split in two without somebody seeing it.

## What it reads

Every Keel revision the repository pins, at any depth (so `vendor/` is covered too):

| Where | What counts as a pin |
| --- | --- |
| `KEEL_PIN`, `keel-ref`, `deps/keel.rev` | the first line: a commit (7 to 40 hex) or a `keel-verified-*` / `keel-weekly-*` tag |
| `Cargo.toml` | `rev`, `tag` or `branch` on a `git = ".../SylphxAI/keel"` dependency (one line, or a `[dependencies.x]` table); a Keel git dependency with none of them follows Keel's default branch |
| `Cargo.lock` | the commit after `#` in a `git+https://github.com/SylphxAI/keel...` source |
| `.cargo/config.toml` | `[source."git+https://github.com/SylphxAI/keel?rev=..."]` tables |

`target/` and `node_modules/` are skipped. A repository with no Keel pin passes with a notice.

## What it decides

| Finding | Result |
| --- | --- |
| a pin is not reachable from Keel main (an arbitrary commit, a side branch, a typo), or is a tag Keel does not have | fail, naming the commit and the files |
| a pin follows a branch, or a Keel git dependency names no revision | fail |
| the files pin more than one Keel commit (a lockfile with two revs, `KEEL_PIN` and `Cargo.lock` apart) | fail, listing each commit and its files |
| a pinned commit is on Keel main but is not the commit of a `keel-verified-*` or `keel-weekly-*` tag | warning, naming the newest tag |

"On Keel main" is `git merge-base --is-ancestor <pin> main` against a clone the action fetches from
Keel: its `main` and its verified and weekly tags, **commits only** (`--filter=tree:0`, so no trees and
no blobs; a few megabytes). The fetch is deliberately not depth-limited: with a cut history git cannot
tell a pin older than the cut from one that is off main. A short commit is expanded in that clone, and
the "tagged" test is on the tag's own commit (an annotated tag is peeled), not on any commit that merely
sits in a tag's history, because the guide asks a title to pin the tag itself.

After a history rewrite, a published registry source may no longer be on main. Only for
registry provenance, the checker can fetch that exact commit from Keel and compare its
root tree ID with the single literal commit pinned in `KEEL_PIN` or `deps/keel.rev`.
If the literal commit is on main and the trees match, a notice names both commits and
the literal pin counts for uniqueness and tag checks. Missing commits, differing trees,
Git dependency refs and distinct commits already on main get no such exception.

## The ratchet

A failure only stands when the pull request **changes the set of Keel commits the repository pins**,
comparing the pull request's merge commit with its first parent (the base). On a `merge_group` run the
base is the first parent of the group's commit even when it has only one (a squash or rebase queue), so a
pin that `main` already carries does not turn the queue red. A pull request that leaves
the pin alone gets the same findings as warnings marked `[existing]`, so a title that already forks Keel
is not turned red by an unrelated change; the moment someone moves a pin, everything must be clean
(which also makes the pull request that repairs a fork pass). A push, a manual run (`base:` empty) or a
base that is not in the checkout judges every pin strictly. The starter passes `base: ''` on
`workflow_dispatch`, so a manual run is the full every-pin audit.

## Using it

Copy `workflow-templates/keel-pin-check.yml` to the title's `.github/workflows/`
and give it the read-only reader App
secrets the repin and web-smoke workflows already use. The checkout needs `fetch-depth: 2`. The job runs on
our runners only (the action refuses a GitHub-hosted one). Once a title's pin is clean, add the
`keel-pin-check` job to its required checks.

## Rolling it out

The ratchet keeps an existing fork green on pull requests, but a manual run, a push and the first pull
request that moves the pin judge every pin. So a rollout first audits each target's default branch with
every rule enforced, from any machine that can read the repositories and Keel:

```sh
python3 .github/actions/keel-pin-check/keel_pin_check.py audit \
  --keel-remote https://github.com/SylphxAI/keel --keel-dir /tmp/keel --work-dir /tmp/audit \
  https://github.com/Cubeage/<title> ...
```

Each repository is cloned at depth 1 without blobs over 2 MB (pin files are small) and gets one
`pass`, `FAIL` or `COULD NOT RUN` line with its findings; the exit status is the worst one (0, 1 or 2).
A repository that fails gets the pin fix in the same pull request that adds the check, or is skipped and
listed in the rollout's record with what it pins; never land the check alone onto a branch that fails it.

The Keel repin bot ([keel-repin.md](keel-repin.md)) only pins a `keel-verified-*` tag's commit, so its
pull requests pass; listing this workflow in its `ci-workflows` puts the check on them too.

When a check should gate the merge via `ci-ok`, call this file from `.github/workflows/ci.yml` (it declares `on: workflow_call`) and
list the calling job in `ci-ok`'s `needs:`. `ci-ok` needs
only `ci.yml`'s jobs, so while the check stands alone - or is called but not needed by `ci-ok` - a merge
group can pass before it reports. Where the check should not gate the merge, keep it standalone and
carry `# optimistic-merge: gate-external`.

## Tests

`tests/test_keel_pin_check.py` builds a Keel history and fixture titles in a temporary directory and fetches
the fixture exactly as the action fetches Keel, with no network: an off-main pin fails naming the commit, a
verified tag's commit passes, an untagged main commit passes with a warning, two revs in one `Cargo.lock`
fail, and the ratchet, each pin location, short hashes, tags, branches, the exit codes and the rollout audit
(a fork the ratchet only warns about fails it) each have a case.
Run them with `python -m unittest discover -s tests`.

## Public registry versions

`KEEL_PIN` may contain an exact public `x.y.z` version. Registry manifest
dependencies use `=x.y.z`; aliases, workspace and target dependencies are
recognized. Every locked Keel package must use the same crates.io version.
A registry graph cannot include Git engine dependencies, though a revision
file may retain the matching source commit as provenance.

The check reads the exact facade and CLI version records from crates.io,
refuses absent or yanked packages, verifies each archive's registry checksum,
and reads its packaged `.cargo_vcs_info.json` without extracting files. Both
packages must name the same source commit, which follows the existing
main/verified-tag rules. The release's staged manifest edits can mark VCS
metadata dirty; the source commit is the lineage authority.
