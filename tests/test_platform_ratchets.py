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
        rules = {hq.APP_RULE, hq.ENGINE_RULE, hq.CRATON_RULE}
        self.assertTrue(rules <= set(profile["rules"]))
        self.assertTrue(rules.isdisjoint(sc.adoption.current_rules()))


class PlatformGitTest(unittest.TestCase):
    setUp = GitTest.setUp
    tearDown = GitTest.tearDown
    git = GitTest.git
    commit = GitTest.commit
    check = GitTest.check

    def scan(self, base, head, repo):
        status, output = self.check(base, head, repo)
        report = json.loads((Path(self.repo) / ".git/report.json").read_text())
        rows = [r for r in report["new_line_ratchets"] if r["rule"] in {hq.APP_RULE, hq.ENGINE_RULE, hq.CRATON_RULE}]
        return status, output, [(r["path"], r["line"], r["rule"]) for r in rows]

    def test_axis_a_uses_product_classification_not_org_or_repo_prefix(self):
        base = self.commit({"README.md": "Fixture\n"})
        head = self.commit({APP_PATH: f'const base = "{URL}";\nconst old = "api.data.sylphx.com";\n'})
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

    def test_craton_purity_enforces_periodic_table_dag_nostd_and_brand_perimeter(self):
        repo = "SylphxAI/craton"
        members_toml = ",\n".join(f'  "crates/{m}"' for m in sorted(hq.CRATON_MEMBERS))
        root_toml = f'[workspace]\nmembers = [\n{members_toml},\n]\n'
        base = self.commit({
            "Cargo.toml": root_toml,
            "crates/craton-core/Cargo.toml": '[package]\nname = "craton-core"\n[dependencies]\n',
            "crates/craton-core/src/lib.rs": "#![no_std]\npub fn ok() -> u32 { 1 }\n",
            "crates/craton-space/Cargo.toml": '[package]\nname = "craton-space"\n[dependencies]\ncraton-core = { path = "../craton-core" }\n',
            "crates/craton-space/src/lib.rs": "#![no_std]\n// std::vec comment and \"std::io\" literal allowed\npub const ZERO: usize = 0;\n",
        })
        # Clean dev-dependency + clean no_std module pass with 0 findings.
        clean = self.commit({
            "crates/craton-space/Cargo.toml": (
                '[package]\nname = "craton-space"\n'
                '[dependencies]\ncraton-core = { path = "../craton-core" }\n'
                '[dev-dependencies]\ntokio = "1"\n'
            ),
            "crates/craton-space/src/bounds.rs": 'pub fn id(x: u64) -> u64 { x }\n',
        })
        status, output, rows = self.scan(base, clean, repo)
        self.assertEqual(status, 0, output)
        self.assertEqual(rows, [])

        # Violations: 12th crate, cross-pillar dep, forbidden runtime dep, core internal dep,
        # deleted #![no_std] (zero added lines), std:: usage, brand leak, patent ID, root member drift.
        bad = self.commit({
            "Cargo.toml": '[workspace]\nmembers = ["crates/craton-core", "crates/craton-extra"]\n',
            "crates/craton-extra/src/lib.rs": "#![no_std]\n",
            "crates/craton-core/Cargo.toml": '[package]\nname = "craton-core"\n[dependencies]\ncraton-code = { path = "../craton-code" }\n',
            "crates/craton-core/src/lib.rs": "pub fn ok() -> u32 { 1 }\n",
            "crates/craton-space/Cargo.toml": (
                '[package]\nname = "craton-space"\n'
                '[dependencies]\ncraton-core = { path = "../craton-core" }\n'
                'craton-num = { path = "../craton-num" }\n'
                'tokio = "1"\n'
            ),
            "crates/craton-space/src/bounds.rs": "pub fn bad() { let _ = std::cmp::min(1, 2); }\n",
            "README.md": "Built for Sylphx and replaces US7616204B2.\n",
        })
        status, output, rows = self.scan(clean, bad, repo)
        self.assertEqual(status, 1, output)
        hit_paths = {path for path, _, rule in rows if rule == hq.CRATON_RULE}
        self.assertEqual(hit_paths, {
            "Cargo.toml",
            "crates/craton-extra/src/lib.rs",
            "crates/craton-core/Cargo.toml",
            "crates/craton-core/src/lib.rs",
            "crates/craton-space/Cargo.toml",
            "crates/craton-space/src/bounds.rs",
            "README.md",
        })
        # Never fires on non-craton repositories.
        self.assertEqual(
            [r for r in self.scan(clean, bad, ENGINE)[2] if r[2] == hq.CRATON_RULE],
            [],
        )


del GitTest  # use its Git fixture without collecting its independent test cases
