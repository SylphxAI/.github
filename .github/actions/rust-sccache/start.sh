# shellcheck shell=bash disable=SC2154  # backend is set by backend.sh
# Start the server only with an OIDC-backed BuildCache token. The server
# inherits that token; only the wrapper is written to $GITHUB_ENV.
# shellcheck source=backend.sh
. "${GITHUB_ACTION_PATH:?}/backend.sh"

if [ "$backend" = buildcache ]; then
  # shellcheck source=webdav-policy.sh
  . "$GITHUB_ACTION_PATH/webdav-policy.sh"
  rust_sccache_apply_policy
  export SCCACHE_IDLE_TIMEOUT=0
  if SCCACHE_LOG=warn sccache --start-server && {
    [[ -z "${SYLPHX_RUST_SCCACHE_MODE:-}" ]] ||
      sccache --show-stats --stats-format json 2>/dev/null | rust_sccache_verify_read_only
  }; then
    echo "RUSTC_WRAPPER=sccache" >> "$GITHUB_ENV"
    echo "sccache ${VERSION:-} on BuildCache"
    if [[ -n "${SYLPHX_RUST_SCCACHE_MODE:-}" ]]; then
      echo "Rust compile cache verified read-only for this job." >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
    fi
  else
    echo "::warning::sccache startup or cache mode check failed on BuildCache. Compiling without cache."
    sccache --stop-server > /dev/null 2>&1 || true
    backend=none
  fi
fi
if [ "$backend" = none ]; then
  if [[ -n "${SYLPHX_RUST_SCCACHE_MODE:-}" ]]; then
    echo "RUSTC_WRAPPER=" >> "$GITHUB_ENV"
  fi
  echo "No sccache backend; compiling without it"
fi
echo "backend=$backend" >> "$GITHUB_OUTPUT"
echo "Rust compile cache backend: $backend" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
