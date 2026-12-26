# Third-party dependency ratchet

`stack-conformance check` compares regular tracked manifests in the immutable
base and head trees for group PRs and merge groups. A drop immediately lowers
the next base. Increasing **any** external package's declaration count fails,
even at constant net size or in a repository with no previous dependencies.
No editable allowance file. A base-less invocation cannot compare revisions.
Replace callers and remove obsolete declarations and lock entries together;
verify private registry access before migrating and preserve build checks.

## Private fleet CI

Run from a trusted checkout on an authorized worker with Python 3.11+, `gh`
and Git read access to **all** group repositories. Never grant a PR this
access or publish the ledger, repository names or logs in a public job.

```sh
umask 077
# First inventory only: verify coverage against the authorized org inventory.
python3 -I scripts/third_party_fleet.py --seed > accepted.json
# Each subsequent run: fail on any increase; retain the old floor on failure.
python3 -I scripts/third_party_fleet.py --against accepted.json > candidate.json &&
  mv candidate.json accepted.json
```

Serialize comparisons and retain versioned reports in private storage. The
fleet check reads non-archived defaults (including forks and empty repos),
independent of which version of the shared action each repository consumes.
It records commit IDs, per-repo before/after totals, additions and removals;
a missing repo must have an explicit archive record. An incomplete read or
parse fails without a report. A newly visible non-empty dependency set is
compared against zero. This job catches drift even for repos not invoking the
shared check; it does not install a required check in those repositories.

## Metric

A declaration is one manifest entry; an edge is one repository using one
external ecosystem/package name; `unique` counts names across the whole
fleet. Tier A is a subset of edges. Changes in versions or lockfile-only
transitives are not new direct edges. No installs, builds or resolver hooks.

* Cargo: dependencies including dev/build, target and workspace tables;
  count a workspace declaration once, not inheritance sites. Resolve aliases.
* npm: dependencies including dev, peer, optional and `npm:` aliases.
* Go: `go.mod` require directives, including explicit indirect requirements.
* Python: PEP 621 and build requirements, dependency groups, and named
  requirements in `requirements*.txt`/`.in` (including hash continuations).
  Normalize names and exclude in-tree Python projects.

First-party source rules are in `third_party.py` (local/workspace references,
owned GitHub sources, internal registries and scopes). This is a declared
manifest inventory, not provenance validation, a transitive SBOM or a count
of imports. It does not evaluate arbitrary installer scripts or follow links.
