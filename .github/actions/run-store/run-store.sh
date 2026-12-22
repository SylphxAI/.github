#!/usr/bin/env bash
# run-store: hand a file or directory between the jobs of one workflow run
# through the BuildCache gateway's Turbo door (`{TURBO_API}/v8/artifacts/<key>`),
# never through GitHub artifact storage. Runs on Linux and macOS (bash 3.2).
#
# In:  MODE (put|get), NAME, STORE_PATH, STORE_RUN_ID, GITHUB_RUN_ATTEMPT,
#      REPO_ID, REQUIRED (get only),
#      BUILD_CACHE_URL, BUILD_CACHE_NETWORK, BUILD_CACHE_MAX_TIME (seconds for
#      each token attempt, default 10), RUN_STORE_MAX_BYTES (default 1 GiB, the
#      gateway's largest entry), RUN_STORE_RETRY_DELAY (backoff base seconds, default 2),
#      RUN_STORE_REQUEST_BUDGET (total seconds per request, default 120),
#      RUN_STORE_REQUEST_ATTEMPTS (max attempts: 15 for public GET and PUT, 12 for cluster GET, 5 otherwise),
#      RUN_STORE_REQUEST_MAX_TIME (attempt seconds: 60 for GET/PUT, 30 for HEAD),
#      RUN_STORE_STALL_TIME (GET low-speed window seconds, default 15),
#      RUN_STORE_OIDC_MAX_TIME (OIDC attempt seconds, default 30),
#      ACTIONS_ID_TOKEN_REQUEST_URL, ACTIONS_ID_TOKEN_REQUEST_TOKEN,
#      GITHUB_OUTPUT, RUNNER_TEMP.
# Out: key, found, bytes, unavailable in $GITHUB_OUTPUT.
#
# A 404 is the only "no entry". Transport failure or HTTP 503 is not
# evidence that the producer did not publish an entry.
#
# Both tokens are masked before any other use and travel only in a curl
# config on stdin, never in an argument list or the job's environment.
set -uo pipefail

out="${GITHUB_OUTPUT:-/dev/null}"
max_bytes="${RUN_STORE_MAX_BYTES:-1073741824}"
delay="${RUN_STORE_RETRY_DELAY:-2}"
retry_helper="$(dirname "${BASH_SOURCE[0]}")/../_shared/curl_retry.py"
part_bytes="${RUN_STORE_PART_BYTES:-67108864}"
parts_helper="$(dirname "${BASH_SOURCE[0]}")/parts.py"
required="${REQUIRED:-true}"
retention_days="${RETENTION_DAYS:-}"
if [ -n "$retention_days" ]; then
  if [ "${MODE:-}" != put ] || ! [[ "$retention_days" =~ ^[0-9]{1,2}$ ]] || [ "$retention_days" -lt 1 ] || [ "$retention_days" -gt 30 ]; then
    echo "::error::run-store: retention-days is put only and must be 1-30"
    exit 1
  fi
  retention_days="$((10#$retention_days))"
fi
mask() { [ "${RUN_STORE_MANUAL:-false}" = true ] || echo "::add-mask::$1"; }
if ! [[ "$part_bytes" =~ ^[0-9]{1,8}$ ]] || [ "$part_bytes" -eq 0 ] || [ "$part_bytes" -gt 67108864 ]; then
  echo "::error::run-store: part size must be 1-67108864 bytes"
  exit 1
fi

fail() {
  # Optional reads can warn; a producer must publish a readable bundle.
  if [ "$MODE" = get ] && [ "$required" = false ]; then
    echo "::warning::run-store $MODE $NAME: $1"
    exit 0
  fi
  echo "::error::run-store $MODE $NAME: $1"
  exit 1
}

case "${MODE:-}" in put | get) ;; *) echo "::error::run-store: mode must be put or get"; exit 1 ;; esac
if ! [[ "${NAME:-}" =~ ^[A-Za-z0-9._-]{1,100}$ ]]; then
  echo "::error::run-store: name must be 1-100 of [A-Za-z0-9._-]"
  exit 1
fi
if ! [[ "${STORE_RUN_ID:-}" =~ ^[0-9]{1,20}$ ]] || ! [[ "${REPO_ID:-}" =~ ^[0-9]{1,20}$ ]]; then
  echo "::error::run-store: run id and repository id must be numbers"
  exit 1
fi
[ -n "${STORE_PATH:-}" ] || { echo "::error::run-store: path is required"; exit 1; }

# One key per repository, run and name. The gateway's org prefix and the
# event's scope sit above it, so another org or a pull request run cannot
# name it for a main run.
key="run-store.v1.${REPO_ID}.${STORE_RUN_ID}.${NAME}"
echo "key=$key" >> "$out"
[ "$MODE" = get ] && echo "found=false" >> "$out"
echo "unavailable=false" >> "$out"

# unavailable_report <detail>: the caller gets the one answer for a store
# outage, never the miss message. With required=false it warns and succeeds,
# and `unavailable=true` says found=false is not about the producer.
unavailable_report() {
  echo "unavailable=true" >> "$out"
  if [ "$MODE" = get ] && [ "$required" = false ]; then
    echo "::warning::run-store $MODE $NAME: store unavailable ($1); an entry may already exist"
    exit 0
  fi
  echo "::error::run-store $MODE $NAME: store unavailable ($1), not a missing entry"
  exit 1
}

json_field() { # json_field <file> <dotted.path>: prints a string field or fails
  if command -v jq > /dev/null 2>&1; then
    jq -er ".$2 | strings" "$1" 2>/dev/null
  else
    python3 -c '
import json, sys
v = json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."):
    v = v.get(k) if isinstance(v, dict) else None
if not isinstance(v, str):
    sys.exit(1)
print(v)' "$1" "$2" 2>/dev/null
  fi
}

work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/run-store.XXXXXX")" || fail "no temp directory"
trap 'rm -rf "$work"' EXIT
chmod 700 "$work"

# Every transport replay shares one enclosing deadline. Keep signed URLs on
# stdin along with credentials; neither curl errors nor response bodies are logs.
http_request() {
  local label="$1" max="$2" budget="$3" attempts=5
  shift 3
  if [ "${1:-}" = --attempts ]; then
    attempts="$2"
    shift 2
  fi
  if [ "$label" = run-store-put ]; then
    set -- --require-retry-after 507 -- "$@"
  else
    set -- -- "$@"
  fi
  python3 "$retry_helper" --label "$label" --attempts "$attempts" --max-time "$max" \
    --budget "$budget" --base-delay "$delay" "$@"
}
curl_url() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  value="${value//$'\n'/\\n}"
  value="${value//$'\r'/\\r}"
  printf 'url = "%s"\n' "$value"
}

# --- token: the job's OIDC token for a BuildCache run token ----------------
exchange() {
  local url network max oidc_max sep oidc_url code rc jwt
  local url_re='^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*/?$'
  if [ "${RUN_STORE_MANUAL:-false}" = true ]; then
    [ "$MODE" = get ] || { reason="manual credentials are read only"; return 2; }
    [ -n "${SYLPHX_API_KEY:-}" ] || { reason="a caller-owned Sylphx Access key is required"; return 2; }
  elif [ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ] || [ -z "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]; then
    reason="the job has no id-token: write permission"
    return 2
  fi
  mask "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}"
  if [ -n "${INPUT_BUILD_CACHE_URL:-}" ] || [ -n "${INPUT_BUILD_CACHE_NETWORK:-}" ]; then
    url="${INPUT_BUILD_CACHE_URL:-https://build-cache.sylphx.net}"
    network="${INPUT_BUILD_CACHE_NETWORK:-public}"
  else
    url="${BUILD_CACHE_URL:-https://build-cache.sylphx.net}"
    network="${BUILD_CACHE_NETWORK:-public}"
  fi
  max="${BUILD_CACHE_MAX_TIME:-10}"
  [[ "$max" =~ ^[0-9]{1,3}$ ]] || max=10
  oidc_max="${RUN_STORE_OIDC_MAX_TIME:-30}"
  if ! [[ "$oidc_max" =~ ^[0-9]{1,3}$ ]] || [ "$oidc_max" -lt 1 ]; then
    oidc_max=30
  fi
  if ! [[ "$url" =~ $url_re ]]; then reason="build-cache-url is not an http(s) URL"; return 2; fi
  url="${url%/}"
  if [ "$network" != public ] && [ "$network" != cluster ]; then
    reason="build-cache-network must be public or cluster"
    return 2
  fi
  transfer_network="$network"
  if [ "${RUN_STORE_MANUAL:-false}" != true ]; then
    echo "::notice::run-store $MODE $NAME: build-cache network=$network"
  fi
  if [ "${RUN_STORE_MANUAL:-false}" = true ]; then
    rc=0
    code="$(printf 'header = "Authorization: Bearer %s"\n' "$SYLPHX_API_KEY" \
      | http_request run-store-mint "$max" "${RUN_STORE_REQUEST_BUDGET:-120}" -K - -o "$work/tok" -X POST \
        -H 'Content-Type: application/json' \
        --data "$(printf '{"cache":"ci","access":"read","ttl_seconds":3600,"network":"%s"}' "$network")" \
        "$url/v1/tokens")" || rc=$?
    if [ "$rc" -ne 0 ]; then reason="read token exchange: curl exit $rc"; return 1; fi
    if [ "$code" != 200 ]; then rm -f "$work/tok"; reason="read token exchange: HTTP $code"; return 2; fi
  else
  sep='?'
  case "$ACTIONS_ID_TOKEN_REQUEST_URL" in *\?*) sep='&' ;; esac
  oidc_url="${ACTIONS_ID_TOKEN_REQUEST_URL}${sep}audience=sylphx-build-cache"
  rc=0
  code="$( { printf 'header = "Authorization: Bearer %s"\n' "$ACTIONS_ID_TOKEN_REQUEST_TOKEN"; curl_url "$oidc_url"; } \
    | http_request run-store-oidc "$oidc_max" "${RUN_STORE_REQUEST_BUDGET:-120}" -K - -o "$work/tok")" || rc=$?
  if [ "$rc" -ne 0 ]; then reason="OIDC token request: curl exit $rc"; return 1; fi
  if [ "$code" != 200 ]; then reason="OIDC token request: HTTP $code"; return 1; fi
  if ! jwt="$(json_field "$work/tok" value)"; then reason="OIDC token request: invalid response"; return 1; fi
  mask "$jwt"
  rc=0
  code="$(printf 'header = "Authorization: Bearer %s"\n' "$jwt" \
    | http_request run-store-mint "$max" "${RUN_STORE_REQUEST_BUDGET:-120}" -K - -o "$work/tok" -X POST \
      -H 'Content-Type: application/json' \
      --data "$(printf '{"ttl_seconds":7200,"network":"%s"}' "$network")" \
      "$url/v1/tokens/github")" || rc=$?
  jwt=""
  if [ "$rc" -ne 0 ]; then rm -f "$work/tok"; reason="token exchange: curl exit $rc"; return 1; fi
  if [ "$code" != 200 ]; then rm -f "$work/tok"; reason="token exchange: HTTP $code"; return 1; fi
  fi
  token="$(json_field "$work/tok" env.TURBO_TOKEN)" || token="$(json_field "$work/tok" token)" || token=""
  api="$(json_field "$work/tok" env.TURBO_API)" || api=""
  rm -f "$work/tok"
  # The length is checked apart from the pattern: macOS's regex library caps a
  # bounded repeat at 255 (RE_DUP_MAX), so {1,8192} would never match there.
  if [ -z "$token" ] || [ "${#token}" -gt 8192 ] || ! [[ "$token" =~ ^[A-Za-z0-9._~+/=-]+$ ]] \
    || ! [[ "$api" =~ ^https?://[A-Za-z0-9.:/_~-]+$ ]]; then
    token=""
    reason="token exchange: invalid response"
    return 1
  fi
  mask "$token"
  api="${api%/}"
  return 0
}

token=""
api=""
reason=""
exchange || fail "BuildCache unavailable ($reason)"
entry="$api/v8/artifacts/$key"
if [ "$MODE" = get ] || [ -n "$retention_days" ]; then entry="$api/v1/retained/$key"; fi

# request_entry <method> <out-file> <context> [curl args...]: sets code to
# an HTTP status. A transport failure must not enter the HTTP miss path.
request_entry() {
  local method="$1" dest="$2" context="$3" c rc=0 max budget attempts stall
  shift 3
  # The shared retry deadline includes all attempts, backoff and Retry-After.
  budget="${RUN_STORE_REQUEST_BUDGET:-120}"
  if [ "$method" = HEAD ]; then
    max="${RUN_STORE_REQUEST_MAX_TIME:-30}"
    attempts="${RUN_STORE_REQUEST_ATTEMPTS:-5}"
  else
    max="${RUN_STORE_REQUEST_MAX_TIME:-60}"
    if [ "$method" = GET ] && [ "$transfer_network" = cluster ]; then
      attempts="${RUN_STORE_REQUEST_ATTEMPTS:-12}"
    else
      attempts="${RUN_STORE_REQUEST_ATTEMPTS:-15}"
    fi
  fi
  if [ "$method" = GET ]; then
    # Only streaming downloads should use the low-speed window. A PUT can
    # go quiet after 100 Continue while the gateway commits the uploaded body.
    stall="${RUN_STORE_STALL_TIME:-15}"
    [[ "$stall" =~ ^[1-9][0-9]{0,2}$ ]] || stall=15
    set -- --speed-time "$stall" --speed-limit 1024 "$@"
  fi
  if [ "$method" = PUT ] && [ -n "$retention_days" ]; then
    # The root commits last. Pieces get an extra day, and the root receipt
    # below must expire no later than any piece; no shorter bundle succeeds.
    local requested_days="$retention_days"
    [ "${is_part:-false}" != true ] || requested_days=$((retention_days + 1))
    set -- -H "x-build-cache-retention-days: $requested_days" "$@"
    if [ "${is_part:-false}" != true ] && [ -n "${earliest_part_until:-}" ]; then
      set -- -H "x-build-cache-retention-not-after: $earliest_part_until" "$@"
    fi
  fi
  c="$(printf 'header = "Authorization: Bearer %s"\n' "$token" \
    | http_request "run-store-$(printf '%s' "$method" | tr '[:upper:]' '[:lower:]')" "$max" "$budget" --attempts "$attempts" \
      -K - -X "$method" --connect-timeout 5 \
      -D "$work/headers" -o "$dest" "$@" "$entry")" || rc=$?
  [[ "$c" =~ ^[0-9]{3}$ ]] || c=000
  case "$rc:$c" in
    # These refusals are definitive even if curl did not read the error body.
    0:* | *:401 | *:403 | *:404) ;;
    6:* | 7:* | 18:* | 28:* | 35:* | 52:* | 55:* | 56:*)
      unavailable_report "$context: HTTP $c, curl exit $rc; transfer incomplete" ;;
    63:*) fail "$context: response exceeds the size limit (curl exit 63)" ;;
    *) fail "$context: curl exit $rc" ;;
  esac
  case "$c" in
    000) unavailable_report "$context: HTTP 000, no HTTP response" ;;
    503) unavailable_report "$context: HTTP 503 from the build cache" ;;
    *) code="$c" ;;
  esac
}

file_bytes() { wc -c < "$1" | tr -d ' '; }

# Only canonical trace identifiers are diagnostics. Never emit response bodies,
# arbitrary header values, URLs or authorization material from a refused PUT.
response_id() {
  python3 - "$work/headers" <<'PYID'
import pathlib, re, sys
try:
    headers = pathlib.Path(sys.argv[1]).read_text(errors="replace")[-16384:]
except OSError:
    print("unavailable")
    raise SystemExit
for line in reversed(headers.splitlines()):
    name, sep, value = line.partition(":")
    value = value.strip()
    if sep and name.lower() == "cf-ray" and re.fullmatch(r"[0-9a-fA-F]{16}-[A-Z]{3}", value):
        print("cf-ray:" + value)
        break
    if sep and name.lower() in ("x-request-id", "request-id") and re.fullmatch(r"[0-9a-fA-F-]{16,64}", value):
        print("request-id:" + value)
        break
else:
    print("unavailable")
PYID
}

# Only classify bounded, recognized gateway responses. A proxy or an older
# gateway can return a different shape, which conveys no capacity detail.
capacity_reason() {
  python3 - "$work/resp" <<'PYCAP'
import json, sys
reason = "unknown"
try:
    with open(sys.argv[1], "rb") as stream:
        raw = stream.read(4097)
    if len(raw) <= 4096:
        error = json.loads(raw)["error"]
        if error["code"] == "RESOURCE_EXHAUSTED":
            reason = {
                "The org's build cache is full.": "org_cap",
                "The build cache is full.": "backend_capacity",
            }.get(error["message"], "unknown")
except (OSError, KeyError, ValueError, TypeError, RecursionError):
    pass
print(reason)
PYCAP
}

retention_receipt() {
  [ -n "$retention_days" ] || return 0
  python3 - "$work/headers" "$retention_days" <<'PYRETENTION'
import pathlib, sys, time
headers = {}
for line in pathlib.Path(sys.argv[1]).read_text().splitlines():
    name, sep, value = line.partition(":")
    if sep:
        headers[name.lower()] = value.strip()
try:
    days = int(headers["x-build-cache-retention-days"])
    until = int(headers["x-build-cache-retain-until"])
except (ValueError, KeyError):
    raise SystemExit(1)
if days < int(sys.argv[2]) or until <= time.time():
    raise SystemExit(1)
print("retained_until=" + str(until))
PYRETENTION
}

verify_download() {
  python3 - "$work/headers" "$1" "$entry" <<'PYDIGEST'
import hashlib, pathlib, re, sys
headers = {}
for line in pathlib.Path(sys.argv[1]).read_text().splitlines():
    name, sep, value = line.partition(":")
    if sep:
        headers[name.lower()] = value.strip()
expected = headers.get("x-build-cache-sha256")
if expected is None and "/v1/retained/" not in sys.argv[3]:
    raise SystemExit(0)  # old gateway's existing cache contract
if not expected or not re.fullmatch(r"[0-9a-f]{64}", expected):
    raise SystemExit(1)
digest = hashlib.sha256()
with open(sys.argv[2], "rb") as source:
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(chunk)
actual = digest.hexdigest()
raise SystemExit(0 if actual == expected else 1)
PYDIGEST
}

# Read the published graph for consumers and for immutable-write replays.
# The caller has already downloaded the root and holds its response headers.
read_bundle() {
  local root="$1" root_until="$2" root_url="$entry" count suffix index code receipt until
  shift 2
  verify_download "$root" || fail "the downloaded entry failed SHA256 verification"
  count="$(python3 "$parts_helper" inspect "$root" "$work" "$max_bytes" "$part_bytes")" || fail "invalid parts manifest"
  if [ "$count" -gt 0 ]; then
    suffix="$(cat "$work/part-suffix")"
    index=0
    while [ "$index" -lt "$count" ]; do
      entry="$root_url$suffix$index"
      request_entry GET "$work/part-$index" "reading bundle part $index" --max-filesize "$part_bytes"
      case "$code" in
        200) ;;
        404) fail "bundle part $index is missing (HTTP 404)" ;;
        *) fail "bundle part $index is unreadable (HTTP $code)" ;;
      esac
      verify_download "$work/part-$index" || fail "bundle part $index failed SHA256 verification"
      if [ -n "$root_until" ]; then
        receipt="$(retention_receipt)" || fail "an existing bundle part has no retention receipt"
        until="${receipt#retained_until=}"
        [ "$until" -ge "$root_until" ] || fail "the existing bundle outlives a part"
      fi
      index=$((index + 1))
    done
    python3 "$parts_helper" join "$root" "$work" "$max_bytes" "$part_bytes" || fail "incomplete or corrupt parts bundle"
    mv "$work/bundle-joined.tgz" "$root" || fail "could not assemble bundle"
  fi
  entry="$root_url"
  gzip -t "$root" 2>/dev/null || fail "refusing to unpack $key: corrupt gzip archive"
  python3 "$(dirname "${BASH_SOURCE[0]}")/validate_archive.py" "$root" "$@" || fail "refusing to unpack $key: unsafe archive member"
}

keep_existing_bundle() {
  local code receipt
  request_entry GET "$work/existing-root" "reading the existing bundle" --max-filesize "$max_bytes"
  [ "$code" = 200 ] || fail "${1:-could not reuse the existing bundle}: readback HTTP $code"
  receipt="$(retention_receipt)" || fail "the existing bundle does not satisfy retention-days=$retention_days"
  read_bundle "$work/existing-root" "${receipt#retained_until=}"
  [ -z "$receipt" ] || echo "$receipt" >> "$out"
  echo "run-store put $NAME: an entry already exists; it is kept"
  exit 0
}

if [ "$MODE" = put ]; then
  if [ -d "$STORE_PATH" ]; then
    tar -C "$STORE_PATH" -cf - . | gzip -1 > "$work/bundle.tgz"
    rc=("${PIPESTATUS[@]}")
  elif [ -f "$STORE_PATH" ]; then
    tar -C "$(dirname "$STORE_PATH")" -cf - "$(basename "$STORE_PATH")" | gzip -1 > "$work/bundle.tgz"
    rc=("${PIPESTATUS[@]}")
  else
    fail "path $STORE_PATH does not exist"
  fi
  if [ "${rc[0]}" -ne 0 ] || [ "${rc[1]}" -ne 0 ]; then fail "could not pack $STORE_PATH"; fi
  bytes="$(file_bytes "$work/bundle.tgz")"
  echo "bytes=$bytes" >> "$out"
  echo "run-store put $NAME: packed_bytes=$bytes"
  [ "$bytes" -le "$max_bytes" ] || fail "the packed bundle is $bytes bytes, over the gateway's $max_bytes"
  root_entry="$entry"
  # Keep an already committed protected root before touching any of its parts.
  if [ "$bytes" -gt "$part_bytes" ] || [ -n "$retention_days" ]; then
    request_entry HEAD /dev/null "checking the existing bundle" -I
    case "$code" in
      200)
        if grep -qi '^x-build-cache-scope: *protected' "$work/headers" || grep -qi '^x-build-cache-retain-until:' "$work/headers"; then
          keep_existing_bundle
        fi
        ;;
      404) ;;
      *) fail "could not check the existing bundle (HTTP $code)" ;;
    esac
  fi
  parts=0
  if [ "$bytes" -gt "$part_bytes" ]; then
    parts="$(python3 "$parts_helper" split "$work/bundle.tgz" "$work" "$max_bytes" "$part_bytes" "${GITHUB_RUN_ATTEMPT:-1}" "$retention_days")" || fail "could not split the packed bundle"
    part_suffix="$(cat "$work/part-suffix")"
  fi
  store_entry() {
    local payload="$1"
    stored=""
    request_entry PUT "$work/resp" "storing the bundle" -H 'Content-Type: application/octet-stream' -T "$payload"
    case "$code" in
      202)
        if grep -qi '^x-build-cache: *dropped' "$work/headers" 2>/dev/null; then
          reason="the gateway dropped the write (store unavailable)"
        else
          stored=yes
        fi
        ;;
      409)
        # A root conflict is only a replay if the committed bundle is readable.
        if [ "${is_part:-false}" != true ]; then keep_existing_bundle "HTTP 409: no readable committed bundle"; fi
        request_entry GET "$work/existing-part" "checking the existing immutable part" --max-filesize "$part_bytes"
        if [ "$code" != 200 ] || ! cmp -s "$payload" "$work/existing-part"; then
          fail "HTTP 409: the immutable part differs or is missing; manifest not committed"
        fi
        stored=yes
        ;;
      400 | 403 | 411 | 413 | 507)
        reason="HTTP $code packed_bytes=$bytes request_bytes=$(file_bytes "$payload") response_id=$(response_id)"
        if [ "$code" = 507 ]; then
          reason="$reason capacity=$(capacity_reason)"
        fi
        ;;
      *) reason="HTTP $code" ;;
    esac
    [ -n "$stored" ] || fail "could not store the bundle ($reason)"
    # The PUT has already been accepted. Recheck its receipt with the same
    # bounded read policy as GET; never send the accepted upload again.
    if [ -n "$retention_days" ]; then
      request_entry GET "$work/readback" "reading back the retained bundle" --max-filesize "$(file_bytes "$payload")"
      if [ "$code" = 200 ]; then
        verify_download "$work/readback" || fail "retained readback failed SHA256 verification"
        cmp -s "$payload" "$work/readback" || fail "retained readback differs from the submitted bytes"
      fi
    else
      request_entry HEAD /dev/null "reading back the accepted bundle" -I
    fi
    [ "$code" = 200 ] || fail "the stored bundle does not read back (HTTP $code)"
    local receipt until
    receipt="$(retention_receipt)" || fail "the gateway did not confirm retention-days=$retention_days"
    if [ -n "$receipt" ]; then
      until="${receipt#retained_until=}"
      if [ "${is_part:-false}" = true ]; then
        if [ -z "${earliest_part_until:-}" ] || [ "$until" -lt "$earliest_part_until" ]; then earliest_part_until="$until"; fi
      elif [ -n "${earliest_part_until:-}" ] && [ "$until" -gt "$earliest_part_until" ]; then
        fail "the bundle would outlive a part; retention was not established"
      fi
      if [ "${is_part:-false}" != true ]; then
        echo "$receipt" >> "$out"
        echo "run-store put $NAME: SHA256 and bytes verified ($parts parts, $receipt)"
      fi
    fi
  }
  if [ "$parts" -gt 0 ]; then
    index=0
    is_part=true
    while [ "$index" -lt "$parts" ]; do
      entry="$root_entry$part_suffix$index"
      store_entry "$work/part-$index"
      index=$((index + 1))
    done
    is_part=false
    entry="$root_entry"
    # Commit last: an absent or refused part never exposes a completed bundle.
    store_entry "$work/manifest"
  else
    store_entry "$work/bundle.tgz"
  fi
  echo "run-store put $NAME: $bytes bytes as $key"
  exit 0
fi

# get
request_entry GET "$work/bundle.tgz" "reading the bundle" --max-filesize "$max_bytes"
if [ "$code" = 404 ] && [ "$entry" = "$api/v1/retained/$key" ]; then
  # Existing seven-day callers continue to read the original Turbo door.
  entry="$api/v8/artifacts/$key"
  request_entry GET "$work/bundle.tgz" "reading the bundle" --max-filesize "$max_bytes"
fi

if [ "$code" = 404 ]; then
  fail "no entry $key (the producer job did not store it in run $STORE_RUN_ID, or it expired)"
fi
[ "$code" = 200 ] || fail "could not fetch $key (HTTP $code)"
# Validate the complete archive before anything is written to STORE_PATH.
read_bundle "$work/bundle.tgz" "" "$STORE_PATH"
bytes="$(file_bytes "$work/bundle.tgz")"
[ "$bytes" -le "$max_bytes" ] || fail "the stored bundle exceeds the size limit"
mkdir -p "$STORE_PATH" || fail "cannot create $STORE_PATH"
gzip -dc "$work/bundle.tgz" | tar -C "$STORE_PATH" -xf -
rc=("${PIPESTATUS[@]}")
if [ "${rc[0]}" -ne 0 ] || [ "${rc[1]}" -ne 0 ]; then fail "could not unpack $key"; fi
echo "bytes=$bytes" >> "$out"
echo "found=true" >> "$out"
echo "run-store get $NAME: $bytes bytes into $STORE_PATH"
exit 0
