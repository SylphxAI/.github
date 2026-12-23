#!/usr/bin/env bash
# End-of-job report for the sccache server started by the rust-sccache action.
# Warns (never fails) when a cache expected to be writable is not being written.
#
# In: BACKEND (optional label), GITHUB_STEP_SUMMARY, GITHUB_EVENT_NAME.
set -uo pipefail

requested=false
if [[ "${BACKEND:-}" == buildcache &&
      ( -n "${SYLPHX_RUST_SCCACHE_MODE:-}" || "${SCCACHE_WEBDAV_RW_MODE:-}" == READ_ONLY ) ]]; then
  requested=true
  # shellcheck source=webdav-policy.sh
  . "$(dirname "${BASH_SOURCE[0]}")/webdav-policy.sh"
  # Restrict output to counters before capturing it. Drop remote locations and diagnostics.
  stats="$(sccache --show-stats 2>/dev/null | grep -E '^(Compile requests|Cache hits|Cache misses|Cache hits rate|Cache write errors|Cache read errors|Non-cacheable calls) +[0-9]+([.][0-9]+)?( *%)?$')" || stats=""
else
  stats="$(sccache --show-stats 2>/dev/null)" || stats=""
fi
if [[ -z "$stats" ]]; then
  if [[ "$requested" == true ]]; then
    rust_sccache_report_policy </dev/null
  else
    echo "sccache stats unavailable"
  fi
  exit 0
fi
printf '%s\n' "$stats"

num() { printf '%s\n' "$stats" | grep -E "^$1 +[0-9]+\$" | head -n1 | awk '{print $NF}'; }
hits="$(num 'Cache hits')"; misses="$(num 'Cache misses')"; write_errors="$(num 'Cache write errors')"
json="$(sccache --show-stats --stats-format json 2>/dev/null |
  jq -c '{effective_cache_mode,stats:{cache_writes:.stats.cache_writes}}' 2>/dev/null)" || json=""
writes="$(jq -r '.stats.cache_writes | numbers' <<< "$json" 2>/dev/null)"
mode="$(jq -r '.effective_cache_mode // empty' <<< "$json" 2>/dev/null)"
hits="${hits:-0}"; misses="${misses:-0}"

if [[ "$requested" != true ]]; then
  if [ "$mode" = ReadOnly ]; then
    echo "::warning::sccache: the server is read-only without an explicit read-only setting for this backend (hits $hits, misses $misses, write errors ${write_errors:-0}). Check the cache startup write probe and backend configuration."
  elif [ "${write_errors:-0}" -gt 0 ]; then
    echo "::warning::sccache: $write_errors cache write(s) failed (hits $hits, misses $misses). Check the cache backend and its credential."
  elif [ "$misses" -gt 0 ] && [ "$writes" = 0 ]; then
    echo "::warning::sccache: $misses cache miss(es) but 0 writes. Check the cache backend and its credential."
  fi
fi

if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    echo "### Rust compile cache (${BACKEND:-sccache}, ${GITHUB_EVENT_NAME:-local})"
    echo '```'
    printf '%s\n' "$stats" | grep -E '^(Compile requests|Cache hits|Cache misses|Cache hits rate|Cache write errors|Cache read errors|Non-cacheable calls|Cache location)' || true
    case "$mode" in ReadOnly|ReadWrite) printf 'Effective cache mode             %s\n' "$mode" ;; esac
    if [[ "$writes" =~ ^[0-9]+$ ]]; then printf 'Cache writes                     %s\n' "$writes"; fi
    echo '```'
  } >> "$GITHUB_STEP_SUMMARY"
fi

if [[ "$requested" == true ]]; then
  # A cache miss can count as a locally refused write.
  rust_sccache_report_policy "$write_errors" <<< "$json"
fi
