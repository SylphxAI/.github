# Live surface oracle

Run post-deploy HTTP verification against a live production URL without external
Python dependencies or browser spin-up. The reusable workflow probes the base
URL, `/metrics` non-exposure guard (enabled by default), optional extra paths,
optional `/llms.txt`, optional `.js.map` non-exposure guard, an optional
authenticated-negative `Cookie` request, and a deterministic spread of sitemap
URLs concurrently, with optional machine-first `sylphx.wide_event.v1` NDJSON
output for `Sylphx Observe` and closed-loop rollback actuators.

## Calling the reusable workflow

Enterprise repositories call `.github/workflows/circuit-breaker-audit.yml@main`
after deployment completes. For both dispatches and reusable calls, select
`operation: oracle` and supply `url`; the oracle fails if it is missing:

```yaml
jobs:
  live-surface-oracle:
    needs: deploy
    uses: SylphxAI/.github/.github/workflows/circuit-breaker-audit.yml@main
    with:
      operation: oracle
      url: https://example.com/
      extra_paths: /pricing,/docs
      entity_kind: sylphx
      sitemap_max: 12
      require_public_cache: true
      auth_negative: true
```

The workflow runs on `ubuntu-latest` for public repositories and
`sylphx-linux-control` for private or internal repositories. It checks out only
`scripts/` from `SylphxAI/.github` at `job.workflow_sha` and runs
`python3 -I scripts/live_surface_oracle.py` with read-only permissions.

## Inputs

| Input | Default | Purpose |
| --- | --- | --- |
| `url` | *(required)* | Target base URL (`https://...`, or `http://...` for local tests). |
| `extra_paths` | `''` | Comma- or newline-separated extra paths to probe. |
| `entity_kind` | `sylphx` | Entity isolation profile: `sylphx` or `independent` (`white-label` / `non-sylphx` / `external`). |
| `sitemap_max` | `12` | Deterministic sample size from `/sitemap.xml` or `<sitemapindex>` (`0` disables crawl). |
| `sitemap_path` | `/sitemap.xml` | Sitemap path on the target origin. |
| `sitemap_optional` | `false` | Skip sitemap crawling instead of failing when the sitemap returns HTTP 404. |
| `check_llms_txt` | `false` | Also probe `/llms.txt` and enforce status, headers, and non-empty body. |
| `check_metrics` | `true` | Probe `/metrics` and fail on HTTP 200 or Prometheus exposition markers (`# HELP`, `# TYPE`, `go_goroutines`, `process_cpu_seconds_total`). |
| `check_sourcemap` | `false` | Probe discovered same-origin `.js`/`.mjs` `.map` twins (or `/assets/app.js.map`, `/main.js.map`) and fail on HTTP 200 valid Source Map JSON. |
| `require_request_id` | `false` | Require an opaque `x-request-id` response header for support-to-trace correlation. |
| `allow_retired_support_email` | `false` | Opt out of failing on legacy `support@sylphx.com` / `support@spiron.ai` strings. |
| `expected_status` | `'200'` | Comma-separated expected HTTP status codes for base and extra paths. |
| `max_s_maxage` | `86400` | Maximum allowed `s-maxage` seconds on HTML and Markdown responses. |
| `require_public_cache` | `false` | Require `public` bounded `Cache-Control` on the anonymous base URL. |
| `auth_negative` | `false` | Probe the base URL with `Cookie: session=oracle_probe` and forbid `public` / `s-maxage` caching. |
| `auth_cookie` | `session=oracle_probe` | Synthetic `Cookie` header sent when `auth_negative` is enabled. |
| `strict_envoy_headers` | `false` | Fail on exposed `x-envoy-*` or `server: envoy` headers; when `false`, report them as warnings. |
| `forbid_patterns` | `''` | Optional newline-separated case-insensitive regexes forbidden in response bodies. |
| `ndjson` | `false` | Emit one scrubbed `sylphx.wide_event.v1` JSON object per probe as NDJSON on stdout. |
| `service` | `''` | Optional `service` name emitted in `sylphx.wide_event.v1` events (defaults to target hostname). |
| `release_sha` | `''` | Optional `release_sha` emitted in `sylphx.wide_event.v1` events (falls back to `x-revision-sha` header). |
| `timeout` | `10` | Per-request timeout in seconds. |
| `concurrency` | `8` | Maximum concurrent HTTP probes. |

## Enforced invariants

1. **HTTP status & transport:** Base and extra paths match `expected_status`;
   sitemap XML, child sitemaps, and sampled sitemap URLs return HTTP 200 without
   transport errors or cross-origin sitemap entries.
2. **HSTS:** Every probed response includes `Strict-Transport-Security` with a
   positive `max-age`.
3. **Bounded caching & cookie safety:** HTML and Markdown responses forbid
   `s-maxage` above `max_s_maxage` (default 86400s). Any response with
   `Set-Cookie` alongside `public` or `s-maxage` fails. When `auth_negative` is
   enabled, the cookie probe must return private/non-shared caching (`private`,
   `no-store`, or `no-cache`) without `public` or `s-maxage`.
4. **Zero-knowledge boundaries & `/metrics` / `.js.map` guards:** Internal
   infrastructure headers, internal JSON fields (`imageDigest`, `podName`,
   `k8sNamespace`, `cellId`, `upstreamProvider`, control-plane symbols), leaked
   internal IDs (`agt_01`, `vlt_01`, `vit_01`, `org_fs01`, `prj_fs01`), raw
   panic/stack traces (`panicked at`, `thread '...' panicked`, Python
   tracebacks), engine identity strings (`keel: present health`), SQL errors,
   and retired support addresses (`support@sylphx.com`, `support@spiron.ai`)
   fail. With `check_metrics: true`, `/metrics` must refuse (`401`/`403`/`404`)
   and never return HTTP `200` or Prometheus exposition markers. With
   `check_sourcemap: true`, discovered same-origin `.js`/`.mjs` `.map` twins
   must not return HTTP `200` valid Source Map JSON. Exposed `x-envoy-*` and
   `server: envoy` headers warn by default and fail when
   `strict_envoy_headers: true`. With `require_request_id: true`, responses must
   include an opaque `x-request-id` header.
5. **Cross-entity isolation:** Forbids retired or internal cross-entity strings
   (`mark.sylphx.com`, `trading as Sylphx Money`, `cname.sylphx.com`,
   `urn:sylphx:`, retired internal API hosts) everywhere; `entity_kind:
   independent` also forbids parent-brand leakage (`sylphx`, `GB502786295`,
   `anyagents`).
6. **Placeholder copy & SSR sanity:** Forbids common placeholder names
   (`Sarah Chen`, `Acme Corp`, `Lorem ipsum`, `Marcus Vance`, `Elena Rostova`)
   and requires HTML responses to be non-empty with a non-empty `<title>`.

## Machine-first `sylphx.wide_event.v1` NDJSON mode

Pass `--ndjson` (or `ndjson: true` in the reusable workflow) to emit one compact,
secret-scrubbed `sylphx.wide_event.v1` JSON object per probe on stdout containing
`schema`, `ts_utc`, `trace_id`, `span_id`, `request_id`, `service`, `url`,
`http_method`, `status_code`, `latency_ms`, `release_sha`, `weight`, `ok`,
`issues`, and `actuator_hint` (`none` | `auto_rollback` | `incident_packet`).

## Local CLI usage

```sh
python3 scripts/live_surface_oracle.py --url https://keelengine.dev/ --check-metrics --ndjson
python3 scripts/live_surface_oracle.py --url https://vozzy.ai/ --check-metrics --auth-negative --require-public-cache --ndjson
```

Machine-readable JSON (or `sylphx.wide_event.v1` NDJSON with `--ndjson`) is
written to stdout and a Markdown summary table is written to stderr (and
appended to `--summary-out` when set). Exit code is `0` when all checks pass,
`1` on any invariant breach, and `2` on invalid arguments.
