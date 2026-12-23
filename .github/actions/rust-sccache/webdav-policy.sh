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

# Consume exactly one end-of-job snapshot. A mode by itself cannot prove that
# no writes succeeded. Never pass through values from malformed JSON.
rust_sccache_policy_note() {
  local verdict errors="${1:-}"
  verdict="$(jq -ers '
    def counter: type == "number" and . >= 0 and floor == .;
    if length != 1 or (.[0] | type) != "object" then "invalid"
    elif .[0].effective_cache_mode != "ReadOnly" then "mode"
    elif (.[0].stats.cache_writes | counter | not) then "unknown"
    elif .[0].stats.cache_writes != 0 then "writes"
    else "verified" end
  ' 2>/dev/null)" || verdict=invalid
  case "$verdict" in
    verified)
      printf 'Read-only by policy. Zero successful writes.'
      if [[ "$errors" =~ ^[0-9]+$ ]]; then printf ' sccache counted %s refused write(s).' "$errors"; fi
      printf ' This job does not warm the cache.\n'
      ;;
    mode)
      printf '::warning::sccache: '
      if [[ "$errors" =~ ^[1-9][0-9]*$ ]]; then printf '%s cache write(s) failed. ' "$errors"; fi
      printf 'Expected ReadOnly but the effective mode is missing or different.\n'
      ;;
    writes) echo "::warning::sccache: ReadOnly conflicts with successful cache writes." ;;
    unknown) echo "::warning::sccache: successful write count is missing or invalid. Read-only policy unverified." ;;
    *) echo "::warning::sccache: statistics are missing or invalid. Read-only policy unverified." ;;
  esac
}

rust_sccache_report_policy() {
  local note
  note="$(rust_sccache_policy_note "$@")"
  printf '%s\n' "$note"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf '\n%s\n' "${note#::warning::}" >> "$GITHUB_STEP_SUMMARY"
  fi
}
