# Live surface oracle

Run post-deploy HTTP verification against a live production URL without external
Python dependencies or browser spin-up. The reusable workflow probes the base
URL, optional extra paths, optional `/llms.txt`, an optional
authenticated-negative `Cookie` request, and a deterministic spread of sitemap
URLs concurrently.

## Calling the reusable workflow

Enterprise repositories call `.github/workflows/live-surface-oracle.yml@main`
after deployment completes:

```yaml
jobs:
  live-surface-oracle:
    needs: deploy
    uses: SylphxAI/.github/.github/workflows/live-surface-oracle.yml@main
    with:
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
| `expected_status` | `'200'` | Comma-separated expected HTTP status codes for base and extra paths. |
| `max_s_maxage` | `86400` | Maximum allowed `s-maxage` seconds on HTML and Markdown responses. |
| `require_public_cache` | `false` | Require `public` bounded `Cache-Control` on the anonymous base URL. |
| `auth_negative` | `false` | Probe the base URL with `Cookie: session=oracle_probe` and forbid `public` / `s-maxage` caching. |
| `auth_cookie` | `session=oracle_probe` | Synthetic `Cookie` header sent when `auth_negative` is enabled. |
| `strict_envoy_headers` | `false` | Fail on exposed `x-envoy-*` or `server: envoy` headers; when `false`, report them as warnings. |
| `forbid_patterns` | `''` | Optional newline-separated case-insensitive regexes forbidden in response bodies. |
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
4. **Zero-knowledge boundaries:** Internal infrastructure headers, internal JSON
   fields (`imageDigest`, `podName`, `k8sNamespace`, `cellId`,
   `upstreamProvider`, control-plane symbols), raw stack traces, and SQL errors
   fail. Exposed `x-envoy-*` and `server: envoy` headers warn by default and
   fail when `strict_envoy_headers: true`.
5. **Cross-entity isolation:** Forbids retired or internal cross-entity strings
   (`mark.sylphx.com`, `trading as Sylphx Money`, `cname.sylphx.com`,
   `urn:sylphx:`, retired internal API hosts) everywhere; `entity_kind:
   independent` also forbids parent-brand leakage (`sylphx`, `GB502786295`,
   `anyagents`).
6. **Placeholder copy & SSR sanity:** Forbids common placeholder names
   (`Sarah Chen`, `Acme Corp`, `Lorem ipsum`, `Marcus Vance`, `Elena Rostova`)
   and requires HTML responses to be non-empty with a non-empty `<title>`.

## Local CLI usage

```sh
python3 scripts/live_surface_oracle.py --url https://keelengine.dev/
python3 scripts/live_surface_oracle.py --url https://vozzy.ai/ --auth-negative --require-public-cache
```

Machine-readable JSON is written to stdout and a Markdown summary table is
written to stderr (and appended to `--summary-out` when set). Exit code is `0`
when all checks pass, `1` on any invariant breach, and `2` on invalid arguments.
