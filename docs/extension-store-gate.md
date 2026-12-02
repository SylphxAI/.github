# Extension store gate

Run this action after packaging and before submitting the same ZIPs to a browser
store. It needs Bash and Python 3.9 or later and does not upload files.

```yaml
- name: Check extension store bundles
  uses: SylphxAI/.github/.github/actions/extension-store-gate@<full-commit-SHA> # main
  with:
    zip-paths: |
      dist/chrome-*.zip
      dist/firefox-*.zip
    allowed-permissions-file: .github/extension-permissions.json
```

## Permission allowlist

Commit the following JSON structure in the calling repository. Each list
allows exact strings, not broader patterns that happen to cover the same URLs.

```json
{
  "permissions": ["storage", "activeTab"],
  "host_permissions": ["https://api.example.com/*"],
  "content_script_matches": ["https://app.example.com/*"]
}
```

Or supply JSON arrays directly through `allowed-permissions`,
`allowed-host-permissions`, and `allowed-content-script-matches`. Do not mix the
file and inline forms. Omitted lists are empty. Required and optional
permissions share the same lists, including host patterns placed in MV2
permission arrays. A broad pattern such as `<all_urls>` or `*://*/*` needs its
own entry in each list where it is used. Use separate calls for browser builds
that should have different permission budgets.

## What fails the build

- No ZIP matches `zip-paths`, or a ZIP exceeds `max-zip-mib` (default 45 MiB).
  Put paths or globs on separate lines; `**` matches recursively.
- A packed root `manifest.json` is missing, is invalid JSON, lacks an integer
  `manifest_version` of 2 or 3, or declares a permission or match not on the
  corresponding list. `manifest-path` checks an unpacked manifest as well; it
  never replaces the check of what ships.
- A member at any depth is a source map or contains an `.env`, `.env.*`,
  `.DS_Store`, `.git`, `__MACOSX`, or `node_modules` path component.
- An `.onnx`, `.gguf`, `.safetensors`, `.pt`, or `.bin` file is larger than
  10 MiB uncompressed. Set `allow-large-weights: "true"` to allow larger weights.
- Optional `forbidden-strings` (one case-insensitive substring per line) appear
  in text files. The check covers common web and text extensions, including
  JSON, HTML, and JavaScript, and files without an extension. It scans literal
  decoded text, not escaped or encoded representations of the strings, and
  reports the file without printing the matching text.

## Firefox lint

Add a pinned `web-ext` version to the caller's lockfile and put its binary on
`PATH` (for example, add `$GITHUB_WORKSPACE/node_modules/.bin` to `$GITHUB_PATH`
in a previous step after installing dependencies). Use a version that supports
packed ZIP input, such as `web-ext@10.8.0`. The action does not install packages.

Add these inputs to enable linting:

```yaml
run-web-ext-lint: "true"
firefox-zip-paths: dist/firefox-*.zip
```

Firefox ZIPs also get the size, manifest, and file checks, even if they are not
listed in `zip-paths`. The action fails if no Firefox ZIP matches, the linter is
missing or fails, or the report contains errors. Warnings alone pass.
