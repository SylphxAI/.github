# Registry pull credentials for CI

A job with `permissions: id-token: write` can exchange its own GitHub OIDC token
for an exact repository pull grant through the ordinary registry token service.
Its numeric repository identity, workflow, event/ref and reusable workflow pin
must first be declared in Foundation's `github-oidc-readers.json`. The helper
does not create authority. An undeclared job fails at the exchange.

For a manifest-only check, pin `image-lane.yml` to a full commit SHA and pass
both `pull-probe-image` (bare host/repository) and `pull-probe-digest` (full
lowercase SHA-256 digest). The caller must allow the reusable workflow's
static permission ceiling (`contents: read`, `actions: read`, `packages: read`,
and `id-token: write`): GitHub checks permissions even on skipped jobs. The
probe job itself uses only `contents: read` and `id-token: write`. Do not pass
or inherit secrets. `image` and `tag` are still required by the workflow schema,
but the probe does not use them.
Supplying any probe input skips both publisher jobs, even if the probe input
is invalid. On success the workflow returns `pull_probe_run_id`,
`pull_probe_source_sha` (the caller's triggering commit), and `pull_probe_digest`.

For a full Linux/amd64 copy, also supply `pull-probe-revision` with the full
commit SHA from the producer's independent release receipt. In this mode,
`pull-probe-digest` must identify an index. The lane uses the same pull-only
identity to copy its exact amd64 child to a fresh OCI layout, checks the
manifest, config and source revision, then deletes the layout and credential.
A successful run logs the index, child, config and revision in
`amd64_pull_ok` before emitting the normal probe receipt. It never publishes.

For other pull consumers, check out this shared repository at a full commit SHA
containing the helper, then run:

```sh
python3 "$SHARED_CHECKOUT/scripts/mint-registry-auth.py" \
  --identity github-oidc --actions pull \
  --image registry.sylphx.com/namespace/image \
  --run-id "$GITHUB_RUN_ID" --output-dir "$RUNNER_TEMP/registry-read"
skopeo inspect --authfile "$RUNNER_TEMP/registry-read/skopeo-auth.json" \
  docker://registry.sylphx.com/namespace/image@sha256:FULL_DIGEST
rm -rf "$RUNNER_TEMP/registry-read"
```

Use a fresh private directory and arrange its removal on failure as well. The
helper sets directory mode 0700 and both files to 0600. `config.json` contains
the Docker identity token. `skopeo-auth.json` contains the registry client's
Basic encoding of `oauth2accesstoken:<registry-token>`. Pass the latter file to
Skopeo; never print or export its contents. The helper prints paths and timing
only. It refuses a returned token with extra repositories, duplicate actions,
push authority, a foreign audience or lifetime over 900 seconds.

The default `--actions pull,push` retains the publisher contract. A pull grant
does not authorize publication and does not attest a digest; callers pin and
verify the exact digest and required bytes. Delete read credentials before
running compilers or minting output publication credentials. Fork admission is
controlled by the caller's GitHub execution policy and head-repository check;
the base repository's OIDC identity does not independently prove the PR head.
