# Publish circuit breaker metrics to a project target

To publish policy commit share from an audit, set a project slug and a policy
share limit, and supply a credential authorized to update targets on that
project. Store the credential as a GitHub Actions secret; don't pass it as a
workflow input or a command-line argument.

```yaml
jobs:
  policy-churn:
    uses: SylphxAI/.github/.github/workflows/circuit-breaker-audit.yml@main
    with:
      max-policy-share: '5.0'
      target-project: infra-cells
    secrets:
      target-token: ${{ secrets.PROJECT_TARGETS_TOKEN }}
```

When calling the composite action directly, use the same `with` inputs and map
the secret to `PROJECT_TARGETS_TOKEN` in that step's `env`. For the script, use the
matching `--target-*` flags and provide the token via the environment.
Only run the publishing step from a trusted workflow, and configure the API
origin only from trusted configuration, never from pull request data.

- `target-api-url`: defaults to `https://spiron.ai`. HTTPS only; loopback HTTP
  (`localhost` or `127.0.0.1`) is accepted for tests. No redirects are followed.
- `target-key`: defaults to `policy_commit_share_pct`.
- `target-name`: defaults to `14d Policy Commit Share (<repo>)` for the
  default window; the label uses the GitHub repository when available.

The target receives the same one-decimal share as the audit report, the configured
limit, the observation timestamp, and the GitHub Actions run URL when available.
The local audit continues to enforce its limit on the unrounded share. If the
project is unset or the token is unset or empty, the audit skips publishing and
its output is unchanged. A configured push requires a numeric
`max-policy-share` and a single repository; otherwise it is skipped. JSON
(`target_push`) and the step summary report the push status without the server's
response body. Delivery failure does not change `fail-on-trip` behavior.
