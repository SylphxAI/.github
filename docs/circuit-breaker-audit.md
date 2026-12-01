# Publish Circuit Breaker metrics to Spiron

Set a project slug, a policy share limit, and a Spiron Bearer credential to
publish the policy commit share from an audit. The credential must be authorized
to update targets on that project. Store it as a GitHub Actions secret; don't
pass it as a workflow input or a command-line argument.

```yaml
jobs:
  policy-churn:
    uses: SylphxAI/.github/.github/workflows/circuit-breaker-audit.yml@main
    with:
      max-policy-share: '5.0'
      spiron-project: infra-cells
    secrets:
      spiron-token: ${{ secrets.SPIRON_TOKEN }}
```

When calling the composite action directly, use the same `with` inputs and map
the secret to `SPIRON_TOKEN` in that step's `env`. When calling the script,
use the matching `--spiron-*` flags and provide the token via the environment.
Only run the publishing step from a trusted workflow, and configure the API
origin only from trusted configuration, never from pull request data.

- `spiron-url`: defaults to `https://spiron.ai`. HTTPS only; loopback HTTP
  (`localhost` or `127.0.0.1`) is accepted for tests. No redirects are followed.
- `spiron-target-key`: defaults to `policy_commit_share_pct`.
- `spiron-target-name`: defaults to `14d Policy Commit Share (<repo>)` for the
  default window; the label uses the GitHub repository when available.

The target receives the same one-decimal share as the audit report, the configured
limit, the observation timestamp, and the GitHub Actions run URL when available.
The local audit continues to enforce its limit on the unrounded share. No project
or no token means no request or output change. A configured push requires a numeric
`max-policy-share` and a single repository; otherwise it is skipped. JSON
(`spiron_push`) and the step summary report the push status without the server's
response body. Delivery failure does not change `fail-on-trip` behavior.
