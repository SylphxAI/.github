# CI network requests

By default `curl_retry.py` bounds each logical HTTP request to 120 seconds,
including transfers, retries and backoff, with a 30-second attempt limit. It
makes at most five attempts (callers can set their own deadline and an explicit
bounded attempt cap up to 20). The backoff starts at 2 seconds and doubles
(2, 4, 8, 16) up to a 20-second exponential cap (`max(base_delay * 8, 20)`),
with 0–25% added jitter.
Retryable responses carrying a numeric or HTTP-date `Retry-After` header wait
at least that server-requested delay (plus the same 0–25% jitter), still
bounded by the remaining request budget. Each attempt and wait is capped by the
remaining budget. A slow operation can therefore exhaust the budget before its
fifth attempt.

Curl exits 6, 7, 16, 28, 35, 52, 56 and 92 are retryable transport errors.
Exits 16 and 92 are HTTP/2 framing and stream errors. With a zero curl exit,
HTTP 000 (no status), 408, 429 and statuses >=500 (including CDN 618) retry.
Other 4xx responses are permanent even if the body then times out, except
release-download 403s that carry an explicit GitHub rate-limit header.
Callers can narrow the default with `--require-retry-after STATUS` or
`Policy(require_retry_after=(status,))`. The chosen response must already be
retryable and include a valid delay within the remaining budget. Without a
valid hint the helper returns that response immediately. Other status codes
and callers retain their existing policy.
There is no retry of a successful upload or an application-level refusal.
An uncertain upload reuses the same key, headers and bytes; the gateway's
immutable-entry conflict is still handled by run-store. A retained-key miss
can select the distinct legacy cache namespace once, not retry the same 404.

Every failed attempt emits a closed projection: operation label, attempt
number, curl exit, HTTP status, DNS/TCP/TLS/first-byte/total timings, remote IP,
retry delay and stop reason. Missing curl measurements are `unavailable`.
URLs, query strings, headers, curl stderr and response bodies are never copied
into diagnostics. Credentials and signed URLs use curl config on stdin;
`-q` disables user curl configuration. GitHub workflow credentials retain the
existing mask directives; terminal retrieval suppresses those directives.

Consumers:

- run-store: OIDC request, workflow/manual token mint, GET/HEAD/PUT;
- rust-sccache: OIDC request and token mint;
- keel-pin-check: public crate metadata and source archives, retaining checksum
  and source-identity verification;
- web-smoke: Chrome for Testing archives, retaining extraction and executable checks;
- secret-scan: gitleaks release archives, retaining the pinned checksum check;
- native-bridge-check: binary release assets, retaining the existing API headers
  and removing authorization before a redirect changes origin.

Installers follow at most five HTTP(S) redirects through curl's ordinary `--location`
policy, never `--location-trusted`; credentials are not forwarded across origins.

The release-archive downloader used by the sccache and actionlint installers
uses the same retry decision to select the authenticated GitHub API asset
fallback after the primary CDN attempts are exhausted. The fallback stays
within the original deadline and must pass the same pinned checksum.
API-only clients and object-store bucket/lifecycle mutations are outside this policy.

Run-store entry requests allow 5 seconds to connect and 120 seconds total,
including retries and backoff. GET/PUT attempts are capped at 60 seconds
(up to 15 attempts for public GET and PUT, 12 for cluster GET). Only GET
aborts below 1 KiB/second for 15 seconds (`RUN_STORE_STALL_TIME`). HEAD uses
30-second attempts; OIDC and token mint use the same 120-second budget and
separate attempt limits of 30 seconds (`RUN_STORE_OIDC_MAX_TIME`) and 10 seconds
(`BUILD_CACHE_MAX_TIME`). Explicit `RUN_STORE_REQUEST_BUDGET`,
`RUN_STORE_REQUEST_ATTEMPTS` (GET/PUT/HEAD only),
`RUN_STORE_REQUEST_MAX_TIME` (GET/PUT/HEAD only) and `RUN_STORE_RETRY_DELAY`
overrides still apply. The sccache token helper also accepts
`BUILD_CACHE_REQUEST_BUDGET` and `BUILD_CACHE_RETRY_DELAY`. Python 3 and curl
are required.
