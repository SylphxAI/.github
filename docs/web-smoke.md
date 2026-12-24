# Keel web smoke

One check for every Keel title: its packed web build is opened in headless Chrome and has to show
what a player needs to see while it loads, and then come up. It is the `web-smoke` check run that
the [Keel repin bot](keel-repin.md) requires before it merges a repin.

The check itself is Keel's (`scripts/browser_smoke.py`, from the title's own `KEEL_PIN`). The
`web-smoke` action here fetches that script, installs Chrome for Testing, serves the pack as a static
host does (Keel's `static_host.py`, so the pack's `_headers` and Content Security Policy apply) and runs
three checks, always all. The host and both browser checks use the pack's `<base href>` path
(`/` when absent), so a title packed with a non-root `[web] base` is checked where its assets live.
A host startup failure includes its output in the job log, including an unsupported option from an
older Keel pin:


| Check | Passes when |
| --- | --- |
| `slow-3g-splash` | a cold load (empty cache) on Chrome's "Slow 3G" (400 ms round trip, 400 kbit/s) paints the title's splash within 1 s, the splash holds the title's name, shows no failure, and its progress bar then moves. This is the web boot standard: no black page while the title downloads. |
| `boot` (`--live`) | the title draws a ready frame (`data-keel-ready`) within 10 s after merge or in a live/manual check (60 s functional ceiling for pull requests and merge groups) with no boot failure, the console holds no error (a panic, an uncaught exception, a failed request), no synchronous wasm instance, large module compile or XHR on the main thread, and, with `tap`, one touch tap on that control changes the accessibility mirror. A black screen never gets a ready frame, so it fails here. |
| `served-q11` | every wasm module in the pack that has a precompressed `<file>.br` beside it is within 3 % of brotli quality 11 of the module (served/q11 at most 1.03), and the copy decodes to the module. This is what a host with brotli_static, or a worker that serves the `.br` copies, sends to `Accept-Encoding: br`; a host that compresses on the fly sends about 1.25. A module with no `.br` copy is reported, and fails only with `require-precompressed: "true"`. |
| `first-load` (with `first-load-baseline`) | the cold first page's requested pack files stay within the title's recorded compressed bytes plus 2%, and its recorded baseline has not increased from the PR/merge-group base. A material reduction requires a lower record. |

The browser is a runner's headless Chrome on a software GPU, not a phone: it proves a title shows a
splash and starts and answers a touch, not how fast it draws. Frame times are judged on devices.

## Pre-merge ready-frame quarantine

The 24-hour title run census ending **2026-11-03 10:38 UTC** found **two** exact
`no ready frame within 10 s` failures across **two titles**: Pinpoint
[merge group 41588225071/job125761198100](https://github.com/Cubeage/pinpoint-keel/actions/runs/41588225071/job/125761198100)
and Dearhouse
[pull request 41590760703/job125766703629](https://github.com/Cubeage/dearhouse-keel/actions/runs/41590760703/job/125766703629).
Both used headless Chrome153.0.8010.52/SwiftShader, 390×844 DPR1 touch, with
WebGPU and no reported boot/console error. This is a common observed failure,
not proof that either pack finishes at 60 s or that runner load caused it.

The shared action uses a **60 s functional ready-frame ceiling only for
`pull_request` and `merge_group`**. It does not retry. A never-ready or blank
boot, panic, console error, failed touch or byte-budget violation still fails.
Slow 3G splash and progress timing are unchanged. Push/post-merge and
manual/live checks keep the exact **10 s** default; a pre-merge success is not
a performance pass. Callers do not copy an event-based budget expression.

## Adopting it in a title

1. Copy [`workflow-templates/web-smoke.yml`](../workflow-templates/web-smoke.yml) to
   `.github/workflows/web-smoke.yml`, pin `SylphxAI/.github` to a reviewed commit, and replace its
   "Pack the web build" step with the steps the title's CI already uses to build the web pack
   (Keel CLI at `KEEL_PIN`, wasm-bindgen, wasm-opt, `keel pack --profile web`). The action judges the
   directory those steps wrote (`pack-dir`).
2. Keep the job named `web-smoke`: the job name is the check run name, and the repin bot's `settle`
   step requires a check run of exactly that name.
3. Add `web-smoke.yml` to the repin workflow's `ci-workflows` so the bot starts it on the repin branch
   (the workflow lists `workflow_dispatch`, as the template does).
4. Add `web-smoke` to the repository's required checks, or call the file from
   `.github/workflows/ci.yml` (it declares `on: workflow_call`) and list the
   calling job in `ci-ok`'s `needs:`: `ci-ok` needs only `ci.yml`'s jobs, so a check required on its own
   - or called but not needed by `ci-ok` - is admitted while it is still
   pending and a run that finishes after `ci-ok` is never seen. Where the smoke
   should not gate the merge, keep it standalone and carry
   `# optimistic-merge: gate-external`.

The starter expects `KEEL_READER_APP_ID` and `KEEL_READER_APP_KEY`. Map these to the caller’s
read-only App installation for `SylphxAI/keel`. The action requires a self-hosted runner.
The starter explicitly sets an empty `offline-dependencies` list; any localhost-only exceptions
belong in the title’s own workflow and are not proof of live authentication.

## Inputs

| Input | Default | |
| --- | --- | --- |
| `pack-dir` | required | Directory `keel pack --profile web` wrote. It must hold `index.html`. |
| `reader-app-id`, `reader-app-key` | required | The read-only App for the Keel repository. |
| `keel-ref` | the revision in `keel-pin-file` | Keel revision whose scripts judge the pack. Set a newer one to hold an older title to a newer standard. |
| `keel-pin-file` | `KEEL_PIN` | Where the title's pin is. |
| `slow-3g-splash` | `true` | `false` only for a title whose Keel has no web boot standard yet and is being repinned. With `true`, Keel scripts older than the standard fail the check with a message that says so. |
| `splash-budget-ms` | `1000` | First contentful paint budget on Slow 3G. |
| `tap` | empty | Accessibility-mirror id of the start control to touch-tap once. |
| `viewport` | `390x844,touch` | Boot check viewport. |
| `budget-s` | `10` | Ready-frame seconds after merge or for a live/manual check; unchanged Slow 3G progress budget. Pull requests and merge groups use at least 60 s for functional boot on SwiftShader, without retrying. |
| `ignore-console` | empty | Console errors to ignore, one regular expression per line. Empty: a failed request, a CORS block, a panic or an uncaught exception fails the check. |
| `offline-endpoint` | empty | On Keel revisions with `--offline-endpoint`, abort fetch/XHR to this HTTPS host and path locally during live checks, including preflight. Use an exact path (a trailing slash selects a subtree). This neither grants network access nor adds console exceptions. Set `offline-dependencies: ""` to remove the legacy regex exception. |
| `offline-dependencies` | `api\.cubeage\.com/cubeage\.v1\.AuthService/` | Endpoints the title calls at boot that the smoke cannot reach, one regular expression per line. The pack is served from `127.0.0.1`, which the Cubeage API does not allow as an origin, so the guest sign-in is CORS-blocked; a network or CORS failure naming one is skipped and listed in the output. A 5xx, a console error from the title, any other endpoint and a missing frame still fail. Setting it replaces the default (list the default too to add an entry); empty means none. |
| `max-served-ratio` | `1.03` | Largest served/q11 a wasm module may have. |
| `require-precompressed` | `false` | `true` fails a wasm module that has no precompressed `.br` copy in the pack. Run the title's precompress step before the action, then set it. |
| `chrome-version` | pinned in `action.yml` | Chrome for Testing version; cached in the runner's tool cache. |
| `live-url` | empty | The deployed title's host. When set, the action reads `<live-url>/VERSION.json` and records its `keel` field, the Keel commit the live pack was built with. |
| `expect-keel` | empty | With `live-url`: the full Keel commit the live title must run. A missing `keel` field (absent, `unknown`, unreadable) or another commit fails the check. Empty: record only. |

Outputs: `keel-ref`, the Keel revision used, and `live-keel`, the live title's `keel` commit (empty when
`live-url` is empty or the title names none). A run writes its verdict to the job summary.

## First-load byte baseline

Set `first-load-baseline` to the title's JSON file, relative to the workspace,
and `first-load-base` to `${{ github.event.pull_request.base.sha ||
github.event.merge_group.base_sha || '' }}`. Check out the title with
`fetch-depth: 0` so that commit is available. The check is part of the same
`web-smoke` verdict; call that workflow from `ci.yml` and include its calling
job in `ci-ok`'s `needs` on both pull requests and merge groups.

```json
{"version": 1, "brotli_bytes": 123456}
```

The number above is an example. Seed the real number from the title's own CI
pack: the first adoption run fails with a proposed baseline, which is available
at the action's `first-load-candidate` output. Commit that file and rerun. Initial
adoption must equal the measurement. Later increases to the baseline fail,
including a PR that raises both the pack's size and its baseline. The fixed 2%
tolerance matches Keel's existing pack-module tolerance; it never increases the
recorded baseline. If measured bytes fall more than that tolerance, commit the
new lower candidate. The check passes once the lower record is present.

The cold boot's browser request report selects the files. Count each requested
pack file once: HTML, JavaScript, WASM, CSS, fonts, images and data, at Brotli
quality 11 with a 24-bit window, matching the existing first-load pack report.
This is a deterministic compressed-body budget for the built pack, not CDN
telemetry or HTTP header bytes. The separate `served-q11` check judges actual
WASM sidecars. Unrequested assets and on-demand compute modules stay outside
the initial budget. An eagerly fetched asset counts even if the app never
uses it. External API responses are listed separately because they are outside
the built pack. Missing local files, failed boots or absent request evidence
fail; use a `keel-ref` whose browser report includes `requests`.

No tap is included in that report. A configured `tap` still runs in a separate
session, so opening a game scene cannot inflate the first-page record. The
existing Slow 3G first-contentful-paint and ready-frame budgets still run, and
the byte report carries the existing `first_frame_s` measurement.

Upload both `first-load-report` (per-file sizes, measured total and verdict)
and `first-load-candidate` with `if: always()` so a failing run is reviewable.
These are action outputs containing paths. `allow-host` accepts additional
boot API hosts, one per line, for newer Keel scripts' request admission; it
does not ignore their errors.

## When it is red

- `the splash painted after N ms` or `nothing painted`: the page waits for script or wasm before it
  paints, or the HTML has no splash. Fix the title's pack or repin to a Keel with the boot shell.
- `the page has no #keel-splash`: the pack predates the web boot standard. Repin.
- `no ready frame`: the title did not present within that check's ceiling; this alone does not
  distinguish slow software rendering from a broken boot. Read the renderer, console and boot status.
  A boot failure, panic or console error remains a failure at either ceiling.
- `served/q11 ... over the bound` or `no precompressed ... .br`: the pack's brotli copy of a wasm module is weaker than quality 11, or missing. Re-run the title's precompress step at quality 11 (`lgwin` 24) and point the host at the copies.
- A console error: a panic, an exception or a failed request on the page.

Nothing here edits the title: a red check is a title to fix, not a check to skip. If the smoke itself is
broken (Chrome download down, a Keel script change), fix it here or pin `keel-ref` to the last good Keel.

## Maintaining

`web_smoke.py` (next to the action) holds the logic and `tests/test_web_smoke.py` covers it with a
stand-in Keel `scripts/` directory. The Chrome for Testing version moves on purpose, in one place.
