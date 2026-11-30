# shellcheck shell=bash disable=SC2034  # sourced: start.sh reads backend
# Select BuildCache using the job's GitHub OIDC identity (audience
# sylphx-build-cache). Failures leave backend=none with a redacted diagnostic.
# The scoped run token stays in this shell and the sccache server it starts;
# it is never written to the environment of subsequent workflow steps.

# Do not inherit sccache backend settings from the runner.
unset SCCACHE_WEBDAV_ENDPOINT SCCACHE_WEBDAV_TOKEN SCCACHE_WEBDAV_KEY_PREFIX SCCACHE_IGNORE_SERVER_IO_ERROR \
  SCCACHE_BUCKET SCCACHE_ENDPOINT SCCACHE_REGION SCCACHE_S3_KEY_PREFIX SCCACHE_GHA_ENABLED SCCACHE_GHA_VERSION

backend=none

_buildcache_request() {
  local label="$1" max="$2"
  shift 2
  python3 "$(dirname "${BASH_SOURCE[0]}")/../_shared/curl_retry.py" \
    --label "$label" --max-time "$max" --budget "${BUILD_CACHE_REQUEST_BUDGET:-120}" \
    --base-delay "${BUILD_CACHE_RETRY_DELAY:-2}" -- "$@"
}

_buildcache_url() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  value="${value//$'\n'/\\n}"
  value="${value//$'\r'/\\r}"
  printf 'url = "%s"\n' "$value"
}

_buildcache_warn() {
  echo "::warning::BuildCache unavailable ($1); compiling without cache"
}

# Exchange the job's OIDC token for a run token; on success export the sccache
# WebDAV settings and return 0. Every failure returns 1 after one warning.
_buildcache() {
  local url network max sep oidc_url tmp rc code jwt mint endpoint
  local url_re='^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*/?$'
  if [ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ] || [ -z "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]; then
    _buildcache_warn "the job has no id-token: write permission"
    return 1
  fi
  # Mask before any other use.
  echo "::add-mask::$ACTIONS_ID_TOKEN_REQUEST_TOKEN"
  if [ -n "${INPUT_BUILD_CACHE_URL:-}" ] || [ -n "${INPUT_BUILD_CACHE_NETWORK:-}" ]; then
    url="${INPUT_BUILD_CACHE_URL:-https://build-cache.sylphx.net}"
    network="${INPUT_BUILD_CACHE_NETWORK:-public}"
  else
    url="${BUILD_CACHE_URL-https://build-cache.sylphx.net}"
    network="${BUILD_CACHE_NETWORK-public}"
  fi
  max="${BUILD_CACHE_MAX_TIME:-10}"
  [[ "$max" =~ ^[0-9]{1,3}$ ]] || max=10
  if ! [[ "$url" =~ $url_re ]]; then
    _buildcache_warn "build-cache-url is not an http(s) URL"
    return 1
  fi
  url="${url%/}"
  if [ "$network" != public ] && [ "$network" != cluster ]; then
    _buildcache_warn "build-cache-network must be public or cluster"
    return 1
  fi
  tmp="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/buildcache.XXXXXX")" || { _buildcache_warn "no temp file"; return 1; }

  # 1. The job's OIDC token. Credentials travel in a curl config on stdin, so
  #    they are never in a process argument list.
  sep='?'
  case "$ACTIONS_ID_TOKEN_REQUEST_URL" in *\?*) sep='&' ;; esac
  oidc_url="${ACTIONS_ID_TOKEN_REQUEST_URL}${sep}audience=sylphx-build-cache"
  rc=0
  code="$( { printf 'header = "Authorization: Bearer %s"\n' "$ACTIONS_ID_TOKEN_REQUEST_TOKEN"; _buildcache_url "$oidc_url"; } \
    | _buildcache_request sccache-oidc "$max" -K - -o "$tmp")" || rc=$?
  if [ "$rc" -ne 0 ]; then rm -f "$tmp"; _buildcache_warn "OIDC token request: curl exit $rc"; return 1; fi
  if [ "$code" != 200 ]; then rm -f "$tmp"; _buildcache_warn "OIDC token request: HTTP $code"; return 1; fi
  if ! jwt="$(jq -er '.value | strings' "$tmp" 2>/dev/null)"; then
    rm -f "$tmp"; _buildcache_warn "OIDC token request: invalid response"; return 1
  fi
  echo "::add-mask::$jwt"

  # 2. The run token.
  rc=0
  code="$(printf 'header = "Authorization: Bearer %s"\n' "$jwt" \
    | _buildcache_request sccache-mint "$max" -K - -o "$tmp" -X POST \
      -H 'Content-Type: application/json' \
      --data "$(printf '{"ttl_seconds":22500,"network":"%s"}' "$network")" \
      "$url/v1/tokens/github")" || rc=$?
  jwt=""
  if [ "$rc" -ne 0 ]; then rm -f "$tmp"; _buildcache_warn "token exchange: curl exit $rc"; return 1; fi
  if [ "$code" != 200 ]; then rm -f "$tmp"; _buildcache_warn "token exchange: HTTP $code"; return 1; fi
  if ! mint="$(jq -er '(.env.SCCACHE_WEBDAV_TOKEN // .token) | strings' "$tmp" 2>/dev/null)"; then
    rm -f "$tmp"; _buildcache_warn "token exchange: invalid response"; return 1
  fi
  echo "::add-mask::$mint"
  endpoint="$(jq -er '.env.SCCACHE_WEBDAV_ENDPOINT | strings' "$tmp" 2>/dev/null)" || endpoint=""
  rm -f "$tmp"
  # Length apart from the pattern: macOS's regex library caps a bounded repeat
  # at 255 (RE_DUP_MAX), so {1,8192} would never match there.
  if ! [[ "$endpoint" =~ ^https?://[A-Za-z0-9.:/_~-]+$ ]] || [ "${#mint}" -gt 8192 ] \
    || ! [[ "$mint" =~ ^[A-Za-z0-9._~+/=-]+$ ]]; then
    _buildcache_warn "token exchange: invalid response"
    return 1
  fi
  export SCCACHE_WEBDAV_ENDPOINT="$endpoint" SCCACHE_WEBDAV_TOKEN="$mint" \
    SCCACHE_WEBDAV_KEY_PREFIX="$KEY_PREFIX" SCCACHE_IGNORE_SERVER_IO_ERROR=1
  return 0
}

if _buildcache; then backend=buildcache; fi
