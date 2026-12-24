# GitHub Actions cache retention

[Project control](../.github/workflows/project-control.yml) prunes caches in
`SylphxAI/.github` daily at 03:37 UTC. To preview changes, dispatch **Project
control** on the default branch with `prune` checked. Check `apply` as well to
delete eligible caches. Both inputs default to false; `apply` alone does not
select the job. The schedule applies the policy automatically. PRs, tags and
non-default branches cannot run the job.

Only the `prune` job receives `actions: write` for cache deletion alongside
`pull-requests: read` for PR state and `contents: read` for checkout and refs.
It runs on `sylphx-linux-standard` with the repository's ephemeral `GITHUB_TOKEN`.
No App key, personal token or environment is required. The job is not callable
from other workflows. The reusable circuit breaker stays read-only.

## What gets removed

- Cache entries under exact `refs/pull/<number>/merge` refs only if GitHub
  affirmatively reports that PR as closed (including merged).
- Cache entries under non-default branch refs only if the branch no longer
  exists or its cache was last accessed **more than** three days ago. A merge
  queue branch is additionally protected unless its associated PR is closed.
- `main`, `master`, the repository's actual default, open PR merge refs, tags,
  and unknown ref forms are never selected. This workflow has no API calls for
  releases, workflow artifacts, packages, or other organizations.

The workflow prioritizes larger entries and attempts at most 50 per run. It
records the cache ID, ref, size, reason and GitHub request ID in its job log.
Before each DELETE-by-ID it rereads the exact cache, default branch and relevant
PR or branch state. GitHub does not offer a conditional DELETE tied to ref/PR
state; these are fresh checks, not an atomic transaction with a concurrent PR
reopen or branch change. An API failure, unexpected response, throttle or quota
reserve stops the run without retrying writes. If a DELETE acknowledgement was
lost, check that ID's presence via the cache list before considering a fresh run.

To preview from a trusted checkout with Python 3.10+ and an already authorized
`GH_TOKEN`, run `python3 -I scripts/prune_actions_caches.py SylphxAI/<repo>`.
`--apply` is explicit and `--limit` can reduce or increase the cap (maximum 250).
