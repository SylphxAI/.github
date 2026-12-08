# Rust crate test-result reuse

This opt-in composite compares package input hashes against a **caller-verified**
index of prior green package tests. It does not restore binaries, validate the
provenance of an index, or publish test results. It requires Python 3.11+, Git, and
the selected Rust toolchain on a Linux runner. Call it from the workspace Git root
with a fresh, complete checkout after fetching dependencies (`cargo fetch --locked`),
before tests or generators modify the checkout. The planner uses frozen metadata:
it never fetches a dependency, and an unavailable graph triggers the original plan.

```yaml
- id: crate-inputs
  uses: SylphxAI/.github/.github/actions/crate-input-hash-cache@<immutable-commit>
  with:
    enabled: 'true'
    context: '${{ github.repository }}/linux-x64/runner-v3/package-tests-v2'
    verified-index: '${{ runner.temp }}/verified-green-crates.json'
```

- If `run-all` is not exactly `false`, execute the **original** test plan,
  irrespective of any lists. Otherwise run the original package test recipe for
  every package in the intersection of its selected packages and `test-crates`.
  An empty miss list then means that all workspace package digests matched.
- `skip-crates` contains only exact matches. Missing entries, or differing
  digests, must run. A cold index, domain mismatch, all misses, dirty checkout,
  missing metadata/toolchain, or unsupported inputs restores the original plan.
  The planner stops optional work after a 1.8 s budget (subprocess timeouts
  included; interpreter startup, runner scheduling and I/O stalls are not bounded).
- `candidate-index` contains **unverified** hashes. After a successful run, use
  only the hashes for packages that ran and passed the exact recipe (plus any
  still-matching proofs from the verified index). Do not publish the whole
  candidate just because a scoped job is green. A failed/cancelled or skipped
  test command produces no proof. Do not equate this output to JUnit, coverage,
  build, deployment, runtime, integration, or workspace-wide gate evidence.

## Trust and applicability

Only an audited, independent package test recipe may opt in. If the recipe reads
another package subtree, invokes a workspace/feature-unified test binary, depends
on checkout history, paths, clock, shared mutable services, generated/ignored
inputs or credentials, supply a stable digest of those external inputs as part of
`context`, include the relevant inputs in the recipe's Git dependency graph, or
leave it disabled. `context` is non-secret and must identify the exact commands,
flags, environment, tool/target versions not captured by Rust, and runner image
revision. The planner assumes a trusted runner, toolchain, and unmodified Cargo
dependency store. Absolute paths, Git ancestry and timestamps are not hashed.

Restore only from a producer bound to the same repository and a protected workflow
on a trusted ref. GitHub Actions cache keys, artifact names, or a run-store path
are not authentication. If the reader cannot enforce the producer/ref boundary,
run without an index. For GitHub cache, use a protected-default-branch producer
and enforce both the producer scope and restore scope; a PR's branch-local cache
or a broad restore prefix is not sufficient. For run-store, verify repository,
run identity, protected source ref and exact successful job before consumption.
Never allow a PR or fork to mint trusted green proof. Keep shared check/gate
conditions unchanged; do not make a cache hit satisfy a required build or test
reporting check on its own.

## `sylphx-crate-input-v1`

Canonical hashing is SHA-256 (lowercase hex) over ASCII JSON: keys sorted,
compact separators, non-ASCII escaped, arrays ordered as described below.

1. Hash each tracked regular file's checked-out bytes; a file row is
   `[repoRelativePath, executableGitMode, sha256]`. Sort rows by path.
   Place rows in every containing non-root local package tree. Files outside
   these trees (including a root package's own files), `.github/` and any `.cargo`
   directory go in the ambient tree. `Cargo.lock` is handled separately.
2. Domain = hash of `[schema, context, rustc[-vV lines], cargo[-Vv lines],
   ambientTreeHash, lockfileVersion]`.
3. Key = `[name, version, sourceOrEmptyString]`. Walk the member's transitive
   closure over the union of Cargo's frozen all-features metadata edges and
   lockfile dependency edges (including build, dev and target-conditional edges).
   No absolute Cargo package IDs are serialized. Sort the closure by key. Each
   row is `[key, resolvedLockRow, metadataNodeOrNull, localManifestPathOrNull,
   localTreeHashOrNull]`. The lock row includes pinned source, registry checksum
   and sorted dependency strings; the metadata node contains sorted feature
   names and canonical-JSON-sorted `[dependencyAlias, targetKey, depKinds]`
   entries whose kinds are also canonical-JSON-sorted. Local manifests must be
   tracked and inside the workspace. Ambiguous lockfile identities are rejected.
4. Member digest = hash of `[schema, domain, memberKey, closureRows]`. The index
   is `{"schema":"sylphx-crate-input-v1","context-digest":"…","crates":{"member":"…"}}`.

Local verification (with Git and Rust on `PATH`):

```sh
python3 -m unittest discover -s tests -p test_crate_input_hash_cache.py -v
```
