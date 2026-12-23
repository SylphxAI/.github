# shellcheck shell=bash
# A caller can suppress optional WebDAV writes, never opt a runner into writing.
rust_sccache_apply_policy() {
  case "${SYLPHX_RUST_SCCACHE_MODE:-}" in
    '') return 0 ;;
    READ_ONLY) ;;
    *) echo "::warning::Invalid SYLPHX_RUST_SCCACHE_MODE. Using READ_ONLY." ;;
  esac
  export SCCACHE_WEBDAV_RW_MODE=READ_ONLY
}

# Check the running server before exporting the wrapper. A missing/unknown mode
# or a writable server must fall back to compiling cold when relief is requested.
rust_sccache_verify_read_only() {
  jq -e -s 'length == 1 and .[0].effective_cache_mode == "ReadOnly"' >/dev/null 2>&1
}
