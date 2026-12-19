# Read private npm packages

In the caller's web or build job from [app-fast-ci](../../../docs/app-fast-ci.md),
keep the existing runner, conditions and timeout. After checkout and tool setup:

~~~yaml
permissions: { contents: read, packages: read }
steps:
  # ... checkout and tool setup ...
  - uses: SylphxAI/.github/.github/actions/setup-private-npm@main
  - run: bun install --frozen-lockfile
~~~

Grant the consuming repository Actions read access in the package settings.
The job token reads @sylphxai/* from https://npm.pkg.github.com without a
per-package secret. Keep plan permissions unchanged; never put this on io.
Use only trusted scope and registry-url inputs. For another registry, override
token with a read-only credential for that host, not the GitHub job token.

Bun reads $HOME/.npmrc directly. npm and pnpm also get that path via
NPM_CONFIG_USERCONFIG. Avoid conflicting project .npmrc settings. The file
contains the credential (0600); use a trusted, disposable runner home and
never cache or upload it. Later steps running as that user can read it.
