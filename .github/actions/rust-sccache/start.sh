# shellcheck shell=bash disable=SC2154  # backend is set by backend.sh
# Start the server only with an OIDC-backed BuildCache token. The server
# inherits that token; only the wrapper is written to $GITHUB_ENV.
# shellcheck source=backend.sh
. "${GITHUB_ACTION_PATH:?}/backend.sh"

if [ "$backend" = buildcache ]; then
  export SCCACHE_IDLE_TIMEOUT=0
  if SCCACHE_LOG=warn sccache --start-server; then
    echo "RUSTC_WRAPPER=sccache" >> "$GITHUB_ENV"
    echo "sccache ${VERSION:-} on BuildCache"
  else
    echo "::warning::sccache could not start on BuildCache; compiling without cache"
    sccache --stop-server > /dev/null 2>&1 || true
    backend=none
  fi
fi
if [ "$backend" = none ]; then
  echo "No sccache backend; compiling without it"
fi
echo "backend=$backend" >> "$GITHUB_OUTPUT"
echo "Rust compile cache backend: $backend" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
