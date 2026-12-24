"""HQ #587: verify literal coverage, production scope and committed ranges."""
import hashlib
import json
from pathlib import Path
import unittest
from test_stack_conformance import GitTest, ROOT, WithoutSources, sc

hq = sc.platform_ratchets
APP = "SylphxAI/viszy.ai"
ENGINE = "SylphxAI/sylphx"
APP_PATH = "src/ai.ts"
ENGINE_PATH = "crates/engine/src/lib.rs"
URL = "https://api.openai.com/v1"


def findings(path, text, *, engine=False):
    return [(line, rule) for line, rule, _ in hq.findings(
        path, text, set(range(1, text.count("\n") + 2)), sc.architecture, engine=engine)]


class PlatformRatchetsTest(unittest.TestCase):
    def test_all_direct_and_retired_destinations(self):
        urls = [f"https://{host}/v1" for host in hq.PROVIDER_HOSTS] + list(hq.SPLIT_HOSTS)
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(findings(APP_PATH, f'const base = "{url}";\n'), [(1, hq.APP_RULE)])
        self.assertEqual(findings("scripts/publish.sh", f'curl {URL}/media\n'), [(1, hq.APP_RULE)])

    def test_exact_hosts_comments_csp_and_sylphx_routing(self):
        for path, text in (
            (APP_PATH, f'// fetch("{URL}");\n/* https://api.data.sylphx.com */\n'),
            (APP_PATH, f'const headers = {{ "Content-Security-Policy": "connect-src \'self\' {URL}" }};\n'),
            (APP_PATH, f'const csp = "connect-src {URL}";\n'),
            (APP_PATH, f'headers.set("Content-Security-Policy", "{URL}");\n'),
            (APP_PATH, 'const base = "https://api.sylphx.com/v1";\n'),
            (APP_PATH, 'const base = "https://api.openai.com.example.net/";\n'),
            (APP_PATH, 'const base = "https://sub.api.data.sylphx.com/";\n'),
            ("scripts/check.sh", f'curl https://api.sylphx.com # {URL}\n'),
            ("src/route.lua", f'-- {URL}\n'),
            ("src/route.py", f'"""See {URL}."""\n'),
        ):
            with self.subTest(path=path, text=text):
                self.assertEqual(findings(path, text), [])
        code = f'const headers = {{ "Content-Security-Policy": "connect-src {URL}" }}; fetch("{URL}");\n'
        self.assertEqual(findings(APP_PATH, code), [(1, hq.APP_RULE)])

    def test_all_privilege_identifiers_and_brand_slugs(self):
        names = ("INTERNAL_ORG", "APPS_DOGFOOD_NAMESPACE", "MONEY_DOGFOOD", "EXEMPT_ORG",
                 "BYPASS_BILLING", "FREE_ORG", "FIRST_PARTY_ORG", "PRIVILEGED_ORG")
        brands = ("epiow", "ozyrix", "cubeage", "hkmt", "mahjong", "luzzy", "viszy", "pixzy", "tachyn",
                  "tryit", "karozy", "nutri", "hypoidea", "sunbreak", "puzzled")
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(findings(ENGINE_PATH, f'const {name}: &str = "group";\n', engine=True),
                                 [(1, hq.ENGINE_RULE)])
        for slug in brands:
            with self.subTest(slug=slug):
                self.assertEqual(findings(ENGINE_PATH, f'if tenant == r#"{slug}"# {{ grant(); }}\n', engine=True),
                                 [(1, hq.ENGINE_RULE)])
        self.assertEqual(findings(ENGINE_PATH, 'use epiow::internal;\n', engine=True), [(1, hq.ENGINE_RULE)])

    def test_engine_test_items_and_adjacent_production(self):
        code = ('//! The INTERNAL_ORG flag belonged to "pixzy".\n'
                '/* /* nested comment */ const INTERNAL_ORG: &str = "pixzy"; */\n'
                '#[cfg(test)] mod test { const INTERNAL_ORG: &str = r#"luzzy"#; }\n'
                '#[cfg ( test )] const INTERNAL_ORG: &str = "viszy";\n'
                '#[cfg(test)] use epiow::fixture;\n'
                '#[test] fn shim() { assert_eq!("karozy", tenant()); }\n'
                'mod test_helpers { #![cfg(test)] const INTERNAL_ORG: &str = "pixzy"; }\n'
                'const DEFAULT: &str = "INTERNAL_ORG";\n'
                'const HOST: &str = "https://example.net/pixzy-guide";\n'
                'const PRODUCTION: &str = "pixzy";\n')
        self.assertEqual(findings(ENGINE_PATH, code, engine=True), [(10, hq.ENGINE_RULE)])
        self.assertEqual(findings(ENGINE_PATH, '#![cfg(test)]\nconst INTERNAL_ORG: &str = "pixzy";', engine=True), [])
        self.assertEqual(findings(ENGINE_PATH, '#[cfg(not(test))]\nconst INTERNAL_ORG: &str = "pixzy";', engine=True),
                         [(2, hq.ENGINE_RULE)])

    def test_current_immutable_capabilities_are_not_baseline_entitlements(self):
        with sc.Tree(str(ROOT), "HEAD") as tree:
            profile = sc.adoption.source_profile(tree)
            self.assertEqual(sc.adoption.load_registry()["profiles"][sc.adoption.profile_id(profile)], profile)
            for path in (sc.adoption.PREFIX + "platform_ratchets.py", "policy/architecture-repositories.json"):
                self.assertEqual(profile["sources"][path], hashlib.sha256(tree.read(path).encode()).hexdigest())
            with self.assertRaisesRegex(ValueError, "product scope catalog missing"):
                sc.adoption.source_profile(WithoutSources(tree, "policy/architecture-repositories.json"))
        rules = {hq.APP_RULE, hq.ENGINE_RULE, hq.CRATON_RULE, hq.CONTAMINATION_RULE,
                 hq.OBSERVABILITY_SDK_RULE, hq.SILENT_SWALLOW_RULE, hq.CONFLICT_SWALLOW_RULE,
                 hq.MIGRATION_STATE_RULE, hq.INFRA_WORKLOAD_RULE,
                 sc.architecture.deployment_ratchets.CRONJOB_BOUNDS_RULE,
                 sc.architecture.deployment_ratchets.OPT_OUT_TTL_RULE}
        self.assertTrue(rules <= set(profile["rules"]))
        self.assertTrue(rules.isdisjoint(sc.adoption.current_rules()))

    def test_hq669_contamination_unit_positives_boundaries_and_exemptions(self):
        scan = lambda path, text, repo="OzyrixLtd/website": [
            (line, rule, reason) for line, rule, reason in hq.contamination_findings(
                path, text, set(range(1, text.count("\n") + 2)), sc.architecture, repository=repo,
            )
        ]
        # All 5 forbidden patterns caught on newly added lines in production/app/config/doc files.
        positives = (
            ("src/client.ts", 'const base = "https://api.data.sylphx.com/v1";\n', "SylphxAI/anyagents", "api.data.sylphx.com"),
            ("crates/api/src/email.rs", 'pub const BASE: &str = "https://api.events.sylphx.com/v1";\n', "OzyrixLtd/website", "api.events.sylphx.com"),
            ("README.md", "![Ozyrix](https://mark.sylphx.com/api/v1/mark/hero.svg)\n", "OzyrixLtd/website", "mark.sylphx.com"),
            ("docs/custom-domains.md", "Point your CNAME to `cname.sylphx.com`.\n", "EpiowAI/epiow", "cname.sylphx.com"),
            ("src/routes/terms.tsx", 'export const legal = "Cubeage Limited trading as Sylphx Money";\n', "Cubeage/hk-mahjong-tycoon", "trading as Sylphx Money"),
            ("public/index.html", '<img src="//mark.sylphx.com/logo.svg">\n', "SylphxAI/keel-website", "mark.sylphx.com"),
            (".env.example", "DATA_URL=https://api.data.sylphx.com/v1\n", "SylphxAI/sylphx", "api.data.sylphx.com"),
            ("Dockerfile", "ENV EVENTS_URL=https://api.events.sylphx.com\n", "SylphxAI/karaoke", "api.events.sylphx.com"),
            ("docs/quickstart.md", 'export DATA_URL="https://api.data.sylphx.com/v1"\n', "SylphxAI/sylphx", "api.data.sylphx.com"),
            ("config/domains.json", '{"target": "cname.sylphx.com."}\n', "SylphxAI/karaoke", "cname.sylphx.com"),
        )
        for path, text, repo, expected in positives:
            with self.subTest(path=path, repo=repo, expected=expected):
                self.assertTrue(hq.contamination_path(path))
                rows = scan(path, text, repo)
                self.assertEqual([(l, r) for l, r, _ in rows], [(1, hq.CONTAMINATION_RULE)])
                self.assertIn(expected, rows[0][2])

        # Exact hostname boundary non-matches, comments, inline Rust tests, denylists,
        # negative assertions, doc prohibitions, CSP for retired split hosts, and compiler output.
        negatives = (
            ("src/client.ts", 'const ok = "https://api.sylphx.com/v1";\n', "OzyrixLtd/website"),
            ("src/client.ts", 'const ok = "https://sub.api.data.sylphx.com/";\n', "OzyrixLtd/website"),
            ("src/client.ts", 'const ok = "https://api.data.sylphx.com.example/";\n', "OzyrixLtd/website"),
            ("src/client.ts", 'const ok = "https://notmark.sylphx.com/";\n', "OzyrixLtd/website"),
            ("src/client.ts", '// https://api.data.sylphx.com and mark.sylphx.com\n', "OzyrixLtd/website"),
            (".env.example", "# DATA_URL=https://api.data.sylphx.com/v1\n", "SylphxAI/sylphx"),
            ("public/page.html", "<!-- https://mark.sylphx.com -->\n", "OzyrixLtd/website"),
            ("crates/app/src/lib.rs", '#[cfg(test)]\nmod tests {\n  const X: &str = "api.data.sylphx.com";\n}\n', "OzyrixLtd/website"),
            ("crates/app/src/lib.rs", 'const FORBIDDEN_HOSTS: &[&str] = &[\n  "api.data.sylphx.com",\n  "api.events.sylphx.com",\n  "mark.sylphx.com",\n  "cname.sylphx.com",\n];\n', "OzyrixLtd/website"),
            ("src/validate.ts", 'const BANNED_PHRASES = new Set([\n  "trading as Sylphx Money",\n]);\n', "EpiowAI/epiow"),
            ("src/validate.ts", 'expect(html).not.toContain("mark.sylphx.com");\n', "OzyrixLtd/website"),
            ("crates/app/src/check.rs", 'assert!(!body.contains("api.data.sylphx.com"));\n', "SylphxAI/anyagents"),
            ("crates/app/src/check.rs", 'if host == "api.events.sylphx.com" { return Err("retired"); }\n', "SylphxAI/anyagents"),
            ("scripts/verify.py", 'assert "cname.sylphx.com" not in output\n', "Cubeage/cubeage-platform"),
            ("docs/policy.md", "Never use `api.data.sylphx.com`, `api.events.sylphx.com`, `mark.sylphx.com`, `cname.sylphx.com`, or `trading as Sylphx Money`.\n", "EpiowAI/epiow"),
            ("src/headers.ts", 'const h = {"Content-Security-Policy": "connect-src https://api.events.sylphx.com"};\n', "SylphxAI/viszy.ai"),
            ("src/proto.rs", '// @generated by buffa-codegen. DO NOT EDIT.\nconst X: &str = "api.data.sylphx.com";\n', "SylphxAI/sylphx"),
        )
        for path, text, repo in negatives:
            with self.subTest(negative_path=path, text=text[:40]):
                self.assertEqual(scan(path, text, repo), [])

        # Active markdown image/link still fails even if line contains a prohibition word.
        self.assertEqual(
            len(scan("README.md", "Never miss ![Ozyrix](https://mark.sylphx.com/hero.svg)\n", "OzyrixLtd/website")),
            1,
        )
        # Denylist only covers its own binding; an adjacent real violation on the next line is still caught.
        mixed = 'const FORBIDDEN_HOSTS = ["api.data.sylphx.com"];\nconst API = "https://api.data.sylphx.com";\n'
        self.assertEqual([(l, r) for l, r, _ in scan("src/api.ts", mixed, "SylphxAI/anyagents")],
                         [(2, hq.CONTAMINATION_RULE)])
        # Legacy compat shims are NOT exempt as denylists.
        self.assertEqual(len(scan("src/api.ts", 'const LEGACY_DATA_URL = "https://api.data.sylphx.com";\n', "SylphxAI/anyagents")), 1)

        # Exempt path categories: tests, fixtures, ratchet self-defs, historical ADRs/changelogs/migrations, guards.
        for exempt_path in (
            ".github/actions/stack-conformance/platform_ratchets.py",
            ".github/stack-departures.txt",
            "docs/stack-conformance.md",
            "apps/web/tests/cross-promo.test.ts",
            "crates/api/src/tests.rs",
            "tests/test_platform_ratchets.py",
            "fixtures/legacy.ts",
            "docs/adr/001-domains.md",
            "docs/ADR-012-migration.md",
            "CHANGELOG.md",
            "HISTORY.md",
            "drizzle/0037_canonical_data_object_urls.sql",
            "services/auth/atlas/migrations/202608260003_data.sql",
            "scripts/audit-legacy-api-hostnames.ts",
            "src/security/deny_list.ts",
            "contracts/generated/registry.json",
            "Cargo.lock",
        ):
            with self.subTest(exempt_path=exempt_path):
                self.assertFalse(hq.contamination_path(exempt_path))

        # Exact legitimate owner exemptions vs cross-org/cross-product enforcement.
        self.assertEqual(scan("crates/domains.rs", 'pub const CNAME: &str = "cname.sylphx.com";\n', "SylphxAI/sylphx"), [])
        self.assertEqual(scan("infra/dns.json", '{"content": "cname.sylphx.com"}\n', "SylphxAI/infra"), [])
        self.assertEqual(len(scan("src/dns.ts", 'const CNAME = "cname.sylphx.com";\n', "SylphxAI/anyagents")), 1)
        self.assertEqual(scan("web/open-source/page.tsx", 'const url = "https://mark.sylphx.com/";\n', "SylphxAI/sylphx"), [])
        self.assertEqual(scan("profile/README.md", "[Mark](https://mark.sylphx.com)\n", "SylphxAI/.github"), [])
        self.assertEqual(len(scan("templates/README.md", "[Mark](https://mark.sylphx.com)\n", "SylphxAI/.github")), 1)
        self.assertEqual(scan("src/terms.tsx", 'const n = "Sylphx Limited trading as Sylphx Money";\n', "SylphxAI/sylphx"), [])
        self.assertEqual(len(scan("src/terms.tsx", 'const n = "Epiow trading as Sylphx Money";\n', "EpiowAI/epiow")), 1)
        self.assertEqual(len(scan("src/terms.tsx", 'const n = "Spiron trading as Sylphx Money";\n', "SylphxAI/anyagents")), 1)
        # Non-group external repositories are not governed by the 4-org ratchet.
        self.assertEqual(scan("README.md", "https://api.data.sylphx.com\n", "external/repo"), [])

    def test_hq682_observability_sdk_unit_positives_negatives_and_scope(self):
        scan_obs = lambda path, text, old="": [
            (line, rule, reason) for line, rule, reason in hq.observability_sdk_findings(
                path, text, old, set(range(1, text.count("\n") + 2)),
            )
        ]
        # Repo classification: app repos across all 4 orgs vs NON_APPS and external repos.
        for repo in ("SylphxAI/viszy.ai", "SylphxAI/luzzy", "SylphxAI/karaoke", "SylphxAI/tryit",
                     "EpiowAI/epiow", "OzyrixLtd/website", "Cubeage/cubeage-platform", "Cubeage/hk-mahjong-tycoon"):
            self.assertTrue(hq.observability_app_repository(repo), repo)
        for repo in ("SylphxAI/sylphx", "SylphxAI/anyagents", "SylphxAI/keel", "SylphxAI/craton",
                     "SylphxAI/.github", "SylphxAI/infra", "SylphxAI/cloud", "external/app"):
            self.assertFalse(hq.observability_app_repository(repo), repo)

        # All required JS/TS SDKs in package.json (including npm aliases and devDependencies).
        js_sdks = (
            "@sentry/browser", "@sentry/nextjs", "@sentry/node", "posthog-js", "posthog-node",
            "@datadog/browser-rum", "dd-trace", "newrelic", "bugsnag", "@bugsnag/js",
            "logrocket", "mixpanel", "mixpanel-browser", "amplitude", "@amplitude/analytics-browser",
            "@vercel/analytics", "@vercel/speed-insights",
        )
        for sdk in js_sdks:
            with self.subTest(js_sdk=sdk):
                pkg = json.dumps({"dependencies": {sdk: "^1.0.0"}}, indent=2) + "\n"
                rows = scan_obs("apps/web/package.json", pkg)
                self.assertEqual([(r[1], sdk in r[2]) for r in rows], [(hq.OBSERVABILITY_SDK_RULE, True)])
        alias_pkg = json.dumps({
            "devDependencies": {
                "err": "npm:@sentry/browser@^8.0.0",
                "ph": "npm:posthog-js@1.200.0",
            },
        }, indent=2) + "\n"
        alias_rows = scan_obs("package.json", alias_pkg)
        self.assertEqual(len(alias_rows), 2)
        self.assertIn("@sentry/browser", alias_rows[0][2])
        self.assertIn("posthog-js", alias_rows[1][2])

        # Cargo.toml SDKs (normal, workspace, renamed, target-specific).
        cargo_toml = (
            '[workspace.dependencies]\nsentry-tracing = "0.34"\n'
            '[dependencies]\nsentry = "0.34"\n'
            'tracker = { package = "posthog-rs", version = "0.3" }\n'
            '[target.\'cfg(unix)\'.dependencies]\ndatadog-tracing = "0.1"\n'
        )
        cargo_rows = scan_obs("crates/app/Cargo.toml", cargo_toml)
        self.assertEqual(len(cargo_rows), 4)
        self.assertTrue(all(r[1] == hq.OBSERVABILITY_SDK_RULE for r in cargo_rows))

        # pyproject.toml SDKs (PEP 621, optional, dependency-groups, uv, poetry).
        pyproject = (
            '[project]\nname = "app"\n'
            'dependencies = ["sentry_sdk[fastapi]>=2.0", "posthog>=3.0", "ddtrace==2.1"]\n'
            '[project.optional-dependencies]\nobs = ["newrelic>=9.0", "bugsnag"]\n'
            '[dependency-groups]\ndev = ["mixpanel>=4.0"]\n'
            '[tool.poetry.dependencies]\namplitude-analytics = "^1.0"\n'
        )
        py_rows = scan_obs("pyproject.toml", pyproject)
        self.assertEqual(len(py_rows), 7)

        # Clean manifests, comments, descriptions, and inherited deps (diff-scoped) pass.
        clean_pkg = json.dumps({
            "name": "app",
            "description": "Replaces @sentry/nextjs and posthog-js with Sylphx Observe",
            "scripts": {"check": "echo no datadog"},
            "dependencies": {"@opentelemetry/api": "^1.9.0", "@vercel/og": "^0.6.0", "zod": "^3.23.0"},
        }, indent=2) + "\n"
        self.assertEqual(scan_obs("package.json", clean_pkg), [])
        self.assertEqual(scan_obs("Cargo.toml", '# Do not use sentry or posthog\n[dependencies]\nserde_json = "1"\ntracing-opentelemetry = "0.28"\n'), [])
        self.assertEqual(scan_obs("pyproject.toml", '# Never add ddtrace\n[project]\ndependencies = ["fastapi>=0.115"]\n'), [])

        # Legacy inherited @sentry/* in Cubeage/cubeage-platform must not fail when unrelated deps change.
        old_cubeage = json.dumps({"dependencies": {"@sentry/browser": "10.71.0", "@sentry/nextjs": "^10.71.0"}}, indent=2) + "\n"
        new_cubeage_clean = json.dumps({"dependencies": {"@sentry/browser": "10.71.0", "@sentry/nextjs": "^10.71.0", "zod": "^3.23.0"}}, indent=2) + "\n"
        self.assertEqual(scan_obs("apps/web-public/package.json", new_cubeage_clean, old_cubeage), [])
        new_cubeage_bad = json.dumps({"dependencies": {"@sentry/browser": "10.71.0", "@sentry/nextjs": "^10.71.0", "posthog-js": "^1.200.0"}}, indent=2) + "\n"
        bad_rows = scan_obs("apps/web-public/package.json", new_cubeage_bad, old_cubeage)
        self.assertEqual(len(bad_rows), 1)
        self.assertIn("posthog-js", bad_rows[0][2])

        # Exempt non-app manifest directories.
        for exempt in ("tests/fixtures/package.json", "examples/demo/package.json",
                       "node_modules/pkg/package.json", "vendor/crate/Cargo.toml"):
            self.assertFalse(hq.observability_manifest_path(exempt), exempt)

    def test_hq682_silent_swallow_unit_positives_negatives_and_exemptions(self):
        scan_sw = lambda path, text: [
            (line, rule, reason) for line, rule, reason in hq.silent_swallow_findings(
                path, text, set(range(1, text.count("\n") + 2)), sc.architecture,
            )
        ]
        # JS/TS positives.
        js_positives = (
            "try { work(); } catch {}\n",
            "try { work(); } catch (err) {}\n",
            "try { work(); } catch (_) {}\n",
            "try { work(); } catch (err: unknown) {\n}\n",
            "try { work(); } catch {} finally { clean(); }\n",
            "try { work(); } catch { //\n}\n",
            "try { work(); } catch { /**/ }\n",
            "try { work(); } catch (/* unused */ e) {}\n",
            "p.catch(() => {});\n",
            "p.catch((err) => {});\n",
            "p.catch((err: unknown) => {});\n",
            "p.catch(e => {});\n",
            "p.catch(async () => {});\n",
            "p.catch(() => undefined);\n",
            "p.catch((e) => undefined);\n",
            "p.catch(() => void 0);\n",
            "p?.catch(() => {});\n",
            "p.catch(function() {});\n",
        )
        for src in js_positives:
            with self.subTest(js_positive=src.strip()):
                rows = scan_sw("src/client.ts", src)
                self.assertEqual([(r[0], r[1]) for r in rows], [(1, hq.SILENT_SWALLOW_RULE)])

        # JS/TS negatives (handled, commented best-effort, strings, comments, class method, generated).
        js_negatives = (
            "try { work(); } catch (err) { console.error(err); }\n",
            "try { work(); } catch { // ignore\n}\n",
            "try { work(); } catch { /* best-effort storage cleanup */ }\n",
            "try { work(); } catch {} // best-effort cleanup\n",
            "await output.cancel().catch(() => {\n  // Preserve original export error.\n});\n",
            "p.catch(() => undefined); // best-effort telemetry\n",
            "p.catch(() => fallbackValue);\n",
            "p.catch(() => null);\n",
            'const script = "try { localStorage.getItem(\'k\'); } catch {}";\n',
            "const tpl = `<script>try { x(); } catch {}</script>`;\n",
            "// try { x(); } catch {}\n",
            "class X { foo() {} catch() {} }\n",
            "// @generated by buffa-codegen. DO NOT EDIT.\ntry { x(); } catch {}\n",
        )
        for src in js_negatives:
            with self.subTest(js_negative=src.strip()):
                self.assertEqual(scan_sw("src/client.tsx", src), [])

        # Python positives.
        py_positives = (
            "try:\n    work()\nexcept: pass\n",
            "try:\n    work()\nexcept:\n    pass\n",
            "try:\n    work()\nexcept Exception:\n    pass\n",
            "try:\n    work()\nexcept (OSError, ValueError) as exc:\n    pass\n",
            "# unrelated comment above try\ntry:\n    work()\nexcept ValueError:\n    pass\n",
            "try:\n    work()\nexcept ValueError:\n    pass  #\n",
        )
        for src in py_positives:
            with self.subTest(py_positive=src.strip()):
                rows = scan_sw("scripts/worker.py", src)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][1], hq.SILENT_SWALLOW_RULE)

        # Python negatives (commented best-effort, non-pass body, string literals).
        py_negatives = (
            "try:\n    work()\nexcept BrokenPipeError:\n    pass  # remote closed pipe\n",
            "try:\n    work()\nexcept OSError:\n    # Best-effort temp cleanup.\n    pass\n",
            "try:\n    work()\nexcept ValueError:  # ignore malformed optional header\n    pass\n",
            "try:\n    work()\nexcept ValueError:\n    log.warning('bad')\n    pass\n",
            "try:\n    work()\nexcept ValueError:\n    return None\n",
            'DOC = """try:\n    x()\nexcept:\n    pass"""\n',
        )
        for src in py_negatives:
            with self.subTest(py_negative=src.strip()):
                self.assertEqual(scan_sw("scripts/worker.py", src), [])

        # Rust positives (Leo's 2 high-precision patterns).
        rs_positives = (
            "async fn f(r: Resp) { let _: Value = r.json().await.unwrap_or(Value::Null); }\n",
            "async fn f(r: Resp) { let _ = r.json::<Value>().await.unwrap_or(Value::Null); }\n",
            "async fn f(r: Resp) { let _ = r.json().await.unwrap_or(serde_json::Value::Null); }\n",
            "async fn f(r: Resp) {\n    let _ = r\n        .json()\n        .await\n        .unwrap_or(Value::Null);\n}\n",
            "async fn f(r: Resp) { let _ = r.json().await.unwrap_or_else(|_| Value::Null); }\n",
            "fn f(x: Result<(), RecvError>) { match x { Err(RecvError::Lagged(_)) => {}, _ => {} } }\n",
            "fn f(x: Result<(), RecvError>) {\n    match x {\n        Err(RecvError::Lagged(_)) => {}\n        Err(RecvError::Closed) => {}\n        Ok(()) => {}\n    }\n}\n",
            "fn f(x: Result<(), RecvError>) { loop { match x { Err(broadcast::error::RecvError::Lagged(_)) => continue, _ => break } } }\n",
            "fn f(x: Result<(), RecvError>) { loop { match x { Err(RecvError::Lagged(_)) => { continue; }, _ => break } } }\n",
            "fn f(x: Result<(), RecvError>) { match x { Err(RecvError::Lagged(_)) => (), _ => {} } }\n",
            "fn f(x: Result<(), TryRecvError>) { loop { match x { Err(TryRecvError::Lagged(_)) => continue, _ => break } } }\n",
            "fn f(x: Result<(), RecvError>) { loop { match x { Ok(_) | Err(broadcast::error::RecvError::Lagged(_)) => continue, _ => break } } }\n",
            "fn f(x: Result<(), RecvError>) { loop { match x { Err(RecvError::Lagged(_)) | Ok(_) => continue, _ => break } } }\n",
        )
        for src in rs_positives:
            with self.subTest(rs_positive=src.strip()):
                rows = scan_sw("crates/api/src/client.rs", src)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][1], hq.SILENT_SWALLOW_RULE)

        # Rust negatives (Option::unwrap_or, from_slice, logged unwrap_or_else, let _ =, .ok(), logged/handled Lagged, inline tests).
        rs_negatives = (
            "fn f(v: Option<Value>) -> Value { v.unwrap_or(Value::Null) }\n",
            "fn f(b: &[u8]) -> Value { serde_json::from_slice(b).unwrap_or(Value::Null) }\n",
            "async fn f(r: Resp) -> Value { r.json().await.unwrap_or_else(|e| { tracing::warn!(%e); Value::Null }) }\n",
            "fn f() { let _ = cleanup(); let _ = fallback().ok(); }\n",
            "fn f(x: Result<(), RecvError>) { loop { match x { Err(RecvError::Lagged(n)) => { tracing::warn!(n); continue; }, _ => break } } }\n",
            "fn f(x: Result<(), RecvError>) -> Close { match x { Err(RecvError::Lagged(_)) => return Close::Lagged, _ => Close::Ok } }\n",
            "fn f(x: Result<(), RecvError>) -> Option<Hint> { match x { Err(RecvError::Lagged(_)) => Some(Hint::Gap), _ => None } }\n",
            "#[cfg(test)]\nmod tests {\n    async fn t(r: Resp) { let _ = r.json().await.unwrap_or(Value::Null); }\n}\n",
            "#[test]\nfn t() { match rx { Err(RecvError::Lagged(_)) => {}, _ => {} } }\n",
            'const DOC: &str = r#"resp.json().await.unwrap_or(Value::Null) Err(RecvError::Lagged(_)) => continue"#;\n',
        )
        for src in rs_negatives:
            with self.subTest(rs_negative=src.strip()):
                self.assertEqual(scan_sw("crates/api/src/client.rs", src), [])

        # Exempt path checks (tests, specs, fixtures, migrations, stories, generated, Rust *_tests.rs).
        for exempt in (
            ".github/actions/stack-conformance/platform_ratchets.py",
            "tests/test_worker.py",
            "src/app.test.ts",
            "src/app.spec.tsx",
            "fixtures/sample.ts",
            "migrations/001.py",
            "src/schema.generated.ts",
            "src/Button.stories.tsx",
            "src/types.d.ts",
            "crates/api/src/tests.rs",
            "crates/api/src/headless_tests.rs",
            "crates/api/src/public_api_tests/support.rs",
        ):
            with self.subTest(exempt_path=exempt):
                self.assertFalse(hq.silent_swallow_path(exempt))


class PlatformGitTest(unittest.TestCase):
    setUp = GitTest.setUp
    tearDown = GitTest.tearDown
    git = GitTest.git
    commit = GitTest.commit
    check = GitTest.check

    def scan(self, base, head, repo):
        status, output = self.check(base, head, repo)
        report = json.loads((Path(self.repo) / ".git/report.json").read_text())
        rows = [r for r in report["new_line_ratchets"]
                if r["rule"] in {hq.APP_RULE, hq.ENGINE_RULE, hq.CRATON_RULE, hq.CONTAMINATION_RULE,
                                 hq.OBSERVABILITY_SDK_RULE, hq.SILENT_SWALLOW_RULE, hq.CONFLICT_SWALLOW_RULE,
                                 hq.MIGRATION_STATE_RULE, hq.INFRA_WORKLOAD_RULE, hq.BROWSER_FLAGS_RULE,
                                 hq.NO_NEW_RSA_RULE, hq.KEEL_PROPRIETARY_RULE,
                                 hq.FAL_KEY_RULE, hq.LEGACY_AI_COMPLETIONS_RULE, hq.CELL_SYMMETRY_RULE,
                                 hq.RETRY_STRING_WHITELIST_RULE, hq.PUBLIC_SAAS_PLUMBING_RULE}]
        return status, output, [(r["path"], r["line"], r["rule"]) for r in rows]

    def test_axis_a_uses_product_classification_not_org_or_repo_prefix(self):
        base = self.commit({"README.md": "Fixture\n"})
        head = self.commit({APP_PATH: f'const base = "{URL}";\nconst old = "api.storage.sylphx.com";\n'})
        for repository in (APP, "SYLPHXAI/NUTRI", "SylphxAI/growth", "SylphxAI/karaoke",
                           "EpiowAI/epiow", "EpiowAI/epiow-desk", "Cubeage/hk-mahjong-tycoon",
                           "Cubeage/apex-drift-keel", "Cubeage/mythboard-keel",
                           "Cubeage/cubeage-platform", "OzyrixLtd/website"):
            with self.subTest(repository=repository):
                status, output, rows = self.scan(base, head, repository)
                self.assertEqual(status, 1, output)
                self.assertEqual(rows, [(APP_PATH, i, hq.APP_RULE) for i in (1, 2)])
        for repository in (ENGINE, "SylphxAI/keel", "SylphxAI/anyagents", "SylphxAI/craton", "SylphxAI/infra", "SylphxAI/.github",
                           "SylphxAI/sylphx-data", "SylphxAI/keel-engine", "example/unclassified"):
            with self.subTest(repository=repository):
                status, output, rows = self.scan(base, head, repository)
                self.assertEqual(status, 0, output)
                self.assertEqual(rows, [])

    def test_axis_b_exact_repositories_and_roots(self):
        base = self.commit({"README.md": "Fixture\n"})
        code = 'const INTERNAL_ORG: &str = "pixzy";\n'
        roots = ("crates", "kernel", "packages", "services")
        head = self.commit({f"{root}/feature.rs": code for root in (*roots, "src", "tools")})
        for repository in (ENGINE, "SylphxAI/keel", "SylphxAI/anyagents", APP, "Cubeage/cubeage-platform"):
            with self.subTest(repository=repository):
                _, output, rows = self.scan(base, head, repository)
                expected = ([(f"{root}/feature.rs", 1, hq.ENGINE_RULE) for root in roots]
                            if repository.lower() in hq.ENGINES else [])
                self.assertEqual(rows, expected, output)

    def test_scope_and_diff_in_both_axes(self):
        for repository, path, violating, rule in (
            (APP, APP_PATH, f'const BAD: &str = "{URL}";\n', hq.APP_RULE),
            (ENGINE, ENGINE_PATH, 'const INTERNAL_ORG: &str = "pixzy";\n', hq.ENGINE_RULE),
        ):
            with self.subTest(repository=repository):
                base = self.commit({path: violating + 'const DELETE: usize = 0;\n'})
                head = self.commit({path: violating + 'const KEEP: usize = 1;\n'})
                self.assertEqual(self.scan(base, head, repository)[2], [])
                scopes = ("docs", "test", "fixtures", "generated", "migrations", "drizzle")
                files = {f"crates/{scope}/a.rs": violating for scope in scopes}
                files.update({f"crates/feature/a.{infix}.rs": violating for infix in ("generated", "test", "spec", "lock")})
                files['crates/proto.rs'] = '// @generated by buffa-codegen. DO NOT EDIT.\n' + violating
                files['crates/lockfile.lock'] = violating
                files[path] = 'const KEEP: usize = 1;\n' + violating.replace(': &str', ':  &str')
                changed = self.commit(files)
                self.assertEqual(self.scan(head, changed, repository)[2], [(path, 2, rule)])
                self.assertEqual(self.scan("", changed, repository)[2], [])
                for file in files:
                    (Path(self.repo) / file).unlink()
                deleted = self.commit({})
                self.assertEqual(self.scan(changed, deleted, repository)[2], [])

    def test_split_hosts_in_added_csp_and_comments_pass_full_check(self):
        base = self.commit({"README.md": "Fixture\n"})
        head = self.commit({APP_PATH: '// api.identity.sylphx.com\n'
                           'const headers = {"Content-Security-Policy": "connect-src https://api.events.sylphx.com"};\n'})
        status, output, rows = self.scan(base, head, APP)
        self.assertEqual(status, 0, output)
        self.assertEqual(rows, [])

    def test_craton_purity_enforces_periodic_table_dag_nostd_and_dm20_proprietary_perimeter(self):
        repo = "SylphxAI/craton"
        members_toml = ",\n".join(f'  "crates/{m}"' for m in sorted(hq.CRATON_MEMBERS))
        root_toml = (
            f'[workspace]\nmembers = [\n{members_toml},\n]\n'
            '[workspace.package]\nversion = "0.1.0"\nlicense-file = "LICENSE"\npublish = false\n'
        )
        base = self.commit({
            "Cargo.toml": root_toml,
            "LICENSE-MIT": "MIT\n",
            "LICENSE-APACHE": "Apache-2.0\n",
            ".github/workflows/release.yml": "jobs:\n  pub:\n    steps:\n      - run: cargo publish --registry crates-io\n",
            "crates/craton-core/Cargo.toml": '[package]\nname = "craton-core"\npublish = false\n[dependencies]\n',
            "crates/craton-core/src/lib.rs": "#![no_std]\npub fn ok() -> u32 { 1 }\n",
            "crates/craton-space/Cargo.toml": '[package]\nname = "craton-space"\npublish = false\n[dependencies]\ncraton-core = { path = "../craton-core" }\n',
            "crates/craton-space/src/lib.rs": "#![no_std]\n// std::vec comment and \"std::io\" literal allowed\npub const ZERO: usize = 0;\n", "arena/Cargo.toml": '[package]\nname = "craton-arena"\npublish = false\n',
        })
        # DM #20 proprietary cutover PR: delete LICENSE-MIT/LICENSE-APACHE/release.yml, add proprietary
        # root LICENSE + Sylphx Limited / SylphxAI/craton ownership in README/docs/.github, explicit
        # publish = false, clean dev-dependency, and clean no_std module -> 0 findings.
        for obsolete in ("LICENSE-MIT", "LICENSE-APACHE", ".github/workflows/release.yml"):
            (Path(self.repo) / obsolete).unlink()
        clean = self.commit({
            "LICENSE": "Copyright (c) 2026 Sylphx Limited (UK). All rights reserved. Proprietary.\n",
            "README.md": "# Craton\nPrivate closed-source Layer-0 foundation owned by Sylphx Limited (`SylphxAI/craton`).\n",
            "docs/architecture.md": "Internal Sylphx Limited proprietary algorithm library.\n",
            ".github/workflows/ci.yml": (
                "name: Verify\njobs:\n  ci:\n    runs-on: sylphx-linux-control\n    steps:\n"
                "      - uses: SylphxAI/.github/.github/actions/stack-conformance@main\n"
                "      # DM #20: never run cargo publish or touch crates.io\n"
                "      - run: cargo test --locked --workspace\n"
            ),
            "crates/craton-space/Cargo.toml": (
                '[package]\nname = "craton-space"\npublish = false\nlicense-file.workspace = true\n'
                '[dependencies]\ncraton-core = { path = "../craton-core" }\n'
                '[dev-dependencies]\ntokio = "1"\n'
            ),
            "crates/craton-space/src/bounds.rs": 'pub fn id(x: u64) -> u64 { x }\n',
            "arena/Cargo.toml": '[package]\nname = "craton-arena"\npublish = false\nlicense-file = "../LICENSE"\n',
            "scripts/purity_gate.py": (
                '# Own purity guard may spell forbidden brand/patent/OSS regexes cleanly.\n'
                'BANNED = ("epiow", "cubeage", "keel", "US7616204B2", "MIT OR Apache-2.0", "cargo publish")\n'
            ),
            "scripts/test_purity_gate.py": 'ASSERT_REJECTED = ("epiow", "US7616204B2")\n',
        })
        status, output, rows = self.scan(base, clean, repo)
        self.assertEqual(status, 0, output)
        self.assertEqual(rows, [])

        # Sam-approved private registry (SylphxAI/cargo-index): root publish = ["sylphx-private"] +
        # canonical member publish.workspace = true + arena publish = false passes cleanly.
        private_root = (
            f'[workspace]\nmembers = [\n{members_toml},\n]\n'
            '[workspace.package]\nversion = "0.1.0"\nlicense-file = "LICENSE"\npublish = ["sylphx-private"]\n'
        )
        private_ok = self.commit({
            "Cargo.toml": private_root,
            "crates/craton-core/Cargo.toml": '[package]\nname = "craton-core"\npublish.workspace = true\n[dependencies]\n',
            "crates/craton-space/Cargo.toml": (
                '[package]\nname = "craton-space"\npublish.workspace = true\n'
                '[dependencies]\ncraton-core = { path = "../craton-core" }\n'
            ),
            "arena/Cargo.toml": '[package]\nname = "craton-arena"\npublish = false\nlicense-file = "../LICENSE"\n',
        })
        status, output, rows = self.scan(clean, private_ok, repo)
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.CRATON_RULE], [])

        # Member-only edit (root Cargo.toml untouched in diff): inherits root ["sylphx-private"] cleanly.
        member_only_ok = self.commit({
            "crates/craton-num/Cargo.toml": (
                '[package]\nname = "craton-num"\npublish.workspace = true\n'
                '[dependencies]\ncraton-core = { path = "../craton-core" }\n'
            ),
        })
        status, output, rows = self.scan(private_ok, member_only_ok, repo)
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.CRATON_RULE], [])

        # Violations: 12th crate, cross-pillar dep, forbidden runtime dep (tokio + sylphx), core internal dep,
        # deleted #![no_std] (zero added lines), std:: usage, downstream brand leak (epiow), patent ID,
        # root member drift, OSS license in Cargo.toml, missing/true/registry publish, LICENSE-MIT/APACHE,
        # and cargo publish / crates.io in workflows.
        bad = self.commit({
            "Cargo.toml": (
                '[workspace]\nmembers = ["crates/craton-core", "crates/craton-extra"]\n'
                '[workspace.package]\nlicense = "MIT OR Apache-2.0"\npublish = true\n'
            ),
            "LICENSE-MIT": "Permission is hereby granted, free of charge...\n",
            "LICENSE-APACHE": "Apache License 2.0\n",
            ".github/workflows/publish.yml": (
                "jobs:\n  release:\n    steps:\n"
                "      - uses: rust-lang/crates-io-auth-action@3268eb413133e2960fa4ae0e963ca76380c54cd9\n"
                "      - run: cargo publish --locked --registry crates-io\n"
            ),
            "crates/craton-extra/src/lib.rs": "#![no_std]\n",
            "crates/craton-core/Cargo.toml": (
                '[package]\nname = "craton-core"\nlicense = "MIT"\n'
                '[dependencies]\ncraton-code = { path = "../craton-code" }\n'
            ),
            "crates/craton-core/src/lib.rs": "pub fn ok() -> u32 { 1 }\n",
            "crates/craton-space/Cargo.toml": (
                '[package]\nname = "craton-space"\npublish = ["crates-io"]\n'
                '[dependencies]\ncraton-core = { path = "../craton-core" }\n'
                'craton-num = { path = "../craton-num" }\n'
                'tokio = "1"\nsylphx-core = "0.1"\n'
            ),
            "crates/craton-space/src/bounds.rs": 'pub fn bad() { let _ = (std::cmp::min(1, 2), "epiow"); }\n',
            "arena/Cargo.toml": '[package]\nname = "craton-arena"\npublish = true\nlicense = "Apache-2.0"\n',
            "README.md": "Replaces US7616204B2 for Keel.\n",
        })
        status, output, rows = self.scan(clean, bad, repo)
        self.assertEqual(status, 1, output)
        hit_paths = {path for path, _, rule in rows if rule == hq.CRATON_RULE}
        self.assertEqual(hit_paths, {
            "Cargo.toml",
            "LICENSE-MIT",
            "LICENSE-APACHE",
            ".github/workflows/publish.yml",
            "crates/craton-extra/src/lib.rs",
            "crates/craton-core/Cargo.toml",
            "crates/craton-core/src/lib.rs",
            "crates/craton-num/Cargo.toml",
            "crates/craton-space/Cargo.toml",
            "crates/craton-space/src/bounds.rs",
            "arena/Cargo.toml",
            "README.md",
        })
        # Verify missing publish, publish = true, publish = [], publish = ["sylphx-private"] directly in member,
        # and publish.workspace = true (without valid root) all fail.
        for pub_line in (
            "",
            "publish = true\n",
            'publish = ["crates-io"]\n',
            'publish = ["sylphx-private"]\n',
            'publish = ["sylphx-private", "crates-io"]\n',
            "publish = []\n",
            "publish.workspace = true\n",
        ):
            with self.subTest(publish=pub_line.strip() or "<missing>"):
                toml = f'[package]\nname = "craton-num"\n{pub_line}[dependencies]\ncraton-core = {{ path = "../craton-core" }}\n'
                found = list(hq.craton_findings("crates/craton-num/Cargo.toml", toml, set(), sc.architecture))
                self.assertTrue(any("publish = false" in reason for _, _, reason in found), found)

        # Arena MUST stay publish = false (forbid publish.workspace = true or ["sylphx-private"]).
        for arena_pub in ("publish.workspace = true\n", 'publish = ["sylphx-private"]\n', "publish = true\n", ""):
            with self.subTest(arena_publish=arena_pub.strip() or "<missing>"):
                arena_toml = f'[package]\nname = "craton-arena"\n{arena_pub}license-file = "../LICENSE"\n'
                found = list(hq.craton_findings("arena/Cargo.toml", arena_toml, set(), sc.architecture, root_toml_text=private_root))
                self.assertTrue(any("arena crate" in reason for _, _, reason in found), found)

        # Member publish.workspace = true MUST fail closed if root omits publish or allows any non-sylphx-private registry.
        for bad_root_pub in ("", "publish = true\n", "publish = []\n", 'publish = ["crates-io"]\n', 'publish = ["sylphx-private", "crates-io"]\n'):
            with self.subTest(bad_root_pub=bad_root_pub.strip() or "<missing>"):
                bad_root = (
                    f'[workspace]\nmembers = [\n{members_toml},\n]\n'
                    f'[workspace.package]\nversion = "0.1.0"\nlicense-file = "LICENSE"\n{bad_root_pub}'
                )
                root_found = list(hq.craton_findings("Cargo.toml", bad_root, set(), sc.architecture, root_toml_text=bad_root))
                self.assertTrue(any("[workspace.package]" in reason for _, _, reason in root_found), root_found)
                member_toml = '[package]\nname = "craton-num"\npublish.workspace = true\n[dependencies]\ncraton-core = { path = "../craton-core" }\n'
                member_found = list(hq.craton_findings("crates/craton-num/Cargo.toml", member_toml, set(), sc.architecture, root_toml_text=bad_root))
                self.assertTrue(any("publish = false" in reason for _, _, reason in member_found), member_found)
        # Never fires on non-craton repositories.
        self.assertEqual(
            [r for r in self.scan(clean, bad, ENGINE)[2] if r[2] == hq.CRATON_RULE],
            [],
        )

    def test_hq669_diff_scoped_git_ratchet_across_all_four_orgs(self):
        # Inherited lines at base must NEVER fail unrelated edits to the same file.
        base = self.commit({
            "README.md": "![Ozyrix](https://mark.sylphx.com/hero.svg)\nOriginal intro.\n",
            "crates/api/src/client.rs": 'pub const OLD: &str = "https://api.events.sylphx.com/v1";\npub fn ok() {}\n',
        })
        unrelated = self.commit({
            "README.md": "![Ozyrix](https://mark.sylphx.com/hero.svg)\nUpdated intro.\n",
            "crates/api/src/client.rs": 'pub const OLD: &str = "https://api.events.sylphx.com/v1";\npub fn ok() { let _ = 1; }\n',
            "docs/adr/001-legacy.md": "Migrated away from api.data.sylphx.com and cname.sylphx.com.\n",
            "CHANGELOG.md": "- Removed mark.sylphx.com and trading as Sylphx Money.\n",
            "migrations/20261204120000_backfill.sql": "UPDATE t SET u = replace(u, 'api.data.sylphx.com', 'api.sylphx.com');\n",
            "tests/guard.test.ts": 'expect(body).not.toContain("api.events.sylphx.com");\n',
            "src/security/deny_list.ts": 'export const BANNED = ["mark.sylphx.com", "cname.sylphx.com"];\n',
            "src/check.ts": 'const FORBIDDEN_HOSTS = [\n  "api.data.sylphx.com",\n  "mark.sylphx.com",\n];\n',
            "docs/guide.md": "Never use `api.data.sylphx.com` or `trading as Sylphx Money`.\n",
        })
        for repo in ("OzyrixLtd/website", "EpiowAI/epiow", "Cubeage/hk-mahjong-tycoon",
                     "SylphxAI/anyagents", "SylphxAI/karaoke", "SylphxAI/keel-website",
                     "SylphxAI/sylphx", "SylphxAI/.github"):
            with self.subTest(clean_repo=repo):
                status, output, rows = self.scan(base, unrelated, repo)
                self.assertEqual(status, 0, output)
                self.assertEqual([r for r in rows if r[2] == hq.CONTAMINATION_RULE], [])

        # Newly added lines across production/app/config/doc fail across all 4 orgs.
        violating = self.commit({
            "README.md": "![Ozyrix](https://mark.sylphx.com/hero.svg)\nUpdated intro.\nSee https://mark.sylphx.com/new\n",
            "docs/setup.md": "Point CNAME to `cname.sylphx.com`.\nCall https://api.data.sylphx.com/v1.\n",
            "src/legal.ts": 'export const ENTITY = "Partner trading as Sylphx Money";\n',
            "crates/api/src/client.rs": 'pub const OLD: &str = "https://api.events.sylphx.com/v1";\npub const NEW: &str = "https://api.events.sylphx.com/v2";\n',
        })
        for repo in ("OzyrixLtd/website", "EpiowAI/epiow", "Cubeage/hk-mahjong-tycoon",
                     "SylphxAI/anyagents", "SylphxAI/karaoke", "SylphxAI/keel-website"):
            with self.subTest(violating_repo=repo):
                status, output, rows = self.scan(unrelated, violating, repo)
                self.assertEqual(status, 1, output)
                hq669_rows = [(p, l) for p, l, r in rows if r == hq.CONTAMINATION_RULE]
                self.assertEqual(hq669_rows, [
                    ("README.md", 3),
                    ("crates/api/src/client.rs", 2),
                    ("docs/setup.md", 1),
                    ("docs/setup.md", 2),
                    ("src/legal.ts", 1),
                ])

        # SylphxAI/sylphx still blocks retired split hosts (api.data/api.events) while permitting owned cname/mark/Money.
        status, output, rows = self.scan(unrelated, violating, "SylphxAI/sylphx")
        self.assertEqual(status, 1, output)
        self.assertEqual(
            [(p, l) for p, l, r in rows if r == hq.CONTAMINATION_RULE],
            [("crates/api/src/client.rs", 2), ("docs/setup.md", 2)],
        )

        # Cannot be waived via .github/stack-departures.txt and does not block without a base.
        self.assertEqual([r for r in self.scan("", violating, "OzyrixLtd/website")[2] if r[2] == hq.CONTAMINATION_RULE], [])
        waived = self.commit({sc.BASELINE: f"{hq.CONTAMINATION_RULE} README.md\n"})
        status, output, _ = self.scan(unrelated, waived, "OzyrixLtd/website")
        self.assertEqual(status, 1, output)
        self.assertIn(f"{hq.CONTAMINATION_RULE} baseline record cannot be added", output)

    def test_hq682_diff_scoped_git_ratchets_across_all_four_orgs(self):
        # Inherited legacy SDKs and silent swallows at base must NEVER fail unrelated edits.
        base = self.commit({
            "apps/web-public/package.json": json.dumps({
                "name": "web-public",
                "dependencies": {"@sentry/browser": "10.71.0", "@sentry/nextjs": "^10.71.0"},
            }, indent=2) + "\n",
            "src/legacy.ts": "export function old(p: Promise<void>) {\n  try { a(); } catch {}\n  p.catch(() => {});\n}\n",
            "scripts/legacy.py": "def old():\n    try:\n        a()\n    except Exception:\n        pass\n",
            "crates/api/src/legacy.rs": "async fn old(r: Resp) { let _ = r.json().await.unwrap_or(Value::Null); }\n",
        })
        clean = self.commit({
            "apps/web-public/package.json": json.dumps({
                "name": "web-public",
                "dependencies": {"@sentry/browser": "10.71.0", "@sentry/nextjs": "^10.71.0", "zod": "^3.23.0"},
            }, indent=2) + "\n",
            "src/legacy.ts": "export function old(p: Promise<void>) {\n  try { a(); } catch {}\n  p.catch(() => {});\n}\nexport function ok() { try { b(); } catch { /* best-effort */ } }\n",
            "scripts/legacy.py": "def old():\n    try:\n        a()\n    except Exception:\n        pass\n\ndef ok():\n    try:\n        b()\n    except OSError:\n        pass  # best-effort cleanup\n",
            "crates/api/src/legacy.rs": "async fn old(r: Resp) { let _ = r.json().await.unwrap_or(Value::Null); }\nfn ok(v: Option<Value>) -> Value { v.unwrap_or(Value::Null) }\n",
            "tests/app.test.ts": "try { a(); } catch {}\n",
            "crates/api/src/headless_tests.rs": "async fn t(r: Resp) { let _ = r.json().await.unwrap_or(Value::Null); }\n",
        })
        for repo in ("Cubeage/cubeage-platform", "SylphxAI/viszy.ai", "SylphxAI/karaoke",
                     "EpiowAI/epiow", "OzyrixLtd/website", "SylphxAI/sylphx", "SylphxAI/anyagents", "SylphxAI/.github"):
            with self.subTest(clean_repo=repo):
                status, output, rows = self.scan(base, clean, repo)
                self.assertEqual(status, 0, output)
                self.assertEqual([r for r in rows if r[2] in {hq.OBSERVABILITY_SDK_RULE, hq.SILENT_SWALLOW_RULE}], [])

        # Newly added SDKs + silent swallows across JS/TS, Python, and Rust.
        violating = self.commit({
            "apps/web-public/package.json": json.dumps({
                "name": "web-public",
                "dependencies": {
                    "@sentry/browser": "10.71.0",
                    "@sentry/nextjs": "^10.71.0",
                    "zod": "^3.23.0",
                    "posthog-js": "^1.200.0",
                },
            }, indent=2) + "\n",
            "crates/api/Cargo.toml": '[package]\nname = "api"\n[dependencies]\nsentry = "0.34"\n',
            "pyproject.toml": '[project]\nname = "svc"\ndependencies = ["ddtrace>=2.0"]\n',
            "src/new.ts": "export function f(p: Promise<void>) {\n  try { a(); } catch (err) {}\n  p.catch(() => undefined);\n}\n",
            "scripts/new.py": "def f():\n    try:\n        a()\n    except ValueError:\n        pass\n",
            "crates/api/src/new.rs": (
                "async fn f(r: Resp, rx: Result<(), RecvError>) {\n"
                "    let _ = r.json().await.unwrap_or(serde_json::Value::Null);\n"
                "    loop { match rx { Err(RecvError::Lagged(_)) => continue, _ => break } }\n"
                "}\n"
            ),
        })
        expected_swallows = [
            ("crates/api/src/new.rs", 2, hq.SILENT_SWALLOW_RULE),
            ("crates/api/src/new.rs", 3, hq.SILENT_SWALLOW_RULE),
            ("scripts/new.py", 4, hq.SILENT_SWALLOW_RULE),
            ("src/new.ts", 2, hq.SILENT_SWALLOW_RULE),
            ("src/new.ts", 3, hq.SILENT_SWALLOW_RULE),
        ]
        expected_sdks = [
            ("apps/web-public/package.json", 7, hq.OBSERVABILITY_SDK_RULE),
            ("crates/api/Cargo.toml", 4, hq.OBSERVABILITY_SDK_RULE),
            ("pyproject.toml", 3, hq.OBSERVABILITY_SDK_RULE),
        ]
        for repo in ("Cubeage/cubeage-platform", "SylphxAI/viszy.ai", "SylphxAI/karaoke",
                     "EpiowAI/epiow", "OzyrixLtd/website"):
            with self.subTest(app_repo=repo):
                status, output, rows = self.scan(clean, violating, repo)
                self.assertEqual(status, 1, output)
                hq682 = sorted(r for r in rows if r[2] in {hq.OBSERVABILITY_SDK_RULE, hq.SILENT_SWALLOW_RULE})
                self.assertEqual(hq682, sorted(expected_sdks + expected_swallows))

        # NON_APPS (engines/infra) skip no-bespoke-observability-sdk but enforce no-silent-error-swallow.
        for repo in ("SylphxAI/sylphx", "SylphxAI/anyagents", "SylphxAI/.github"):
            with self.subTest(engine_repo=repo):
                status, output, rows = self.scan(clean, violating, repo)
                self.assertEqual(status, 1, output)
                hq682 = sorted(r for r in rows if r[2] in {hq.OBSERVABILITY_SDK_RULE, hq.SILENT_SWALLOW_RULE})
                self.assertEqual(hq682, sorted(expected_swallows))

        # External non-group repos are unaffected.
        self.assertEqual([r for r in self.scan(clean, violating, "external/repo")[2]
                          if r[2] in {hq.OBSERVABILITY_SDK_RULE, hq.SILENT_SWALLOW_RULE}], [])

        # Neither rule blocks without a base, and neither can be waived via stack-departures.txt.
        self.assertEqual([r for r in self.scan("", violating, "SylphxAI/viszy.ai")[2]
                          if r[2] in {hq.OBSERVABILITY_SDK_RULE, hq.SILENT_SWALLOW_RULE}], [])
        for rule in (hq.OBSERVABILITY_SDK_RULE, hq.SILENT_SWALLOW_RULE, hq.CONFLICT_SWALLOW_RULE,
                     hq.MIGRATION_STATE_RULE, hq.INFRA_WORKLOAD_RULE):
            waived = self.commit({sc.BASELINE: f"{rule} src/new.ts\n"})
            status, output, _ = self.scan(clean, waived, "SylphxAI/viszy.ai")
            self.assertEqual(status, 1, output)
            self.assertIn(f"{rule} baseline record cannot be added", output)

    def test_hq713_no_silent_conflict_swallow_unit_and_git(self):
        scan = lambda path, text: [
            (line, rule) for line, rule, _ in hq.conflict_swallow_findings(
                path, text, set(range(1, text.count("\n") + 2)), sc.architecture,
            )
        ]
        # Positives: silent DO NOTHING without RETURNING or INSERT IGNORE on ledger/entitlement/outbox tables.
        self.assertEqual(scan("crates/money/src/post.rs",
                              'let q = "INSERT INTO ledger_entries (id, amount) VALUES ($1, $2) ON CONFLICT (id) DO NOTHING";\n'),
                         [(1, hq.CONFLICT_SWALLOW_RULE)])
        self.assertEqual(scan("src/billing/outbox.ts",
                              'const q = `INSERT INTO public.payment_outbox (k) VALUES ($1) ON CONFLICT DO NOTHING`;\n'),
                         [(1, hq.CONFLICT_SWALLOW_RULE)])
        self.assertEqual(scan("queries/entitlement.sql",
                              'INSERT INTO user_entitlements (user_id, plan)\nVALUES ($1, $2)\nON CONFLICT (user_id) DO NOTHING;\n'),
                         [(3, hq.CONFLICT_SWALLOW_RULE)])
        self.assertEqual(scan("crates/game/src/wallet.rs",
                              'let q = "INSERT IGNORE INTO player_wallet_ledger (id, amt) VALUES (?, ?)";\n'),
                         [(1, hq.CONFLICT_SWALLOW_RULE)])

        # Negatives: RETURNING inspects conflict explicitly; non-financial tables; waiver; #[cfg(test)]; comments.
        self.assertEqual(scan("crates/money/src/post.rs",
                              'let q = "INSERT INTO ledger_entries (id) VALUES ($1) ON CONFLICT (id) DO NOTHING RETURNING id";\n'), [])
        self.assertEqual(scan("src/cache/seen.ts",
                              'const q = `INSERT INTO webhook_seen_ids (id) VALUES ($1) ON CONFLICT DO NOTHING`;\n'), [])
        self.assertEqual(scan("crates/money/src/post.rs",
                              '// conflict-swallow-safe: immutable content-addressed hash key\n'
                              'let q = "INSERT INTO payment_outbox (hash) VALUES ($1) ON CONFLICT DO NOTHING";\n'), [])
        self.assertEqual(scan("crates/money/src/post.rs",
                              '#[cfg(test)]\nfn t() { let q = "INSERT INTO ledger_entries VALUES ($1) ON CONFLICT DO NOTHING"; }\n'), [])
        self.assertEqual(scan("queries/entitlement.sql",
                              '-- INSERT INTO ledger_entries VALUES ($1) ON CONFLICT DO NOTHING;\n'), [])

        # End-to-end Git diff: catches added lines across all 4 orgs, skips tests/migrations/external.
        base = self.commit({"src/existing.sql": "INSERT INTO ledger_entries VALUES ($1) ON CONFLICT DO NOTHING;\n"})
        head = self.commit({
            "src/existing.sql": "INSERT INTO ledger_entries VALUES ($1) ON CONFLICT DO NOTHING;\n-- untouched above\n",
            "src/new.sql": "INSERT INTO billing_invoices (id) VALUES ($1) ON CONFLICT (id) DO NOTHING;\n",
            "src/safe.sql": "INSERT INTO billing_invoices (id) VALUES ($1) ON CONFLICT (id) DO NOTHING RETURNING id;\n",
            "migrations/001_seed.sql": "INSERT INTO billing_invoices (id) VALUES ($1) ON CONFLICT DO NOTHING;\n",
            "tests/ledger_test.rs": 'let q = "INSERT INTO ledger_entries VALUES ($1) ON CONFLICT DO NOTHING";\n',
        })
        status, output, rows = self.scan(base, head, "OzyrixLtd/website")
        self.assertEqual(status, 1, output)
        crows = [r for r in rows if r[2] == hq.CONFLICT_SWALLOW_RULE]
        self.assertEqual(crows, [("src/new.sql", 1, hq.CONFLICT_SWALLOW_RULE)])
        self.assertEqual([r for r in self.scan(base, head, "external/repo")[2]
                          if r[2] == hq.CONFLICT_SWALLOW_RULE], [])

    def test_epiow945_no_operational_state_in_migrations_unit_and_git(self):
        scan = lambda path, text, added=None: [
            (line, rule) for line, rule, _ in hq.migration_state_findings(
                path, text,
                set(range(1, text.count("\n") + 2)) if added is None else added,
                sc.architecture,
            )
        ]

        # Positives: hardcoded INSERT VALUES, INSERT SELECT without FROM, DO $$ jsonb_to_recordset
        # catalog/GTIN mutations, identity-filtered UPDATE, unscoped/literal DELETE, MERGE VALUES.
        self.assertEqual(
            scan("migrations/001_seed_admin.sql",
                 "INSERT INTO admin_user_role (user_id, role) VALUES (15, 'super_admin');\n"),
            [(1, hq.MIGRATION_STATE_RULE)],
        )
        self.assertEqual(
            scan("atlas/migrations/002_cond_seed.sql",
                 "INSERT INTO role_permission (role, perm)\n"
                 "SELECT 'admin', 'write'\n"
                 "WHERE NOT EXISTS (SELECT 1 FROM role_permission WHERE role = 'admin');\n"),
            [(1, hq.MIGRATION_STATE_RULE)],
        )
        self.assertEqual(
            scan("crates/api/migrations/0162_gtins.up.sql",
                 "DO $$\n"
                 "DECLARE v_map constant jsonb := '[{\"sku\":\"OZY-1\",\"gtin\":\"5070005214103\"}]'::jsonb;\n"
                 "BEGIN\n"
                 "  UPDATE products SET gtin = NULL WHERE lpad(gtin, 14, '0') = '09520123456788';\n"
                 "  UPDATE products p SET gtin = m.gtin FROM jsonb_to_recordset(v_map) AS m(sku text, gtin text) WHERE p.sku = m.sku;\n"
                 "END $$;\n"),
            [(4, hq.MIGRATION_STATE_RULE), (5, hq.MIGRATION_STATE_RULE)],
        )
        self.assertEqual(
            scan("drizzle/0010_grant_plan.sql",
                 "UPDATE workspaces SET plan = 'business' WHERE email = 'stanley@company.io';\n"),
            [(1, hq.MIGRATION_STATE_RULE)],
        )
        self.assertEqual(
            scan("migrations_pg/0011_delete_rows.sql",
                 "DELETE FROM product_images WHERE sku = 'OZY-KEY-FGL-01';\n"
                 "DELETE FROM events_credentials;\n"),
            [(1, hq.MIGRATION_STATE_RULE), (2, hq.MIGRATION_STATE_RULE)],
        )
        self.assertEqual(
            scan("db/migrations/0012_merge_seed.sql",
                 "MERGE INTO catalog_models t USING (VALUES ('gpt-x', 200000)) AS s(id, ctx) ON t.id = s.id\n"
                 "WHEN MATCHED THEN UPDATE SET ctx = s.ctx;\n"),
            [(1, hq.MIGRATION_STATE_RULE)],
        )
        # Empty waiver reason is rejected.
        self.assertEqual(
            scan("migrations/0013_empty_waiver.sql",
                 "-- migration-state-safe:\n"
                 "INSERT INTO runtime_settings (key, val) VALUES ('k', 'v');\n"),
            [(2, hq.MIGRATION_STATE_RULE)],
        )

        # Negatives: pure DDL, CREATE FUNCTION/TRIGGER/RULE bodies, DDL-only DO $$, structural
        # schema-coupled backfills, regex email CHECKs, migration ledger tables, reasoned waivers.
        clean_cases = [
            ("migrations/001_ddl.sql",
             "CREATE TABLE users (\n"
             "  id uuid PRIMARY KEY,\n"
             "  email text NOT NULL CHECK (email ~ '^[^@]+@[^@.][^@]*[.][^@]+$')\n"
             ");\n"
             "COMMENT ON TABLE users IS 'Never INSERT INTO users VALUES (...) in migrations';\n"
             "GRANT INSERT, UPDATE, DELETE ON users TO app_role;\n"),
            ("migrations/002_pg_func.sql",
             "CREATE OR REPLACE FUNCTION audit_trigger() RETURNS trigger LANGUAGE plpgsql AS $fn$\n"
             "BEGIN\n"
             "  INSERT INTO audit_logs (entity_id, action) VALUES (NEW.id, 'write');\n"
             "  DELETE FROM cache_rows WHERE id = OLD.id;\n"
             "  RETURN NEW;\n"
             "END;\n"
             "$fn$;\n"
             "CREATE TRIGGER trg_audit AFTER INSERT ON users FOR EACH ROW EXECUTE FUNCTION audit_trigger();\n"),
            ("migrations/003_sqlite_trigger.sql",
             "CREATE TRIGGER trg_index_enqueue AFTER INSERT ON articles BEGIN\n"
             "  INSERT INTO knowledge_index_queue (id, op)\n"
             "  VALUES (NEW.id, CASE WHEN NEW.published = 1 THEN 'upsert' ELSE 'skip' END);\n"
             "END;\n"),
            ("migrations/004_mysql_proc.sql",
             "CREATE PROCEDURE sync_balance() BEGIN\n"
             "  IF 1 = 1 THEN\n"
             "    INSERT INTO balances (id, amt) VALUES (1, 0);\n"
             "  END IF;\n"
             "  UPDATE balances SET amt = 1 WHERE id = 1;\n"
             "END;\n"),
            ("migrations/005_do_ddl_only.sql",
             "DO $$ BEGIN\n"
             "  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'plan_tier') THEN\n"
             "    CREATE TYPE plan_tier AS ENUM ('free', 'pro', 'business');\n"
             "  END IF;\n"
             "  PERFORM 1 FROM schema_migrations WHERE name = '004_prev' FOR UPDATE;\n"
             "END $$;\n"),
            ("migrations/006_structural_backfill.sql",
             "INSERT INTO orders_v2 (id, total_minor) SELECT id, total_cents FROM orders;\n"
             "UPDATE orders_v2 SET currency = 'USD' WHERE currency IS NULL;\n"
             "UPDATE orders_v2 o SET org_id = u.org_id FROM users u WHERE o.user_id = u.id;\n"
             "UPDATE orders_v2 SET status = 'active' WHERE status = 'live';\n"
             "UPDATE users SET slug = id::text WHERE slug = '';\n"
             "DELETE FROM order_items WHERE order_id IS NULL;\n"
             "DELETE FROM order_items oi WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.id = oi.order_id);\n"),
            ("migrations/007_ledger_and_waiver.sql",
             "INSERT INTO schema_migrations (name) VALUES ('007_ledger');\n"
             "-- migration-state-safe: ISO 4217 currency reference bootstrap\n"
             "INSERT INTO currencies (code, minor_units) VALUES ('GBP', 2), ('USD', 2);\n"
             "-- migration-state-safe: immutable protocol capability bootstrap\n"
             "DO $$\nBEGIN\n  INSERT INTO capabilities (code) VALUES ('read');\nEND $$;\n"),
        ]
        for path, sql in clean_cases:
            with self.subTest(path=path):
                self.assertEqual(scan(path, sql), [])

        # End-to-end Git diff: forward-only across all 4 orgs (ADR-081 untouched legacy safe),
        # ignores tests/fixtures/non-migration SQL, skips external repos and empty base.
        base = self.commit({
            "crates/api/migrations/0001_legacy.sql":
                "INSERT INTO products (sku) VALUES ('LEGACY-SKU');\n",
        })
        head = self.commit({
            "crates/api/migrations/0001_legacy.sql":
                "INSERT INTO products (sku) VALUES ('LEGACY-SKU');\n-- untouched legacy row above\n",
            "crates/api/migrations/0163_bad_state.up.sql":
                "UPDATE products SET gtin = '5070005214103' WHERE sku = 'OZY-KEY-FGL-01';\n",
            "crates/api/migrations/0164_clean_ddl.up.sql":
                "ALTER TABLE products ADD COLUMN weight_grams integer;\n"
                "UPDATE products SET weight_grams = 0 WHERE weight_grams IS NULL;\n",
            "crates/api/migrations/fixtures/seed.sql":
                "INSERT INTO products (sku) VALUES ('TEST-SKU');\n",
            "queries/seed_helper.sql":
                "INSERT INTO products (sku) VALUES ('NON-MIGRATION-SQL');\n",
        })
        for repo in ("OzyrixLtd/website", "EpiowAI/epiow", "Cubeage/cubeage-platform", "SylphxAI/sylphx"):
            with self.subTest(repo=repo):
                status, output, rows = self.scan(base, head, repo)
                self.assertEqual(status, 1, output)
                mrows = [r for r in rows if r[2] == hq.MIGRATION_STATE_RULE]
                self.assertEqual(mrows, [("crates/api/migrations/0163_bad_state.up.sql", 1, hq.MIGRATION_STATE_RULE)])
        self.assertEqual([r for r in self.scan(base, head, "external/repo")[2]
                          if r[2] == hq.MIGRATION_STATE_RULE], [])
        self.assertEqual([r for r in self.scan("", head, "OzyrixLtd/website")[2]
                          if r[2] == hq.MIGRATION_STATE_RULE], [])

    def test_dm1127_no_product_workloads_in_infra_unit_and_git(self):
        scan = lambda path, text, old="", added=None: [
            (line, rule) for line, rule, _ in hq.infra_workload_findings(
                path, text, old,
                set(range(1, text.count("\n") + 2)) if added is None else added,
                sc.architecture,
            )
        ]

        # Positives: new product-branded addon file, new kustomization entry, new product CronJob/Argo App.
        self.assertEqual(
            scan("infra/addons/hkmt/manifests/new-game-cronjob.yaml",
                 "apiVersion: batch/v1\nkind: CronJob\nmetadata:\n  name: daily-reset\n"),
            [(1, hq.INFRA_WORKLOAD_RULE)],
        )
        self.assertEqual(
            scan("infra/addons/ozyrix/application.yaml",
                 "apiVersion: argoproj.io/v1alpha1\nkind: Application\nmetadata:\n  name: ozyrix\n"),
            [(1, hq.INFRA_WORKLOAD_RULE)],
        )
        self.assertEqual(
            scan("infra/addons/kustomization.yaml",
                 "resources:\n  - cnpg/application.yaml\n  - epiow/application.yaml\n",
                 old="resources:\n  - cnpg/application.yaml\n",
                 added={3}),
            [(3, hq.INFRA_WORKLOAD_RULE)],
        )
        self.assertEqual(
            scan("infra/addons/shared-jobs/cronjobs.yaml",
                 "apiVersion: batch/v1\nkind: CronJob\nmetadata:\n  name: hkmt-nightly-rollover\n  namespace: cubeage-hkmt\n",
                 old="apiVersion: batch/v1\nkind: CronJob\nmetadata:\n  name: cnpg-check\n",
                 added={4, 5}),
            [(4, hq.INFRA_WORKLOAD_RULE), (5, hq.INFRA_WORKLOAD_RULE)],
        )

        # Negatives: shared platform addons, personal desk workstation, family minecraft,
        # retirement/suspend edits on existing legacy product files, comments, docs/evidence.
        self.assertEqual(
            scan("infra/addons/cnpg/application.yaml",
                 "apiVersion: argoproj.io/v1alpha1\nkind: Application\nmetadata:\n  name: cnpg\n"),
            [],
        )
        self.assertEqual(
            scan("infra/addons/sylphx-platform/application.yaml",
                 "apiVersion: argoproj.io/v1alpha1\nkind: Application\nmetadata:\n  name: sylphx-platform\n"),
            [],
        )
        self.assertEqual(
            scan("infra/addons/desk/manifests/deployment.yaml",
                 "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: desk\n  namespace: kyle-desk\n"),
            [],
        )
        self.assertEqual(
            scan("infra/addons/minecraft/manifests/statefulset.yaml",
                 "apiVersion: apps/v1\nkind: StatefulSet\nmetadata:\n  name: minecraft\n"),
            [],
        )
        # Retirement edit to existing legacy hkmt manifest (no new product identity added) passes cleanly.
        old_hkmt = "apiVersion: batch/v1\nkind: CronJob\nmetadata:\n  name: hkmt-job\nspec:\n  schedule: '0 * * * *'\n"
        new_hkmt = old_hkmt + "  suspend: true\n"
        self.assertEqual(
            scan("infra/addons/hkmt/manifests/job.yaml", new_hkmt, old=old_hkmt, added={7}),
            [],
        )
        # Comment-only mention in kustomization passes cleanly.
        self.assertEqual(
            scan("infra/addons/kustomization.yaml",
                 "resources:\n  # Retired hkmt moved to Sylphx Serverless (DM #1127)\n  - cnpg/application.yaml\n",
                 old="resources:\n  - cnpg/application.yaml\n",
                 added={2}),
            [],
        )
        self.assertFalse(hq.infra_workload_path("infra/docs/hkmt-exit.md"))
        self.assertFalse(hq.infra_workload_path("infra/retirement-evidence/hkmt.yaml"))
        self.assertFalse(hq.infra_workload_path("infra/tests/hkmt_test.ts"))

        # End-to-end Git diff: enforces strictly on SylphxAI/infra, allows retirement edits,
        # ignores other repos and empty base.
        base = self.commit({
            "infra/addons/kustomization.yaml": "resources:\n  - cnpg/application.yaml\n  - hkmt/application.yaml\n",
            "infra/addons/hkmt/manifests/cron.yaml": old_hkmt,
        })
        head = self.commit({
            "infra/addons/kustomization.yaml": "resources:\n  - cnpg/application.yaml\n  - luzzy/application.yaml\n",
            "infra/addons/hkmt/manifests/cron.yaml": new_hkmt,
            "infra/addons/hkmt/manifests/extra-game-job.yaml":
                "apiVersion: batch/v1\nkind: CronJob\nmetadata:\n  name: extra\nspec:\n  schedule: '0 1 * * *'\n  concurrencyPolicy: Forbid\n  successfulJobsHistoryLimit: 1\n  failedJobsHistoryLimit: 1\n  jobTemplate:\n    spec:\n      activeDeadlineSeconds: 60\n",
            "infra/addons/cnpg/new-helper.yaml":
                "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: cnpg-helper\n",
            "infra/retirement-evidence/hkmt-exit.yaml": "retired: hkmt\n",
        })
        status, output, rows = self.scan(base, head, "SylphxAI/infra")
        self.assertEqual(status, 1, output)
        irows = [r for r in rows if r[2] == hq.INFRA_WORKLOAD_RULE]
        self.assertEqual(irows, [
            ("infra/addons/hkmt/manifests/extra-game-job.yaml", 1, hq.INFRA_WORKLOAD_RULE),
            ("infra/addons/kustomization.yaml", 3, hq.INFRA_WORKLOAD_RULE),
        ])
        self.assertEqual([r for r in self.scan(base, head, "Cubeage/hk-mahjong-tycoon")[2]
                          if r[2] == hq.INFRA_WORKLOAD_RULE], [])
        self.assertEqual([r for r in self.scan("", head, "SylphxAI/infra")[2]
                          if r[2] == hq.INFRA_WORKLOAD_RULE], [])

    def test_dm10590_unsafe_browser_launch_flags_ratchet(self):
        base = self.commit({
            "crates/browser/src/desktop.rs": "pub fn build_args() -> Vec<&'static str> { vec![] }\n",
            "src/browser.rs": "pub struct BrowserConfig;\n",
            "tests/browser_test.rs": "fn t() { let _ = \"--no-sandbox\"; }\n",
            "e2e/launch.spec.ts": "export const args = ['--no-sandbox'];\n",
        })
        clean = self.commit({
            "crates/browser/src/desktop.rs": (
                "pub fn launch(allow_ext: bool, browser: &mut Browser) {\n"
                "    // Never pass --no-sandbox or --enable-unsafe-extension-debugging unconditionally.\n"
                "    browser.extra_env.push((\"LC_CTYPE\", \"C.UTF-8\"));\n"
                "    if allow_ext {\n"
                "        browser.enable_extension_debugging();\n"
                "    }\n"
                "}\n"
                "#[cfg(test)]\n"
                "mod tests {\n"
                "    fn asserts_clean(args: &[&str]) { assert!(!args.contains(&\"--no-sandbox\")); }\n"
                "}\n"
            ),
            "src/browser.rs": (
                "pub struct BrowserConfig;\n"
                "impl BrowserConfig {\n"
                "    pub const EXTENSION_DEBUGGING_FLAG: &str = \"--enable-unsafe-extension-debugging\";\n"
                "    pub fn enable_webauthn_proxy(&mut self) -> &mut Self {\n"
                "        self.enable_extension_debugging()\n"
                "    }\n"
                "    pub fn maybe_add_ext(args: &mut Vec<&str>, allow_ext: bool) {\n"
                "        if allow_ext {\n"
                "            args.push(\"--enable-unsafe-extension-debugging\");\n"
                "        }\n"
                "    }\n"
                "}\n"
            ),
            "tests/browser_test.rs": "fn t() { let _ = (\"--no-sandbox\", \"--enable-unsafe-extension-debugging\"); }\n",
            "e2e/launch.spec.ts": "export const args = ['--no-sandbox', '--enable-unsafe-extension-debugging'];\n",
        })
        for repo in ("SylphxAI/anyagents", "SylphxAI/agent-workstation", "EpiowAI/epiow"):
            with self.subTest(clean_repo=repo):
                status, output, rows = self.scan(base, clean, repo)
                self.assertEqual(status, 0, output)
                self.assertEqual([r for r in rows if r[2] == hq.BROWSER_FLAGS_RULE], [])

        bad = self.commit({
            "crates/browser/src/desktop.rs": (
                "pub fn launch(browser: &mut Browser) {\n"
                "    let args = vec![\"--no-sandbox\", \"--enable-unsafe-extension-debugging\"];\n"
                "    browser.extra_env.push((\"LC_ALL\", crate::chromium::FILENAME_LOCALE));\n"
                "    browser.enable_extension_debugging();\n"
                "    let _ = args;\n"
                "}\n"
            ),
            "crates/browser/src/unconditional_ext.rs": (
                "pub fn boot(browser: &mut Browser) {\n"
                "    let x = 1;\n"
                "    let y = 2;\n"
                "    let z = 3;\n"
                "    browser.enable_extension_debugging();\n"
                "    let _ = (x, y, z);\n"
                "}\n"
            ),
            "crates/browser/src/raw_ext.rs": (
                "pub fn args() -> Vec<&'static str> {\n"
                "    vec![\"--enable-unsafe-extension-debugging\"]\n"
                "}\n"
            ),
        })
        status, output, rows = self.scan(clean, bad, "SylphxAI/anyagents")
        self.assertEqual(status, 1, output)
        brows = [(p, l) for p, l, r in rows if r == hq.BROWSER_FLAGS_RULE]
        self.assertEqual(brows, [
            ("crates/browser/src/desktop.rs", 2),
            ("crates/browser/src/desktop.rs", 3),
            ("crates/browser/src/desktop.rs", 4),
            ("crates/browser/src/raw_ext.rs", 2),
            ("crates/browser/src/unconditional_ext.rs", 5),
        ])

    def test_dm10996_chromium_yellow_infobar_flags_ratchet(self):
        base = self.commit({
            "crates/browser/src/interactive.rs": "pub fn args() -> Vec<&'static str> { vec![] }\n",
            "crates/cli/src/headless_smoke.rs": "pub fn args() -> Vec<&'static str> { vec![] }\n",
        })
        # Headless CI/CLI harness using --headless may use software WebGPU flags without yellow infobar
        headless_ok = self.commit({
            "crates/browser/src/interactive.rs": "pub fn args() -> Vec<&'static str> { vec![] }\n",
            "crates/cli/src/headless_smoke.rs": (
                "pub fn args() -> Vec<&'static str> {\n"
                "    vec![\"--headless=new\", \"--enable-unsafe-webgpu\", \"--enable-unsafe-swiftshader\"]\n"
                "}\n"
            ),
        })
        status, output, rows = self.scan(base, headless_ok, "SylphxAI/keel")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.BROWSER_FLAGS_RULE], [])

        # Non-headless interactive browser adding yellow-infobar or sandbox/TLS-weakening flags MUST fail
        bad = self.commit({
            "crates/browser/src/interactive.rs": (
                "pub fn args() -> Vec<&'static str> {\n"
                "    vec![\n"
                "        \"--enable-unsafe-webgpu\",\n"
                "        \"--enable-unsafe-swiftshader\",\n"
                "        \"--disable-web-security\",\n"
                "        \"--ignore-certificate-errors\",\n"
                "        \"--no-zygote\",\n"
                "        \"--disable-gpu-sandbox\",\n"
                "    ]\n"
                "}\n"
            ),
            "crates/cli/src/headless_smoke.rs": (
                "pub fn args() -> Vec<&'static str> {\n"
                "    vec![\"--headless=new\", \"--disable-web-security\"]\n"
                "}\n"
            ),
        })
        status, output, rows = self.scan(headless_ok, bad, "SylphxAI/anyagents")
        self.assertEqual(status, 1, output)
        brows = [(p, l) for p, l, r in rows if r == hq.BROWSER_FLAGS_RULE]
        self.assertEqual(brows, [
            ("crates/browser/src/interactive.rs", 3),
            ("crates/browser/src/interactive.rs", 4),
            ("crates/browser/src/interactive.rs", 5),
            ("crates/browser/src/interactive.rs", 6),
            ("crates/browser/src/interactive.rs", 7),
            ("crates/browser/src/interactive.rs", 8),
            ("crates/cli/src/headless_smoke.rs", 2),
        ])

    def test_no_new_rsa_blocks_new_deps_and_keygen_but_allows_external_verify_and_quarantine(self):
        base = self.commit({
            "crates/legacy/Cargo.toml": '[package]\nname = "legacy"\n[dependencies]\nrsa = "0.9"\n',
            "crates/auth/Cargo.toml": '[package]\nname = "auth"\n[dependencies]\njsonwebtoken = "9"\n',
            "web/package.json": '{"name":"web","dependencies":{"solid-js":"^1.9.0"}}\n',
        })
        clean = self.commit({
            # Grandfathered existing rsa dep edited on unrelated field stays allowed
            "crates/legacy/Cargo.toml": '[package]\nname = "legacy"\nversion = "0.2.0"\n[dependencies]\nrsa = "0.9"\n',
            # Dev-dependency rsa for external fixture tests stays allowed
            "crates/auth/Cargo.toml": '[package]\nname = "auth"\n[dependencies]\njsonwebtoken = "9"\n[dev-dependencies]\nrsa = "0.9"\n',
            # External OAuth/JWKS public-key verification (DecodingKey / Validation) is allowed
            "crates/auth/src/oauth.rs": (
                "pub fn verify_apple_jwt(pem: &[u8]) {\n"
                "    let _k = DecodingKey::from_rsa_pem(pem);\n"
                "    let _v = Validation::new(Algorithm::RS256);\n"
                "}\n"
                "#[cfg(test)]\nmod tests {\n"
                "    fn gen() { let _ = rsa::RsaPrivateKey::new(&mut rng, 2048); }\n"
                "}\n"
            ),
            # Quarantined external-interop adapter paths (dkim / google_play / webauthn) are allowed
            "crates/mail/src/dkim/signer.rs": "pub fn sign() { let _ = rsa::RsaPrivateKey::new(&mut rng, 2048); }\n",
            "crates/mail/dkim/Cargo.toml": '[package]\nname = "dkim"\n[dependencies]\nrsa = "0.9"\n',
            "scripts/google_play/upload.py": "from cryptography.hazmat.primitives.asymmetric import rsa\nkey = rsa.generate_private_key(65537, 2048)\n",
            # Comments and tests are allowed
            "crates/auth/src/tokens.rs": "// Never use rsa::RsaPrivateKey or openssl genrsa; use ChaCha20-Poly1305\n",
            "tests/rsa_interop_test.rs": "fn t() { let _ = rsa::RsaPrivateKey::new(&mut rng, 2048); }\n",
            # devDependencies in package.json stays allowed
            "web/package.json": '{"name":"web","dependencies":{"solid-js":"^1.9.0"},"devDependencies":{"node-rsa":"^1.1.1"}}\n',
        })
        for repo in ("SylphxAI/sylphx", "EpiowAI/epiow", "Cubeage/tycoon-engine", "OzyrixLtd/website"):
            with self.subTest(clean_repo=repo):
                status, output, rows = self.scan(base, clean, repo)
                self.assertEqual(status, 0, output)
                self.assertEqual([r for r in rows if r[2] == hq.NO_NEW_RSA_RULE], [])

        bad = self.commit({
            "crates/auth/Cargo.toml": '[package]\nname = "auth"\n[dependencies]\njsonwebtoken = "9"\nrsa = "0.9"\n',
            "web/package.json": '{"name":"web","dependencies":{"solid-js":"^1.9.0","node-rsa":"^1.1.1"}}\n',
            "crates/auth/src/signer.rs": (
                "pub fn mint(pem: &[u8]) {\n"
                "    let _k = rsa::RsaPrivateKey::new(&mut rng, 2048);\n"
                "    let _enc = EncodingKey::from_rsa_pem(pem);\n"
                "    let _hdr = Header::new(Algorithm::RS256);\n"
                "}\n"
            ),
            "web/src/keygen.ts": (
                "export function makeKey() {\n"
                "  return crypto.generateKeyPairSync('rsa', { modulusLength: 2048 });\n"
                "}\n"
            ),
            "scripts/rotate.sh": "openssl genrsa -out private.pem 2048\nssh-keygen -t rsa -b 4096 -f id_rsa\n",
            "scripts/mint.py": "key = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n",
        })
        status, output, rows = self.scan(clean, bad, "SylphxAI/sylphx")
        self.assertEqual(status, 1, output)
        rsa_rows = [(p, l) for p, l, r in rows if r == hq.NO_NEW_RSA_RULE]
        self.assertEqual(rsa_rows, [
            ("crates/auth/Cargo.toml", 5),
            ("crates/auth/src/signer.rs", 2),
            ("crates/auth/src/signer.rs", 3),
            ("crates/auth/src/signer.rs", 4),
            ("scripts/mint.py", 1),
            ("scripts/rotate.sh", 1),
            ("scripts/rotate.sh", 2),
            ("web/package.json", 1),
            ("web/src/keygen.ts", 2),
        ])

    def test_no_new_rsa_catches_android_keytool_multiline_workflows_and_java_keygen(self):
        base = self.commit({
            "tools/android/package.sh": "#!/usr/bin/env bash\nset -euo pipefail\n",
        })
        ec_clean = self.commit({
            # Exact EC replacement from Cubeage/apex-drift-keel#19 must pass
            "tools/android/package.sh": (
                "#!/usr/bin/env bash\n"
                "keytool -genkeypair -storetype PKCS12 -keystore bench.p12 -alias bench "
                "-keyalg EC -groupname secp256r1 -sigalg SHA256withECDSA -validity 1\n"
            ),
            # YAML comment must pass
            ".github/workflows/android.yml": "# Never run keytool -genkeypair -keyalg RSA\nname: Android\njobs:\n  apk:\n    runs-on: sylphx-linux-standard\n",
            # Quarantined Google Play upload adapter stays exempt
            "scripts/google_play/upload.sh": "keytool -genkeypair -keystore upload.jks -keyalg RSA -keysize 2048\n",
        })
        status, output, rows = self.scan(base, ec_clean, "Cubeage/apex-drift-keel")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.NO_NEW_RSA_RULE], [])

        bad = self.commit({
            # Exact single-line keytool regression caught by Cubeage/apex-drift-keel#19
            "tools/android/package.sh": (
                "#!/usr/bin/env bash\n"
                "keytool -genkeypair -keystore bench.jks -alias bench -keyalg RSA -keysize 2048 "
                "-validity 1 -storepass android -keypass android -dname CN=Benchmark\n"
            ),
            # Multi-line backslash-continued keytool inside workflow YAML
            ".github/workflows/android.yml": (
                "name: Android\n"
                "jobs:\n"
                "  apk:\n    runs-on: sylphx-linux-standard\n"
                "    steps:\n"
                "      - run: |\n"
                "          keytool -genkeypair \\\n"
                "            -keystore debug.jks \\\n"
                "            -keyalg RSA \\\n"
                "            -keysize 2048\n"
            ),
            # Gradle/Kotlin KeyPairGenerator RSA + openssl req -newkey rsa:2048
            "android/build.gradle.kts": 'val kpg = KeyPairGenerator.getInstance("RSA")\n',
            "scripts/csr.sh": "openssl req -x509 -newkey rsa:2048 -keyout k.pem -out c.pem\n",
        })
        status, output, rows = self.scan(ec_clean, bad, "Cubeage/apex-drift-keel")
        self.assertEqual(status, 1, output)
        rsa_rows = [(p, l) for p, l, r in rows if r == hq.NO_NEW_RSA_RULE]
        self.assertEqual(rsa_rows, [
            (".github/workflows/android.yml", 9),
            ("android/build.gradle.kts", 1),
            ("scripts/csr.sh", 1),
            ("tools/android/package.sh", 2),
        ])

    def test_keel_proprietary_perimeter_blocks_crates_io_and_oss_while_allowing_private_index_and_craton(self):
        # 1. Pre-#7592 transition base (still has publish = ["crates-io"] and legacy release.yml)
        legacy_base = self.commit({
            "Cargo.toml": '[workspace]\nmembers = ["crates/keel"]\n[workspace.package]\nlicense-file = "LICENSE"\npublish = ["crates-io"]\n',
            "crates/keel/Cargo.toml": '[package]\nname = "sylphx-keel"\nversion = "0.1.0"\npublish.workspace = true\n',
            ".github/workflows/release.yml": "name: Release\njobs:\n  pub:\n    runs-on: sylphx-linux-standard\n    steps:\n      - run: cargo publish --locked\n",
        })
        # Unrelated edit during pre-#7592 transition stays unblocked
        unrelated = self.commit({
            "crates/keel/Cargo.toml": '[package]\nname = "sylphx-keel"\nversion = "0.1.1"\npublish.workspace = true\n',
        })
        status, output, rows = self.scan(legacy_base, unrelated, "SylphxAI/keel")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.KEEL_PROPRIETARY_RULE], [])

        # #7592-style cutover to private SylphxAI/cargo-index passes cleanly
        private_main = self.commit({
            "Cargo.toml": '[workspace]\nmembers = ["crates/keel"]\n[workspace.package]\nlicense-file = "LICENSE"\npublish = ["sylphx-private"]\n',
            "crates/keel/Cargo.toml": '[package]\nname = "sylphx-keel"\nversion = "0.1.0"\npublish.workspace = true\n[dependencies]\ncraton-space = { version = "=0.3.0", registry = "sylphx-private" }\n',
            ".github/workflows/release.yml": (
                "name: Private Release\n"
                "on: [workflow_dispatch]\n"
                "jobs:\n"
                "  publish:\n"
                "    runs-on: sylphx-linux-standard\n"
                "    steps:\n"
                "      - run: python3 tools/private_registry.py --publish\n"
            ),
            # Fixture Cargo.toml under tests/fixtures stays exempt
            "crates/keel-pack/tests/fixtures/sample/Cargo.toml": '[package]\nname = "fixture"\nversion = "0.1.0"\n',
        })
        status, output, rows = self.scan(legacy_base, private_main, "SylphxAI/keel")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.KEEL_PROPRIETARY_RULE], [])

        # 2. Once private_main lands, ANY regression to crates.io, missing publish, or OSS license fails at 0s
        bad = self.commit({
            "Cargo.toml": '[workspace]\nmembers = ["crates/keel", "crates/keel-new"]\n[workspace.package]\nlicense-file = "LICENSE"\npublish = ["crates-io"]\n',
            "crates/keel-new/Cargo.toml": '[package]\nname = "sylphx-keel-new"\nversion = "0.1.0"\nlicense = "MIT"\n',
            "LICENSE-APACHE": "Apache License 2.0\n",
            ".github/workflows/release.yml": (
                "name: Private Release\n"
                "on: [workflow_dispatch]\n"
                "jobs:\n"
                "  publish:\n"
                "    runs-on: sylphx-linux-standard\n"
                "    steps:\n"
                "      - run: cargo publish --registry crates-io\n"
            ),
        })
        status, output, rows = self.scan(private_main, bad, "SylphxAI/keel")
        self.assertEqual(status, 1, output)
        keel_rows = sorted((p, l) for p, l, r in rows if r == hq.KEEL_PROPRIETARY_RULE)
        self.assertEqual(keel_rows, [
            (".github/workflows/release.yml", 7),
            ("Cargo.toml", 5),
            ("LICENSE-APACHE", 1),
            ("crates/keel-new/Cargo.toml", 1),
            ("crates/keel-new/Cargo.toml", 4),
        ])

    def test_direct_fal_key_regression(self):
        key = "FAL_" + "KEY"
        base = self.commit({"README.md": "Fixture\n"})
        bad = self.commit({
            "src/video.rs": f'let key = std::env::var("{key}")?;\n',
            "scripts/render.py": f'key = os.environ["{key}"]\n',
            "sylphx.toml": f'[env]\n{key} = "required"\n',
            "deploy/app.yaml": f'- name: {key}\n',
            "web/src/request.ts": 'const key = process.env.FAL_API' + '_KEY;\n',
        })
        for repo in (APP, ENGINE, "EpiowAI/epiow", "Cubeage/cubeage-platform", "OzyrixLtd/website"):
            with self.subTest(repo=repo):
                status, output, rows = self.scan(base, bad, repo)
                self.assertEqual(status, 1, output)
                self.assertEqual(sorted((p, n) for p, n, rule in rows if rule == hq.FAL_KEY_RULE), [
                    ("deploy/app.yaml", 1), ("scripts/render.py", 1), ("src/video.rs", 1),
                    ("sylphx.toml", 2), ("web/src/request.ts", 1),
                ])
        clean = self.commit({"src/video.rs": 'let key = std::env::var("SYLPHX_API_KEY")?;\n'})
        status, output, rows = self.scan(bad, clean, APP)
        self.assertEqual(status, 0, output)
        self.assertEqual(rows, [])

    def test_no_legacy_ai_completions_endpoint_ratchet(self):
        base = self.commit({
            "crates/app/src/ai.rs": 'pub const EP: &str = "/v1/responses";\n',
        })
        clean = self.commit({
            "crates/app/src/ai.rs": (
                '// Legacy /v1/chat/completions is retired; always use Responses API.\n'
                'pub fn url(base: &str) -> String { format!("{base}/v1/responses") }\n'
                '#[cfg(test)]\nmod tests {\n  const LEGACY: &str = "/v1/chat/completions";\n}\n'
            ),
            "web/src/ai.ts": 'export const endpoint = `${base}/v1/responses`;\n',
        })
        status, output, rows = self.scan(base, clean, "SylphxAI/growth")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.LEGACY_AI_COMPLETIONS_RULE], [])

        # Gateway / BYO protocol-proxy servers stay exempt
        gw_head = self.commit({
            "services/ai/crates/ai-server/src/routes.rs": 'const LEGACY: &str = "/v1/chat/completions";\n',
        })
        status, output, rows = self.scan(base, gw_head, "SylphxAI/sylphx")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.LEGACY_AI_COMPLETIONS_RULE], [])

        # Internal product apps across all 4 orgs fail at 0s on new legacy completions callers
        bad = self.commit({
            "crates/app/src/ai.rs": 'let url = format!("{}/v1/chat/completions", base);\n',
            "crates/app/src/old.rs": 'let url = format!("{}/v1/completions", base);\n',
            "web/src/client.ts": 'await openai.chat.completions.create({ model });\n',
            "scripts/art.py": 'resp = post("/chat/completions", payload)\n',
        })
        for repo in ("SylphxAI/growth", "EpiowAI/epiow-minutes", "Cubeage/cubeage-platform"):
            with self.subTest(repo=repo):
                status, output, rows = self.scan(clean, bad, repo)
                self.assertEqual(status, 1, output)
                hits = sorted((p, l) for p, l, r in rows if r == hq.LEGACY_AI_COMPLETIONS_RULE)
                self.assertEqual(hits, [
                    ("crates/app/src/ai.rs", 1),
                    ("crates/app/src/old.rs", 1),
                    ("scripts/art.py", 1),
                    ("services/ai/crates/ai-server/src/routes.rs", 1),
                    ("web/src/client.ts", 1),
                ])

    def test_no_cell_asymmetry_drift_ratchet(self):
        # 1. SylphxAI/infra: shrinking deferred.yaml & retiring hands-spill passes; adding new deferral or hands-spill fails at 0s
        infra_base = self.commit({
            "infra/cells/fr1/deferred/deferred.yaml": (
                "apps:\n"
                "  openbao.yaml:\n"
                "    gate: G4\n"
                "  platform-egress.yaml: {gate: G4}\n"
                "patches: {}\n"
            ),
            "infra/cells/fr1/addons/kustomization.yaml": "resources:\n  - openbao.yaml\n",
        })
        shrunk = self.commit({
            "infra/cells/fr1/deferred/deferred.yaml": (
                "apps:\n"
                "  platform-egress.yaml: {gate: G4}\n"
                "patches: {}\n"
            ),
            "infra/cells/fr1/addons/kustomization.yaml": "resources:\n  - openbao.yaml\n  - edge.yaml\n",
        })
        status, output, rows = self.scan(infra_base, shrunk, "SylphxAI/infra")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.CELL_SYMMETRY_RULE], [])

        regressed_infra = self.commit({
            "infra/cells/fr1/deferred/deferred.yaml": (
                "apps:\n"
                "  platform-egress.yaml: {gate: G4}\n"
                "  new-deferred-gate.yaml:\n"
                "    gate: G9\n"
                "patches: {}\n"
            ),
            "infra/cells/us1/addons/hands-spill.yaml": "kind: Application\nmetadata:\n  name: hands-spill\n",
            "infra/cells/fr1/addons/kustomization.yaml": "resources:\n  - openbao.yaml\n  - hands-spill.yaml\n",
        })
        status, output, rows = self.scan(shrunk, regressed_infra, "SylphxAI/infra")
        self.assertEqual(status, 1, output)
        sym_rows = sorted((p, l) for p, l, r in rows if r == hq.CELL_SYMMETRY_RULE)
        self.assertEqual(sym_rows, [
            ("infra/cells/fr1/addons/kustomization.yaml", 3),
            ("infra/cells/fr1/deferred/deferred.yaml", 3),
            ("infra/cells/us1/addons/hands-spill.yaml", 1),
        ])

        # 2. SylphxAI/sylphx: flipping gra/gra-c1 active/ready passes; downgrading active->coming-soon or ready->reserved fails at 0s
        cells_base = self.commit({
            "contracts/cells.toml": (
                '[[region]]\nslug = "gra"\ninitial_status = "coming-soon"\n'
                '[[cell]]\nid = "gra-c1"\n[cell.initial]\nstatus = "reserved"\n'
            ),
        })
        cells_promoted = self.commit({
            "contracts/cells.toml": (
                '[[region]]\nslug = "gra"\ninitial_status = "active"\n'
                '[[cell]]\nid = "gra-c1"\n[cell.initial]\nstatus = "ready"\n'
            ),
        })
        status, output, rows = self.scan(cells_base, cells_promoted, "SylphxAI/sylphx")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.CELL_SYMMETRY_RULE], [])

        cells_downgraded = self.commit({
            "contracts/cells.toml": (
                '[[region]]\nslug = "gra"\ninitial_status = "coming-soon"\n'
                '[[cell]]\nid = "gra-c1"\n[cell.initial]\nstatus = "reserved"\n'
            ),
        })
        status, output, rows = self.scan(cells_promoted, cells_downgraded, "SylphxAI/sylphx")
        self.assertEqual(status, 1, output)
        self.assertEqual(sorted((p, l) for p, l, r in rows if r == hq.CELL_SYMMETRY_RULE), [
            ("contracts/cells.toml", 2),
            ("contracts/cells.toml", 5),
        ])


    def test_no_string_matched_retry_whitelist_ratchet(self):
        base = self.commit({
            "crates/worker/src/retry.rs": "pub enum FaultClass { Transient, Terminal }\n",
        })
        clean = self.commit({
            "crates/worker/src/retry.rs": (
                "// Never match raw OS error strings like os error 17; use FaultClass.\n"
                "pub fn should_retry(class: FaultClass) -> bool { matches!(class, FaultClass::Transient) }\n"
                "pub fn format_err() -> String { \"EXEC_OUTCOME_UNKNOWN\".to_owned() }\n"
                "#[cfg(test)]\nmod tests {\n"
                "  fn ok(e: &str) -> bool { e.contains(\"os error 17\") }\n"
                "}\n"
            ),
        })
        status, output, rows = self.scan(base, clean, "SylphxAI/anyagents")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.RETRY_STRING_WHITELIST_RULE], [])

        bad = self.commit({
            "crates/worker/src/retry.rs": (
                "pub fn classify(err: &str) -> Option<&'static str> {\n"
                "    if err.contains(\"EXEC_OUTCOME_UNKNOWN\") { return Some(\"exec\"); }\n"
                "    match err.trim() {\n"
                "        \"cannot admit: File exists (os error 17)\" => Some(\"lock\"),\n"
                "        _ => None,\n"
                "    }\n"
                "}\n"
            ),
            "web/src/retry.ts": "export const retryable = (e: string) => e.includes('connection reset');\n",
        })
        for repo in ("SylphxAI/anyagents", "EpiowAI/epiow-minutes", "Cubeage/hk-mahjong-tycoon"):
            with self.subTest(repo=repo):
                status, output, rows = self.scan(clean, bad, repo)
                self.assertEqual(status, 1, output)
                hits = sorted((p, l) for p, l, r in rows if r == hq.RETRY_STRING_WHITELIST_RULE)
                self.assertEqual(hits, [
                    ("crates/worker/src/retry.rs", 2),
                    ("crates/worker/src/retry.rs", 4),
                    ("web/src/retry.ts", 1),
                ])

    def test_no_public_saas_plumbing_leak_ratchet(self):
        base = self.commit({
            "crates/api/src/routes.rs": 'pub const PAUSE: &str = "/v1/agents/{id}/pause";\n',
        })
        clean = self.commit({
            "crates/api/src/routes.rs": (
                'pub const RESUME: &str = "/v1/agents/{id}/resume";\n'
                'pub const INTERNAL: &str = "/v1/internal/agents/{id}/wake";\n'
                'pub struct AgentView { pub status: String }\n'
            ),
            "crates/api/src/admin/recovery.rs": (
                'pub const ADMIN_WAKE: &str = "/v1/agents/{id}/wake";\n'
                'pub struct AdminDebug { pub sandbox_binding: Option<String> }\n'
            ),
            "contracts/v1/agent.proto": "service AgentService { rpc ResumeAgent(Req) returns (Res); }\n",
        })
        status, output, rows = self.scan(base, clean, "SylphxAI/anyagents")
        self.assertEqual(status, 0, output)
        self.assertEqual([r for r in rows if r[2] == hq.PUBLIC_SAAS_PLUMBING_RULE], [])

        bad = self.commit({
            "crates/api/src/routes.rs": (
                'pub const WAKE: &str = "/v1/agents/{id}/wake";\n'
                'pub const RESET: &str = "/v1/agents/{id}/reset_session";\n'
                'pub struct PublicAgent {\n'
                '    pub sandbox_binding: Option<String>,\n'
                '    pub needs_resume: bool,\n'
                '}\n'
            ),
            "contracts/v1/cell.proto": "service CellService {\n  rpc PlaceCellWake(Req) returns (Res);\n}\n",
            "services/app/contract/openapi.json": '{"properties": {"last_failed_turn": {"type": "string"}}}\n',
        })
        for repo in ("SylphxAI/anyagents", "SylphxAI/sylphx", "EpiowAI/epiow-desk"):
            with self.subTest(repo=repo):
                status, output, rows = self.scan(clean, bad, repo)
                self.assertEqual(status, 1, output)
                hits = sorted((p, l) for p, l, r in rows if r == hq.PUBLIC_SAAS_PLUMBING_RULE)
                self.assertEqual(hits, [
                    ("contracts/v1/cell.proto", 2),
                    ("crates/api/src/routes.rs", 1),
                    ("crates/api/src/routes.rs", 2),
                    ("crates/api/src/routes.rs", 4),
                    ("crates/api/src/routes.rs", 5),
                    ("services/app/contract/openapi.json", 1),
                ])



del GitTest  # use its Git fixture without collecting its independent test cases
