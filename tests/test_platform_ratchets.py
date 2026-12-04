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
        rules = {hq.APP_RULE, hq.ENGINE_RULE, hq.CRATON_RULE, hq.CONTAMINATION_RULE}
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
                if r["rule"] in {hq.APP_RULE, hq.ENGINE_RULE, hq.CRATON_RULE, hq.CONTAMINATION_RULE}]
        return status, output, [(r["path"], r["line"], r["rule"]) for r in rows]

    def test_axis_a_uses_product_classification_not_org_or_repo_prefix(self):
        base = self.commit({"README.md": "Fixture\n"})
        head = self.commit({APP_PATH: f'const base = "{URL}";\nconst old = "api.storage.sylphx.com";\n'})
        for repository in (APP, "SYLPHXAI/NUTRI", "EpiowAI/epiow", "Cubeage/hk-mahjong-tycoon",
                           "Cubeage/cubeage-platform", "OzyrixLtd/website"):
            with self.subTest(repository=repository):
                status, output, rows = self.scan(base, head, repository)
                self.assertEqual(status, 1, output)
                self.assertEqual(rows, [(APP_PATH, i, hq.APP_RULE) for i in (1, 2)])
        for repository in (ENGINE, "SylphxAI/keel", "SylphxAI/anyagents", "SylphxAI/infra", "SylphxAI/.github",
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
            "crates/craton-space/src/lib.rs": "#![no_std]\n// std::vec comment and \"std::io\" literal allowed\npub const ZERO: usize = 0;\n",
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
            ".github/workflows/verify.yml": (
                "name: Verify\njobs:\n  ci:\n    steps:\n"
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
            "crates/craton-space/Cargo.toml",
            "crates/craton-space/src/bounds.rs",
            "arena/Cargo.toml",
            "README.md",
        })
        # Verify missing publish, publish = true, publish = [], and publish.workspace = true all fail.
        for pub_line in ("", "publish = true\n", 'publish = ["crates-io"]\n', "publish = []\n", "publish.workspace = true\n"):
            with self.subTest(publish=pub_line.strip() or "<missing>"):
                toml = f'[package]\nname = "craton-num"\n{pub_line}[dependencies]\ncraton-core = {{ path = "../craton-core" }}\n'
                found = list(hq.craton_findings("crates/craton-num/Cargo.toml", toml, set(), sc.architecture))
                self.assertTrue(any("publish = false" in reason for _, _, reason in found), found)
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
            "migrations/001_backfill.sql": "UPDATE t SET u = replace(u, 'api.data.sylphx.com', 'api.sylphx.com');\n",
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


del GitTest  # use its Git fixture without collecting its independent test cases
