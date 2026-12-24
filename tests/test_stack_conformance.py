#!/usr/bin/env python3
"""Tests for the stack-conformance ratchet."""

from __future__ import annotations

import contextlib
import json
import importlib.util
import io
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "stack_conformance", ROOT / ".github" / "actions" / "stack-conformance" / "stack_conformance.py")
sc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sc)

class WithoutSources:
    """Immutable checker tree with selected dependency blobs removed."""

    def __init__(self, tree, *paths):
        self.tree, self.removed = tree, frozenset(paths)

    def paths(self):
        return [path for path in self.tree.paths() if path not in self.removed]

    def read(self, path):
        return None if path in self.removed else self.tree.read(path)


BUN = "FROM oven/bun:1.4.0-alpine@sha256:abc AS builder\nRUN bun install\nFROM oven/bun:1.4.0-alpine AS runner\nCMD [\"bun\", \"run\", \"src/main.ts\"]\n"
NITRO = 'FROM node:22-alpine\nCMD ["node", ".output/server/index.mjs"]\n'
RUST = "FROM rust:1.90 AS build\nFROM gcr.io/distroless/cc-debian12\nCMD [\"/app\"]\n"
TOML = """
[project]
name = "t"

[database.migrations]
engine = "{engine}"

[[services]]
name = "api"
[services.build]
strategy = "dockerfile"
dockerfile = "{dockerfile}"
"""


class DeparturesTest(unittest.TestCase):
    def test_rust_and_sylphx_migrate_are_clean(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="crates/api/Dockerfile"),
            "crates/api/Dockerfile": RUST,
        })
        self.assertEqual(sc.departures(t), [])

    def test_sylphx_migration_engine_is_clean_case_insensitively(self):
        for engine in ("sylphx", "SYLPHX", "Sylphx"):
            with self.subTest(engine=engine):
                t = sc.DictTree({"services/api/sylphx.toml": f'[database.migrations]\nengine = "{engine}"\n'})
                self.assertEqual(sc.departures(t), [])

    def test_non_default_migration_engines_are_departures(self):
        for engine in ("atlas", "ATLAS", "drizzle", "prisma", "typeorm"):
            with self.subTest(engine=engine):
                t = sc.DictTree({"services/api/sylphx.toml": f'[database.migrations]\nengine = "{engine}"\n'})
                self.assertEqual(sc.departures(t), [f"migrations services/api/sylphx.toml {engine}"])

    def test_bun_service_without_a_web_framework_is_a_departure(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="apps/api/Dockerfile"),
            "apps/api/Dockerfile": BUN,
            "apps/api/package.json": '{"dependencies": {"postgres": "3"}}',
        })
        self.assertEqual(sc.departures(t), ["bun-node-service apps/api/Dockerfile"])

    def test_next_web_app_on_node_only_reports_its_web_runtime(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="apps/web/Dockerfile"),
            "apps/web/Dockerfile": "FROM oven/bun AS b\nFROM node:22-alpine AS runner\nCMD [\"node\", \"server.js\"]\n",
            "apps/web/package.json": '{"dependencies": {"next": "16"}}',
        })
        self.assertEqual(sc.departures(t), ["web-runtime apps/web/package.json next"])

    def test_each_solidstart_dependency_identifies_a_web_app(self):
        for field, name in (("dependencies", "@solidjs/start"),
                            ("dependencies", "solid-js"),
                            ("devDependencies", "vinxi")):
            with self.subTest(dependency=name):
                t = sc.DictTree({
                    "sylphx.toml": TOML.format(engine="sylphx", dockerfile="Dockerfile"),
                    "Dockerfile": NITRO,
                    "package.json": json.dumps({field: {name: "1"}}),
                })
                self.assertEqual(sc.departures(t), [])

    def test_final_stage_alias_is_followed(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="Dockerfile"),
            "Dockerfile": "FROM node:22 AS base\nFROM base\n",
            "package.json": "{}",
        })
        self.assertEqual(sc.departures(t), ["bun-node-service Dockerfile"])

    def test_a_non_javascript_entrypoint_on_a_bun_base_is_not_a_service(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="migrator/Dockerfile"),
            "migrator/Dockerfile": 'FROM oven/bun:1.4\nENTRYPOINT ["atlas"]\nCMD ["migrate", "apply"]\n',
        })
        self.assertEqual(sc.departures(t), [])

    def test_monorepo_legacy_web_app_named_by_the_command_is_not_a_backend(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="Dockerfile"),
            "Dockerfile": 'FROM oven/bun:1-alpine AS runner\nWORKDIR /app\nCMD ["bun", "apps/web/server.js"]\n',
            "package.json": '{"workspaces": ["apps/*"]}',
            "apps/web/package.json": '{"dependencies": {"next": "16"}}',
        })
        self.assertEqual(sc.departures(t), ["web-runtime apps/web/package.json next"])

    def test_nested_build_output_uses_the_nearest_web_package(self):
        for script in ("apps/web/.output/server/index.mjs", "/app/apps/web/.output/server/index.mjs"):
            with self.subTest(script=script):
                t = sc.DictTree({
                    "sylphx.toml": TOML.format(engine="sylphx", dockerfile="Dockerfile"),
                    "Dockerfile": f'FROM node:24\nCMD ["node", "{script}"]\n',
                    "package.json": '{"workspaces": ["apps/*"]}',
                    "apps/web/package.json": '{"devDependencies": {"vite": "8"}}',
                })
                self.assertEqual(sc.departures(t), [])

    def test_nested_node_service_does_not_inherit_a_framework_from_another_package(self):
        for script, inner_package in (
            ("apps/api/.output/server/index.mjs", "apps/api/package.json"),
            ("apps/web/tools/dist/server.mjs", "apps/web/tools/package.json"),
        ):
            with self.subTest(script=script):
                t = sc.DictTree({
                    "sylphx.toml": TOML.format(engine="sylphx", dockerfile="Dockerfile"),
                    "Dockerfile": f'FROM node:24\nCMD ["node", "{script}"]\n',
                    "package.json": '{"workspaces": ["apps/*"]}',
                    "apps/web/package.json": '{"devDependencies": {"vite": "8"}}',
                    inner_package: '{"dependencies": {"postgres": "3"}}',
                })
                self.assertEqual(sc.departures(t), ["bun-node-service Dockerfile"])

    def test_shell_form_command_on_a_bun_base_is_a_service(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="worker/Dockerfile"),
            "worker/Dockerfile": "FROM oven/bun:1.4\nCMD sh worker/start.sh\n",
        })
        self.assertEqual(sc.departures(t), ["bun-node-service worker/Dockerfile"])

    def test_entrypoint_script_wrapping_bun_is_a_service(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="backend/Dockerfile"),
            "backend/Dockerfile": 'FROM oven/bun:1.4\nENTRYPOINT ["./entrypoint.sh"]\nCMD ["bun", "run", "web-prod"]\n',
        })
        self.assertEqual(sc.departures(t), ["bun-node-service backend/Dockerfile"])

    def test_server_framework_dependency_is_a_departure(self):
        t = sc.DictTree({
            "server/package.json": '{"dependencies": {"hono": "4", "zod": "3"}}',
            "web/package.json": '{"devDependencies": {"express": "5"}}',
            "node_modules/x/package.json": '{"dependencies": {"express": "5"}}',
        })
        self.assertEqual(sc.departures(t), ["ts-server server/package.json hono"])

    def test_dockerfile_relative_to_a_nested_manifest(self):
        t = sc.DictTree({
            "svc/sylphx.toml": TOML.format(engine="custom", dockerfile="Dockerfile"),
            "svc/Dockerfile": BUN,
            "svc/package.json": "{}",
        })
        self.assertEqual(sc.departures(t), [
            "bun-node-service svc/Dockerfile", "migrations svc/sylphx.toml custom"])

    def test_line_reader_matches_tomllib(self):
        text = TOML.format(engine="drizzle", dockerfile="a/Dockerfile")
        data = sc.parse_toml_lines(text)
        self.assertEqual(data["database"]["migrations"]["engine"], "drizzle")
        self.assertEqual(sc.dockerfiles(data), ["a/Dockerfile"])

    def test_solar2d_project_is_a_departure(self):
        t = sc.DictTree({
            "build.settings": "settings = { orientation = { default = 'portrait' } }\n",
            "main.lua": "display.setStatusBar(display.HiddenStatusBar)\n",
        })
        self.assertEqual(sc.departures(t), ["solar2d build.settings"])
        t_without_main = sc.DictTree({
            "build.settings": "settings = { orientation = { default = 'portrait' } }\n",
        })
        self.assertEqual(sc.departures(t_without_main), [])


    def test_runtime_dependencies_include_aliases_optional_and_target_specific_declarations(self):
        t = sc.DictTree({
            "apps/web/package.json": json.dumps({"optionalDependencies": {"ui": "npm:react@19"},
                                                "dependencies": {"next": "16", "drizzle-orm": "1"},
                                                "devDependencies": {"drizzle-kit": "1"}}),
            "crates/api/Cargo.toml": "[package]\nname = 'api'\n"
                                     "[target.'cfg(unix)'.dependencies]\n"
                                     "localdb = { package = 'rusqlite', version = '0.38', optional = true }\n",
            "Cargo.toml": "[workspace]\nmembers = ['crates/worker']\n"
                          "[workspace.dependencies.sql]\npackage = 'rusqlite'\nversion = '0.38'\n",
            "crates/worker/Cargo.toml": "[package]\nname = 'worker'\n[dependencies.sql]\nworkspace = true\n",
        })
        self.assertEqual(sc.departures(t), [
            "migration-package apps/web/package.json drizzle-kit",
            "migration-package apps/web/package.json drizzle-orm",
            "sqlite-runtime crates/api/Cargo.toml rusqlite",
            "sqlite-runtime crates/worker/Cargo.toml rusqlite",
            "web-runtime apps/web/package.json next",
            "web-runtime apps/web/package.json react",
        ])

    def test_competitor_web_runtime_in_benchmark_harnesses_is_not_a_departure(self):
        t = sc.DictTree({
            "tools/bench/compare_radix/package.json": '{"dependencies":{"react":"19"}}',
            "benches/react/package.json": '{"dependencies":{"react":"19"}}',
            "tools/benchmarks/nested/web/package.json": '{"optionalDependencies":{"ui":"npm:next@16"}}',
        })
        self.assertEqual(sc.departures(t), [])

    def test_product_and_non_benchmark_packages_still_report_web_runtime(self):
        for path in (
            "package.json", "web/package.json", "apps/demo/package.json", "packages/ui/package.json",
            "apps/bench/package.json", "web/benches/ui/package.json", "packages/benchmarks/package.json",
            "monorepo/apps/bench/package.json", "tools/bench-utils/package.json",
        ):
            with self.subTest(path=path):
                t = sc.DictTree({path: '{"dependencies":{"react":"19"},'
                                       '"optionalDependencies":{"ui":"npm:next@16"}}'})
                self.assertEqual(sc.departures(t), [f"web-runtime {path} next", f"web-runtime {path} react"])

    def test_benchmark_scope_does_not_exempt_deployed_web_packages(self):
        parent = "tools/bench/compare"
        package = f"{parent}/package.json"
        for deployment in (
            {f"{parent}/sylphx.toml": 'version = "1"\n'},
            {"sylphx.toml": TOML.format(engine="sylphx", dockerfile=f"{parent}/Dockerfile"),
             f"{parent}/Dockerfile": 'FROM nginx:alpine\n'},
            {"sylphx.toml": TOML.format(engine="sylphx", dockerfile="Dockerfile"),
             "Dockerfile": f'FROM node:24\nCMD ["node", "/app/{parent}/dist/server.js"]\n'},
        ):
            with self.subTest(deployment=deployment):
                t = sc.DictTree({**deployment, package: '{"dependencies":{"react":"19"}}',
                                 "tools/bench/other/package.json": '{"dependencies":{"next":"16"}}'})
                self.assertEqual(sc.departures(t), [f"web-runtime {package} react"])

    def test_benchmark_web_exemption_does_not_change_other_departures(self):
        parent = "benches/compare"
        t = sc.DictTree({
            f"{parent}/package.json": '{"dependencies":{"react":"19","hono":"4","drizzle-orm":"1"}}',
            f"{parent}/Cargo.toml": "[package]\nname = 'compare'\n[dependencies]\nrusqlite = '0.38'\n",
            f"{parent}/atlas.hcl": "",
        })
        self.assertEqual(sc.departures(t), [
            f"migration-config {parent}/atlas.hcl atlas",
            f"migration-package {parent}/package.json drizzle-orm",
            f"sqlite-runtime {parent}/Cargo.toml rusqlite",
            f"ts-server {parent}/package.json hono",
        ])

    def test_only_runtime_react_and_sqlite_count(self):
        t = sc.DictTree({
            "apps/web/package.json": '{"devDependencies":{"react":"19","next":"16"},'
                                     '"peerDependencies":{"react":"19"}}',
            "Cargo.toml": "[workspace.dependencies]\nrusqlite = '0.38'\n",
            "apps/api/Cargo.toml": "[package]\nname = 'api'\n[dev-dependencies]\nrusqlite = '0.38'\n"
                                   "[build-dependencies]\nrusqlite = '0.38'\n",
            "vendor/atlas.hcl": "",
            "apps/web/.output/drizzle.config.ts": "",
        })
        self.assertEqual(sc.departures(t), [])

    def test_legacy_web_container_only_reports_its_web_runtime(self):
        t = sc.DictTree({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="apps/web/Dockerfile"),
            "apps/web/Dockerfile": 'FROM node:22\nCMD ["npm", "start"]\n',
            "apps/web/package.json": '{"dependencies":{"react":"19","next":"16"}}',
        })
        self.assertEqual(sc.departures(t), [
            "web-runtime apps/web/package.json next", "web-runtime apps/web/package.json react",
        ])


class DecideTest(unittest.TestCase):
    FOUND = ["migrations sylphx.toml drizzle", "ts-server api/package.json hono"]

    def test_baselined_departures_pass(self):
        base = set(self.FOUND)
        self.assertEqual(sc.decide(self.FOUND, set(self.FOUND), base), [])

    def test_a_new_departure_fails(self):
        errors = sc.decide(self.FOUND, {self.FOUND[0]}, {self.FOUND[0]})
        self.assertEqual(len(errors), 1)
        self.assertIn("new departure", errors[0])
        self.assertIn("hono", errors[0])

    def test_adding_to_the_baseline_fails(self):
        errors = sc.decide(self.FOUND, set(self.FOUND), {self.FOUND[0]})
        self.assertTrue(any("baseline grew" in e for e in errors))
        self.assertTrue(any("new departure" in e for e in errors))

    def test_a_stale_line_emits_a_notice_without_errors(self):
        notices = []
        self.assertEqual(sc.decide(self.FOUND[:1], set(self.FOUND), set(self.FOUND), notice=notices.append), [])
        self.assertEqual(len(notices), 1)
        self.assertIn("stale baseline line", notices[0])

    def test_removing_a_departure_and_its_line_passes(self):
        self.assertEqual(sc.decide(self.FOUND[:1], {self.FOUND[0]}, set(self.FOUND)), [])

    def test_first_adoption_seeds_only_inherited_findings(self):
        existing = set(self.FOUND[:1])
        self.assertEqual(sc.decide(self.FOUND[:1], existing, None, previous=existing), [])
        errors = sc.decide(self.FOUND, set(self.FOUND), None, previous=existing)
        self.assertIn("baseline grew: '" + self.FOUND[1] + "'", errors[0])
        self.assertIn("new departure from the default stack: '" + self.FOUND[1] + "'", errors[1])

    def test_no_baseline_anywhere_fails_every_departure(self):
        self.assertEqual(len(sc.decide(self.FOUND, None, None)), 2)

    def test_baseline_comments_and_spacing(self):
        parsed = sc.parse_baseline("# header\n\nts-server  api/package.json hono  # rewrite booked\n")
        self.assertEqual(parsed, {"ts-server api/package.json hono"})
        self.assertIsNone(sc.parse_baseline(None))

    def test_approved_departure_relocation_requires_exact_repo_base_presence_and_source_removal(self):
        src = "sqlite-runtime crates/sylphx-agent-kernel/Cargo.toml rusqlite"
        dest = "sqlite-runtime crates/spiron-cli/Cargo.toml rusqlite"
        notices = []
        self.assertEqual(
            sc.decide([dest], set(), set(), previous={src}, repository="SylphxAI/sylphx", notice=notices.append),
            [],
        )
        self.assertTrue(any("approved departure relocation" in n and src in n for n in notices))
        # Duplicating the departure in both crates must still fail.
        dup_errors = sc.decide([src, dest], set(), set(), previous={src}, repository="SylphxAI/sylphx")
        self.assertTrue(any("new departure" in e and dest in e for e in dup_errors))
        # Source must have existed at base.
        absent_errors = sc.decide([dest], set(), set(), previous=set(), repository="SylphxAI/sylphx")
        self.assertTrue(any("new departure" in e and dest in e for e in absent_errors))
        # Different repository cannot claim the relocation.
        other_repo_errors = sc.decide([dest], set(), set(), previous={src}, repository="EpiowAI/epiow")
        self.assertTrue(any("new departure" in e and dest in e for e in other_repo_errors))
        # Base-less audit cannot accept an unrecorded relocation.
        baseless_errors = sc.decide([dest], set(), set(), previous=None, repository="SylphxAI/sylphx")
        self.assertTrue(any("new departure" in e and dest in e for e in baseless_errors))
        # Unapproved destination in the same repo must still fail.
        unapproved = "sqlite-runtime services/ai/crates/ai-server/Cargo.toml rusqlite"
        unapproved_errors = sc.decide([unapproved], set(), set(), previous={src}, repository="SylphxAI/sylphx")
        self.assertTrue(any("new departure" in e and unapproved in e for e in unapproved_errors))
        # Recording dest in baseline without a recorded src at base still fails baseline growth.
        unrecorded_grow = sc.decide([dest], {dest}, set(), previous={src}, repository="SylphxAI/sylphx")
        self.assertTrue(any("baseline grew" in e and dest in e for e in unrecorded_grow))
        # Recorded 1-to-1 baseline swap passes only when src is removed from both source and baseline.
        self.assertEqual(
            sc.decide([dest], {dest}, {src}, previous={src}, repository="SylphxAI/sylphx"),
            [],
        )
        both_recorded = sc.decide([dest], {src, dest}, {src}, previous={src}, repository="SylphxAI/sylphx")
        self.assertTrue(any("baseline grew" in e and dest in e for e in both_recorded))


class KeelGameGuardTest(unittest.TestCase):
    MANIFEST = '[package]\nname = "example-game"\n[dependencies]\nkeel = "0.1"\n'

    def tree(self, **files):
        return sc.DictTree({"Cargo.toml": self.MANIFEST, **files})

    def test_detects_workspace_renamed_and_target_dependencies(self):
        manifests = [
            '[workspace.dependencies]\nkeel = "0.1"\n',
            '[dependencies]\nengine = { package = "keel", version = "0.1" }\n',
            '[dependencies]\nengine = { package = "sylphx-keel-engine", version = "0.1" }\n',
            '[target.\'cfg(wasm)\'.dependencies]\ncubeage-kit = "0.1"\n',
            '[dependencies.keel_commerce]\nversion = "0.1"\n',
        ]
        for text in manifests:
            with self.subTest(text=text):
                self.assertTrue(sc.keel_game(sc.DictTree({"crates/game/Cargo.toml": text})))
                self.assertTrue(sc.keel_game(sc.DictTree({"Cargo.toml": text})))

    def test_line_reader_works_without_tomllib(self):
        original = sc.tomllib
        try:
            sc.tomllib = None
            self.assertTrue(sc.keel_game(self.tree()))
        finally:
            sc.tomllib = original

    def test_shared_engine_and_commerce_owners_are_not_game_consumers(self):
        for name in ("keel", "keel-commerce", "sylphx-keel-engine", "sylphx-keel-commerce", "cubeage-kit"):
            tree = sc.DictTree({"Cargo.toml": self.MANIFEST.replace("example-game", name),
                                "src/commerce.rs": "struct CoinSku;"})
            self.assertEqual(sc.keel_departures(tree), [])

    def test_stack_lane_also_runs_for_document_only_and_empty_ranges(self):
        spec = importlib.util.spec_from_file_location("range_stack_test", ROOT / ".github/actions/ci-range/ci_range.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        lanes = module.parse_lanes("stack:")
        for paths in ([], ["README.md"], ["src/a.rs"], ["infra/service.yml"], ["docs/BUILDING.md"]):
            self.assertTrue(module.select(lanes, paths)["stack"])


class ModelPinTest(unittest.TestCase):
    # This fixture is an input declaration, never the production allowlist.
    ALIASES = frozenset({"example-vendor/example-line-latest"})

    def scan(self, files, repository="example/app"):
        return sc.model_pins.scan(sc.DictTree(files), repository, self.ALIASES,
                                  sc.architecture.source_views)["findings"]

    def test_vendor_versions_are_refused_without_requiring_a_model_key(self):
        for model in ("deepseek/deepseek-v4.1-flash", "claude-opus-4-5-20251101",
                      "gpt-5.1-2025-11-13"):
            with self.subTest(model=model):
                rows = self.scan({"src/client.ts": f'const options = {{model: "{model}"}};\n'})
                self.assertEqual(len(rows), 1)
                errors = sc.model_pins.decide(rows, set(), set(), [], True, True)
                self.assertTrue(any("runtime default" in e and "catalog alias" in e for e in errors))
                self.assertEqual(len(self.scan({"src/client.rs": f'const MODEL: &str = "{model}";'})), 1)

    def test_only_declared_aliases_pass(self):
        self.assertEqual(self.scan({"src/client.ts": 'call({model: "example-vendor/example-line-latest"});'}), [])
        self.assertEqual(self.scan({"src/client.ts": "call({prompt});"}), [])
        self.assertEqual(len(self.scan({"src/client.ts": 'call({model: "deepseek/unlisted-line-latest"});'})), 1)

    def test_default_contract_allows_latest_aliases_without_network_or_catalog_snapshot(self):
        files = {"src/client.ts": 'call({model: "deepseek/deepseek-flash-latest"});'}
        self.assertIsNone(sc.model_pins.load_aliases())
        self.assertEqual(sc.model_pins.scan(sc.DictTree(files), "example/app", None,
                                            sc.architecture.source_views)["findings"], [])

    def test_variables_libraries_cli_names_and_non_model_metadata_pass(self):
        self.assertEqual(self.scan({
            "src/math.rs": "let o1 = phi.sin() + phi.cos();",
            "src/client.py": "from llama_index.core.schema import Document\nwhisper_json = {}\n",
            "src/client.ts": 'const GPT_TRANSCRIBE = "audio"; const TTS_URL = tts.generate();',
            "settings.json": '{"hook": "--target claude-code", "bone": "yi_body_1"}',
            "policy/repositories.json": '{"full_name": "SylphxAI/gpt-review"}',
            "package.json": '{"dependencies": {"google/apiclient-services": "1"}}',
            "src/fixture.ts": "const order = { id: 'o1' };",
            "scripts/submit.sh": 'repository="microsoft/winget-pkgs"\n',
            "scripts/benchmark.yml": 'command: "$RUNNER_TEMP/llama-b11177/llama-server"\n',
            "ground-truth.json": '{"text": "The GPT-2 example explains the format."}',
            "openapi.json": '{"description": "Call `gpt-5.1` for this example."}',
            "scripts/eval.py": 'archive = "tts.tar.bz2"\n',
            "src/tests.rs": 'const MODEL = "gpt-5.1-2025-11-13";',
            "thirdparty/legacy.py": 'print "Python 2"\n',
        }), [])

    def test_vendor_prefix_predicates_are_not_complete_model_ids(self):
        self.assertEqual(self.scan({
            "src/policy.py": 'any(model.startswith("openai/gpt-") for model in models)\n',
            "src/policy.ts": 'const modelPrefix = "anthropic/claude-";\n',
            "config.yml": 'model_prefix: "deepseek/deepseek-"\n',
        }), [])
        self.assertEqual(len(self.scan({
            "src/policy.py": 'model = "openai/custom-version-v7"\n',
        })), 1)

    def test_test_files_comments_and_inline_rust_test_modules_pass(self):
        pinned = 'const MODEL = "gpt-5.1-2025-11-13";'
        for path in ("tests/client.ts", "fixtures/client.json", "src/client.test.ts",
                     "src/test_client.py", "src/client_tests.rs", "src/client.spec.ts"):
            with self.subTest(path=path):
                self.assertEqual(self.scan({path: pinned}), [])
        self.assertEqual(self.scan({"src/client.rs": '#[cfg(test)]\nmod tests { ' + pinned + " }"}), [])
        self.assertEqual(self.scan({"src/client.rs": '#[cfg(test)]\npub(super) mod tests { ' + pinned + " }"}), [])
        self.assertEqual(self.scan({"src/client.rs": '#[tokio::test]\nasync fn check() { ' + pinned + " }"}), [])
        self.assertEqual(self.scan({"src/client.ts": "// " + pinned}), [])
        self.assertEqual(self.scan({"config.yml": '# model: "gpt-5.1-2025-11-13"\n'}), [])
        self.assertEqual(len(self.scan({"src/client.rs": pinned + '\n#[cfg(test)] mod tests { ' + pinned + " }"})), 1)

    def test_configuration_and_raw_strings_are_checked(self):
        for path, text in {
            "config.yml": "model: deepseek/deepseek-v4.1-flash\n",
            "config.toml": 'model = "gpt-5.1-2025-11-13"\n',
            "config.json": '{"model": "claude-opus-4-5-20251101"}',
            "src/client.rs": 'let request = r#"{"model":"gpt-5.1-2025-11-13"}"#;',
            "src/Client.cs": 'const string Model = "gpt-5.1-2025-11-13";',
            "src/client.swift": 'let model = "gpt-5.1-2025-11-13"',
            "src/config.rs": 'const MODEL: &str = "soniox/stt-rt-v5";',
            "config.yml": 'model: "soniox/stt-rt-v5"\n',
        }.items():
            with self.subTest(path=path):
                self.assertEqual(len(self.scan({path: text})), 1)

    def test_optional_catalog_declaration_is_validated_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "aliases.json")
            data = {"version": 1, "aliases": sorted(self.ALIASES),
                    "source": {"repository": "SylphxAI/sylphx", "commit": "a" * 40,
                               "path": "catalog/aliases.json", "sha256": "b" * 64}}
            path.write_text(json.dumps(data))
            self.assertEqual(sc.model_pins.load_aliases(path), self.ALIASES)
            del data["source"]
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                sc.model_pins.load_aliases(path)
            with self.assertRaises(OSError):
                sc.model_pins.load_aliases(path.with_name("missing.json"))

    def test_every_reasoned_exemption_is_narrow_and_tested(self):
        for entry in sc.model_pins.EXEMPTIONS:
            self.assertTrue(entry["reason"].strip())
            path = entry["path"] + "model.rs" if entry["path"].endswith("/") else entry["path"]
            pinned = 'MODEL = "gpt-5.1-2025-11-13"'
            with self.subTest(path=path):
                self.assertEqual(self.scan({path: pinned}, entry["repository"]), [])
                self.assertEqual(len(self.scan({path: pinned}, "example/product")), 1)
        self.assertEqual(len(self.scan({"src/client.rs": 'const MODEL: &str = "gpt-5.1-2025-11-13";'}, "SylphxAI/sylphx")), 1)

    def test_duplicates_and_new_versions_cannot_hide_in_a_baseline(self):
        first = self.scan({"src/client.ts": 'call("gpt-5.1-2025-11-13");'})
        recorded = {sc.model_pins.baseline_key(row) for row in first}
        self.assertEqual(sc.model_pins.decide(first, recorded, recorded, first, True, True), [])
        duplicate = self.scan({"src/client.ts": 'call("gpt-5.1-2025-11-13");\ncall("gpt-5.1-2025-11-13");'})
        self.assertTrue(sc.model_pins.decide(duplicate, recorded, recorded, first, True, True))
        grown = {sc.model_pins.baseline_key(row) for row in duplicate}
        self.assertTrue(any("cannot grow" in e for e in sc.model_pins.decide(duplicate, grown, recorded, first, True, True)))
        notices = []
        self.assertEqual(sc.model_pins.decide([], recorded, recorded, first, True, True, notice=notices.append), [])
        self.assertIn("stale model-pin baseline record", notices[0])
        self.assertTrue(sc.model_pins.decide(first, recorded, recorded, [], True, True))

    def test_adoption_seeds_only_base_findings_and_marker_cannot_disappear(self):
        first = self.scan({"src/client.ts": 'call("gpt-5.1-2025-11-13");'})
        recorded = {sc.model_pins.baseline_key(row) for row in first}
        self.assertEqual(sc.model_pins.decide(first, recorded, set(), first, True, False, allow_seed=True), [])
        self.assertTrue(sc.model_pins.decide(first, recorded, set(), first, True, False))
        self.assertTrue(sc.model_pins.decide(first, recorded, set(), [], True, False))
        self.assertTrue(sc.model_pins.decide([], set(), set(), [], False, True))

    def test_baseline_paths_with_spaces_are_lossless(self):
        rows = self.scan({"src/model  examples.ts": 'call("gpt-5.1-2025-11-13");'})
        key = sc.model_pins.baseline_key(rows[0])
        self.assertIn("model%20%20examples.ts", key)
        self.assertEqual(sc.parse_baseline(key), {key})


class GitTest(unittest.TestCase):
    """check and all against a real repository with a base and a head commit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for path, text in files.items():
            p = pathlib.Path(self.repo, path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def check(self, base, head, repository=""):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = sc.main(["check", "--repo", self.repo, "--base", base, "--head", head,
                          "--repository", repository, "--shared-source", str(ROOT), "--report", str(pathlib.Path(self.repo) / ".git" / "report.json")])
        return rc, out.getvalue()

    def test_hosted_dockerfile_inventory_ratchets_committed_paths(self):
        repo = "SylphxAI/sylphx"
        base = self.commit({"sylphx.toml": "[build]\n", "native/Dockerfile": "FROM scratch\n"})
        edit = self.commit({"native/Dockerfile": "FROM scratch\n# native\n", "Dockerfile.dockerignore": "out"})
        rc, output = self.check(base, edit, repo)
        self.assertEqual(rc, 0, output)
        report = json.loads((pathlib.Path(self.repo) / ".git/report.json").read_text())
        self.assertEqual(report["hosted_dockerfiles"], [{"manifest": None, "path": "native/Dockerfile"}])
        self.git("rm", "native/Dockerfile")
        clean = self.commit({})
        rc, output = self.check(edit, clean, repo)
        self.assertEqual(rc, 0, output)
        paths = ("native/Dockerfile", "fixtures/api.Dockerfile", "app/dockerFILE.intake", "Dockerfile")
        head = self.commit({**{p: "FROM scratch\n" for p in paths}, sc.BASELINE: "hosted-dockerfile Dockerfile\n"})
        rc, output = self.check(clean, head, repo)
        self.assertEqual(rc, 1, output)
        for path in paths:
            self.assertIn(f"new hosted-dockerfile {path!r}", output)
        self.assertIn("hosted-dockerfile baseline record cannot be added", output)

    def test_hosted_dockerfile_scope_and_custom_recipe(self):
        base = self.commit({"README.md": "test\n"})
        head = self.commit({"web/sylphx.toml": '[build]\ndockerfile = "./recipe"\n',
                            "web/recipe": "FROM scratch\n"})
        rc, output = self.check(base, head, "EpiowAI/sample")
        self.assertEqual(rc, 1, output)
        self.assertIn("new hosted-dockerfile 'recipe' via 'web/sylphx.toml'", output)
        rc, output = self.check(base, head, "Other/sample")
        self.assertEqual(rc, 0, output)
        self.git("rm", "web/sylphx.toml")
        renamed = self.commit({"web/Dockerfile": "FROM scratch\n"})
        self.assertIn("new hosted-dockerfile", self.check(head, renamed, "Cubeage/sample")[1])
        self.assertNotIn("new hosted-dockerfile", self.check(base, renamed, "Cubeage/sample")[1])

    def test_shadow_instruction_file_allows_lean_root_agents_md_and_rejects_bloated_nested_or_claude(self):
        base = self.commit({"README.md": "Project overview\n"})
        rc, out = self.check(base, self.commit({"AGENTS.md": "# Repo Guide\n" + "- rule\n" * 30}))
        self.assertEqual(rc, 0, out)
        paths = ("services/foo/CLAUDE.md", "apps/bar/Agents.md", "vendor/claude.MD", "CLAUDE.md")
        head = self.commit({**{p: "# Instructions\n" for p in paths}, "AGENTS.md": "# Bloated\n" + "line\n" * 125})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        for path in (*paths, "AGENTS.md"): self.assertIn(f"new shadow-instruction-file {path!r}", output)
        self.assertIn("Workspace instructions and Org/Domain knowledge", output)

    def test_shadow_instruction_file_rejects_renames(self):
        base = self.commit({"CONTRIBUTING.md": "# Contributor guide\n" + "line\n" * 125,
                            "service/CLAUDE.md": "# Legacy instructions\n"})
        self.git("mv", "CONTRIBUTING.md", "AGENTS.md")
        self.git("mv", "service/CLAUDE.md", "CLAUDE.md")
        head = self.commit({})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        self.assertIn("new shadow-instruction-file 'AGENTS.md'", output)
        self.assertIn("new shadow-instruction-file 'CLAUDE.md'", output)

        # A Git path may contain a literal CR. It is not the same path as LF.
        original, renamed = "line\rbreak/AGENTS.md", "line\nbreak/AGENTS.md"
        base = self.commit({original: "# Legacy instructions\n"})
        pathlib.Path(self.repo, renamed).parent.mkdir()
        self.git("mv", original, renamed)
        head = self.commit({})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        self.assertIn(f"new shadow-instruction-file {renamed!r}", output)

    def test_shadow_instruction_file_advises_on_inherited_paths_even_when_edited(self):
        base = self.commit({"AGENTS.md": "# Legacy instructions\n" + "line\n" * 125 + "line\n" * 125,
                            "services/foo/CLAUDE.md": "# Legacy instructions\n"})
        head = self.commit({"README.md": "Project overview\n",
                            "AGENTS.md": "# Legacy instructions\n" + "line\n" * 125})
        for check_base in (base, ""):
            with self.subTest(base=check_base):
                rc, output = self.check(check_base, head)
                self.assertEqual(rc, 0, output)
                self.assertIn("::notice::shadow-instruction-file 'AGENTS.md'", output)
                self.assertIn("::notice::shadow-instruction-file 'services/foo/CLAUDE.md'", output)

    def test_shadow_instruction_file_allows_deletion_but_not_reintroduction(self):
        base = self.commit({"AGENTS.md": "# Legacy instructions\n" + "line\n" * 125})
        self.git("rm", "AGENTS.md")
        head = self.commit({})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 0, output)
        self.assertNotIn("shadow-instruction-file", output)
        readded = self.commit({"AGENTS.md": "# Legacy instructions\n" + "line\n" * 125})
        rc, output = self.check(head, readded)
        self.assertEqual(rc, 1, output)
        self.assertIn("new shadow-instruction-file 'AGENTS.md'", output)

    def test_shadow_instruction_file_allows_fixture_subtrees(self):
        base = self.commit({"README.md": "Project overview\n"})
        head = self.commit({"tests/fixtures/AGENTS.md": "fixture\n",
                            "test/fixtures/nested/CLAUDE.md": "fixture\n",
                            "services/foo/__fixtures__/AGENTS.md": "fixture\n",
                            "testdata/CLAUDE.md": "fixture\n",
                            "fixtures/mixed/cLaUdE.md": "fixture\n",
                            "fixtures-extra/AGENTS.txt": "ordinary file\n"})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 0, output)
        self.assertNotIn("shadow-instruction-file", output)
        head = self.commit({"fixtures-extra/AGENTS.md": "not a fixture\n"})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        self.assertIn("new shadow-instruction-file 'fixtures-extra/AGENTS.md'", output)

    def test_shadow_instruction_file_refuses_baseline_growth_even_for_inherited_paths(self):
        root = self.commit({"README.md": "Project overview\n"})
        for baseline in (sc.BASELINE, ".github/stack-departures.d/shadow.txt"):
            for inherited in (False, True):
                with self.subTest(baseline=baseline, inherited=inherited):
                    self.git("reset", "--hard", root)
                    base = self.commit({"AGENTS.md": "# Instructions\n" + "line\n" * 125}) if inherited else root
                    head = self.commit({baseline: "shadow-instruction-file AGENTS.md\n",
                                        "AGENTS.md": "# Instructions\n" + "line\n" * 125})
                    rc, output = self.check(base, head)
                    self.assertEqual(rc, 1, output)
                    self.assertIn("shadow-instruction-file baseline record cannot be added", output)
                    if not inherited:
                        self.assertIn("new shadow-instruction-file 'AGENTS.md'", output)

    def test_retired_hostname_exact_matches_and_replacements(self):
        base = self.commit({"README.md": "Project overview\n"})
        retired = {
            "api.identity.sylphx.com": "api.sylphx.com", "api.commerce.sylphx.com": "api.sylphx.com",
            "api.compute.sylphx.com": "api.sylphx.com", "api.data.sylphx.com": "api.sylphx.com",
            "api.events.sylphx.com": "api.sylphx.com", "api.observability.sylphx.com": "api.sylphx.com",
            "api.sandboxes.sylphx.com": "api.sylphx.com",
            "sandboxes.sylphx.net": "api.sylphx.com", "models.sylphx.ai": "sylphx.ai",
            "api.models.sylphx.ai": "sylphx.ai", "registry-v2.sylphx.com": "registry.sylphx.com",
            "registry.sylphx.net": "registry.sylphx.com",
        }
        head = self.commit({"config/domains": "\n".join(f"https://{host.upper()}:443/v1" for host in retired)})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        self.assertEqual(output.count("new retired-split-api-hostname"), len(retired), output)
        for host, replacement in retired.items():
            self.assertIn(f"{host} (+1). Use {replacement} instead.", output)
        head = self.commit({"config/domains": "\n".join(("https://accounts.identity.sylphx.com",
                           "https://api.sandboxes.sylphx.net:443/v1/tunnels/canary/3000",
                           "https://sub.api.data.sylphx.com", "https://api.data.sylphx.com.example",
                           "https://not-api.data.sylphx.com", "https://api.data.sylphx.com-next"))})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 0, output)

    def test_retired_hostname_is_counted_per_host_and_file(self):
        path = "service.env"
        host = "api.identity.sylphx.com"
        base = self.commit({path: f"URL=https://{host}/v1\n"})
        head = self.commit({path: f"URL=https://{host}/v2\n", "README.md": "Project overview\n"})
        self.assertEqual(self.check(base, head)[0], 0)
        head = self.commit({path: f"PRIMARY={host}\nSECONDARY={host}\n"})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        self.assertIn(f"new retired-split-api-hostname {path!r}: {host} (+1)", output)
        self.git("mv", path, "other.env")
        moved = self.commit({})
        rc, output = self.check(head, moved)
        self.assertEqual(rc, 1, output)
        self.assertIn(f"new retired-split-api-hostname 'other.env': {host} (+2)", output)
        fixed = self.commit({"other.env": "PRIMARY=api.sylphx.com\n"})
        self.assertEqual(self.check(moved, fixed)[0], 0)
        self.assertEqual(self.check(fixed, moved)[0], 1)

    def test_retired_hostname_allows_sql_backfill_migrations_but_blocks_other_sql(self):
        base = self.commit({"README.md": "Project overview\n"})
        backfill = (
            "UPDATE images SET url = replace(url, 'https://api.data.sylphx.com/v1/objects/', "
            "'https://api.sylphx.com/v1/objects/');\n"
        )
        ok_head = self.commit({
            "drizzle/0037_canonical_data_object_urls.sql": backfill,
            "crates/db/migrations/0042_backfill.sql": backfill,
        })
        rc, output = self.check(base, ok_head)
        self.assertEqual(rc, 0, output)
        bad_head = self.commit({"scripts/seed.sql": backfill})
        rc, output = self.check(base, bad_head)
        self.assertEqual(rc, 1, output)
        self.assertIn("new retired-split-api-hostname 'scripts/seed.sql': api.data.sylphx.com (+1)", output)

    def test_rls_new_enable_requires_force_on_the_same_table(self):
        base = self.commit({"README.md": "Project overview\n"})
        head = self.commit({
            "migrations/01.sql": "ALTER TABLE IF EXISTS public.Foo ENABLE\nROW LEVEL SECURITY;\n",
            "atlas/migrations/02.sql": 'alter table "inventory"."Foo" enable row level security;\n',
            "services/store/drizzle/03.sql": 'ALTER TABLE ONLY public."foo" FORCE ROW LEVEL SECURITY;\n',
            "drizzle/04.sql": "ALTER TABLE bar ENABLE ROW LEVEL SECURITY;\n",
        })
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        self.assertEqual(output.count("new rls-without-force"), 2, output)
        self.assertIn('new rls-without-force \'atlas/migrations/02.sql\': "inventory"."Foo"', output)
        self.assertIn('Add ALTER TABLE "public"."bar" FORCE ROW LEVEL SECURITY', output)
        fixed = self.commit({
            "atlas/migrations/03.sql": 'ALTER TABLE "inventory"."Foo" FORCE ROW LEVEL SECURITY;\n',
            "drizzle/04.sql": "ALTER TABLE bar ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;\n",
        })
        rc, output = self.check(base, fixed)
        self.assertEqual(rc, 0, output)

    def test_rls_ignores_comments_and_literals_but_parses_real_multiline_actions(self):
        base = self.commit({"README.md": "Project overview\n"})
        path = "migrations/01.sql"
        head = self.commit({path: """
/* ALTER TABLE bogus ENABLE ROW LEVEL SECURITY; /* nested */ */
SELECT $sql$ ALTER TABLE bogus ENABLE ROW LEVEL SECURITY; $sql$;
SELECT 'ALTER TABLE bogus ENABLE ROW LEVEL SECURITY;';
ALTER /* gap */ TABLE "a.b"."quoted""name" ENABLE ROW
  LEVEL SECURITY;
-- ALTER TABLE "a.b"."quoted""name" FORCE ROW LEVEL SECURITY;
"""})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        self.assertEqual(output.count("new rls-without-force"), 1, output)
        self.assertIn('"a.b"."quoted""name" has ENABLE', output)
        self.assertNotIn("bogus", output)

    def test_rls_inherits_only_exact_unforced_counts_and_detects_lost_force(self):
        path, force = "migrations/01.sql", "migrations/02.sql"
        enable = "ALTER TABLE foo ENABLE ROW LEVEL SECURITY;\n"
        base = self.commit({path: enable})
        unrelated = self.commit({"README.md": "Project overview\n"})
        self.assertEqual(self.check(base, unrelated)[0], 0)
        edited = self.commit({path: "-- Legacy migration\n" + enable})
        self.assertEqual(self.check(base, edited)[0], 0)
        duplicate = self.commit({path: enable * 2})
        rc, output = self.check(base, duplicate)
        self.assertEqual(rc, 1, output)
        self.assertIn("without FORCE (+1)", output)
        fixed = self.commit({force: "ALTER TABLE public.foo FORCE ROW LEVEL SECURITY;\n"})
        self.assertEqual(self.check(base, fixed)[0], 0)
        self.git("rm", force)
        regressed = self.commit({})
        rc, output = self.check(fixed, regressed)
        self.assertEqual(rc, 1, output)
        self.assertIn("without FORCE (+2)", output)
        self.git("rm", path)
        removed = self.commit({})
        self.assertEqual(self.check(regressed, removed)[0], 0)
        self.assertEqual(self.check(removed, base)[0], 1)

    def test_wholesale_route_handler_mount_and_platform_scope(self):
        base = self.commit({"README.md": "Project overview\n"})
        head = self.commit({
            "src/routes.rs": 'Router::new().route("/partner-api/v1/grant", post(grant));\n',
            "src/server.ts": 'app.use("/partner-api/v1", partnerRouter);\n',
            "src/server.py": '@app.post("/partner-api/v1/grant")\ndef grant():\n    pass\n',
            "src/server.go": 'mux.HandleFunc("POST /partner-api/v1/grant", grant)\n',
        })
        rc, output = self.check(base, head, "EpiowAI/desk")
        self.assertEqual(rc, 1, output)
        self.assertEqual(output.count("new bespoke-partner-wholesale-route"), 4, output)
        self.assertIn("Use native Sylphx Money Partner-Resold wholesale", output)
        self.assertEqual(self.check(base, head, "sylphxai/Sylphx")[0], 0)
        self.assertEqual(self.check(base, head, "EpiowAI/sylphx")[0], 1)

    def test_wholesale_routes_do_not_match_client_calls_comments_or_version_prefixes(self):
        base = self.commit({"README.md": "Project overview\n"})
        head = self.commit({"src/server.ts": """
const path = "/partner-api/v1/grant";
const example = 'app.post("/partner-api/v1/demo", handler)';
fetch("/partner-api/v1/grant");
client.get("/partner-api/v1/grant", { headers });
// app.get("/partner-api/v1/demo", handle)
app.get("/partner-api/v10/demo", handle);
app.get("/partner-api/v1-preview/demo", handle);
"""})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 0, output)
        self.assertNotIn("bespoke-partner-wholesale-route", output)

    def test_wholesale_route_count_shrinks_without_freezing_inherited_handlers(self):
        path = "src/router.rs"
        route = 'router.nest("/partner-api/v1", partner);\n'
        base = self.commit({path: route})
        inherited = self.commit({path: route.replace("partner);", "updated);"), "README.md": "Project overview\n"})
        self.assertEqual(self.check(base, inherited)[0], 0)
        duplicated = self.commit({path: route * 2})
        rc, output = self.check(base, duplicated)
        self.assertEqual(rc, 1, output)
        self.assertIn("nest '/partner-api/v1' (+1)", output)
        self.git("rm", path)
        fixed = self.commit({})
        self.assertEqual(self.check(duplicated, fixed)[0], 0)
        self.assertEqual(self.check(fixed, base)[0], 1)

    def test_clean_cut_ratchets_exempt_fixtures_docs_and_the_checker(self):
        base = self.commit({"README.md": "Project overview\n"})
        route = 'app.post("/partner-api/v1/demo", handle); // api.compute.sylphx.com\n'
        enable = "ALTER TABLE foo ENABLE ROW LEVEL SECURITY;\n"
        paths = ("tests", "nested/__tests__", "services/foo/fixtures", "__fixtures__", "testdata",
                 "docs/nested", ".github/actions/stack-conformance")
        files = {f"{root}/routes.ts": route for root in paths}
        files.update({f"{root}/migrations/01.sql": enable for root in paths})
        files.update({"DETAILS.MD": route, "src/app.test.ts": route, "src/queries/01.sql": enable,
                      "scripts/audit-legacy-api-hostnames.sh": 'echo "api.compute.sylphx.com"\n',
                      sc.BASELINE: "# Retired api.compute.sylphx.com\n"})
        head = self.commit(files)
        rc, output = self.check(base, head)
        self.assertEqual(rc, 0, output)
        head = self.commit({"fixtures-extra/routes.ts": route, "migrations/01.sql": enable})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        self.assertIn("new retired-split-api-hostname 'fixtures-extra/routes.ts'", output)
        self.assertIn("new bespoke-partner-wholesale-route 'fixtures-extra/routes.ts'", output)
        self.assertIn("new rls-without-force 'migrations/01.sql'", output)

    def test_clean_cut_rules_are_diff_only_and_cannot_be_recorded(self):
        base = self.commit({"README.md": "Project overview\n"})
        debt = self.commit({"example.env": "API=api.data.sylphx.com\n",
                            "migrations/01.sql": "ALTER TABLE t ENABLE ROW LEVEL SECURITY;\n",
                            "server.py": 'app.add_route("/partner-api/v1", handler)\n'})
        self.assertEqual(self.check("", debt)[0], 0)
        records = {sc.RETIRED_HOST_CATEGORY: "example.env", sc.RLS_CATEGORY: "migrations/01.sql",
                   sc.WHOLESALE_CATEGORY: "server.py"}
        head = self.commit({sc.BASELINE: "\n".join(f"{rule} {path}" for rule, path in records.items())})
        rc, output = self.check(base, head)
        self.assertEqual(rc, 1, output)
        for rule in records:
            self.assertIn(f"{rule} baseline record cannot be added", output)
            self.assertIn(f"new {rule}", output)

    def test_zk_plumbing_reports_each_token_on_the_api_or_app_boundary(self):
        base = self.commit({"README.md": "Project"})
        tokens = ("pure_crate", "native_postgres", "pureStatusSelfTransition",
                  "sylphx-apps-api/mgmt_surface", "Sylphx-Upstream-Provider")
        source = "crates/sylphx-apps-api/src/response.rs"
        head = self.commit({source: "\n".join(f'const FIELD_{i}: &str = "{token}";'
                                              for i, token in enumerate(tokens))})
        rc, output = self.check(base, head, "SylphxAI/sylphx")
        self.assertEqual(rc, 1, output)
        for token in tokens:
            self.assertIn(f"new zk-internal-api-plumbing-leak {source!r}: {token.lower()!r} (+1)", output)

    def test_zk_docs_catches_each_phrase_in_supported_customer_facing_paths(self):
        base = self.commit({"README.md": "Project"})
        files = {
            "web/content/docs/api/access/compute.md": "Not routed at api.sylphx.com.",
            "apps/compute/docs/faq.md": "not served at api.sylphx.com",
            "apps/site/src/app/help/page.tsx": 'export const copy = "Write to hi@sylphx.com.";',
            "content/guides/help.mdx": "fenced holder",
            "docs/getting-started.mdx": "The environment has no namespace yet",
        }
        head = self.commit(files)
        rc, output = self.check(base, head, "SylphxAI/sylphx")
        self.assertEqual(rc, 1, output)
        for path in files:
            self.assertIn(f"new zk-public-docs-split-brain-leak {path!r}", output)

    def test_zk_whitelabel_only_catches_independent_owners_and_counts_hosts_once(self):
        base = self.commit({"README.md": "Project"})
        head = self.commit({
            "profile/README.md": "https://mark.sylphx.com/path",
            "src/routes/terms.tsx": 'export const legalName = "Example trading as Sylphx Money";',
            "apps/web-public/native/lib/security/csp.ts": 'export const sources = "https://*.sylphx.com https://a.b.sylphx.com:443";',
            "public/checkout.html": '<img src="//mark.sylphx.com/logo.svg">',
        })
        for repo in ("EpiowAI/epiow", "cUbEaGe/cubeage-platform", "OzyrixLtd/website",
                     "SylphxAI/sylphx", "another/Cubeage", "Cubeage"):
            with self.subTest(repository=repo):
                rc, output = self.check(base, head, repo)
                active = repo.partition("/")[0].lower() in {"epiowai", "cubeage", "ozyrixltd"} and "/" in repo
                self.assertEqual(rc, 1 if active else 0, output)
                self.assertEqual(output.count("new zk-cross-entity-whitelabel-leak"), 5 if active else 0, output)
                if active:
                    self.assertIn("'profile/README.md': 'mark.sylphx.com' (+1)", output)
                    self.assertIn("'*.sylphx.com' (+1)", output)
                    self.assertIn("'a.b.sylphx.com' (+1)", output)

    def test_zk_legal_vendor_rule_uses_public_route_or_content_not_backend(self):
        base = self.commit({"README.md": "Project"})
        files = {
            "web/src/app/(marketing)/legal/privacy/page.tsx": 'export const copy = "Hetzner Online GmbH";',
            "apps/console/src/lib/legal/en.json": '{"recipient":"OpenRouter"}',
            "packages/content/src/legal/en/terms.ts": 'export const copy = "OpenRouter";',
            "services/auth/crates/account-portal/src/pages/legal.rs": 'const COPY: &str = "OpenRouter";',
            "src/lib/legal/company.ts": 'export const copy = "OpenRouter";',
            "docs/legal/privacy-policy.md": "Hetzner Online GmbH",
            "public/terms.html": "OpenRouter",
        }
        head = self.commit(files)
        for repo in ("SylphxAI/sylphx", "OzyrixLtd/website"):
            with self.subTest(repository=repo):
                rc, output = self.check(base, head, repo)
                self.assertEqual(rc, 1, output)
                for path in files:
                    self.assertIn(f"new zk-public-legal-vendor-leak {path!r}", output)

    def test_zk_excludes_nonpublic_sources_tests_and_own_denylist(self):
        base = self.commit({"README.md": "Project"})
        phrase = '"native_postgres; fenced holder; https://mark.sylphx.com; OpenRouter"\n'
        ignored = (
            ".github/actions/stack-conformance/stack_conformance.py", ".github/workflows/legal.ts",
            "crates/api/src/tests.rs", "crates/test-support/src/lib.rs", "api/test_response.py",
            "apps/web/docs/fixtures/privacy.mdx", "apps/web/tests/routes/legal/page.tsx",
            "apps/web/app/terms/page.test.tsx", "apps/web/app/terms/page.spec.tsx",
            "docs/specs/legal/privacy.mdx", "docs/adr/legal/privacy.mdx", "docs/runbooks/legal/privacy.mdx",
            "web/content/docs/internal/privacy.mdx", "apps/web/docs/specs/api.mdx",
            "scripts/check-leaks.ts", "src/security/leak-scanner.ts", "src/security/deny_list.ts",
            "src/security/legacy-guard.ts", "src/security/token-baseline.ts", "src/baselines/network.ts",
        )
        head = self.commit({path: phrase for path in ignored} | {
            "docs/legal/notes.ts": 'export const status = "native_postgres";',
            "src/server/env.ts": 'export const origin = "https://auth.sylphx.com";',
            "apps/web/src/env.server.ts": 'export const origin = "https://auth.sylphx.com";',
            "apps/web/app/api/legal/route.ts": 'export const provider = "OpenRouter";',
            "apps/web/src/lib/legal/router.ts": 'export const provider = "OpenRouter";',
            "infra/legal/terms.html": "OpenRouter https://a.sylphx.com",
            "services/router/src/privacy.ts": 'export const provider = "OpenRouter";',
            "apps/web/src/app/page.tsx": 'export const provider = "OpenRouter";',
            "apps/web/src/routes/privacy.tsx": 'export const provider = "OpenRouterCompatible";',
            "apps/web/src/app/terms/page.tsx": 'export const copy = "native_postgresql preview_fenced holder";',
            "web/content/docs/targets.md": "Not served at api.sylphx.com.example.test",
            "public/example.html": '<a href="https://files.sylphx.com.example.test/mark-sylphx.com">External</a>',
            "profile/README.md": "https://outside.test/?host=notmark.sylphx.com",
        })
        rc, output = self.check(base, head, "EpiowAI/epiow")
        self.assertEqual(rc, 0, output)
        self.assertNotIn("new zk-", output)

    def test_zk_inherits_unchanged_counts_and_rejects_reintroduction_and_baseline_growth(self):
        cases = {
            "src/server.py": ('label = "native_postgres"\n', "zk-internal-api-plumbing-leak"),
            "web/content/docs/page.mdx": ("fenced holder\n", "zk-public-docs-split-brain-leak"),
            "profile/README.md": ("https://mark.sylphx.com\n", "zk-cross-entity-whitelabel-leak"),
            "docs/privacy.md": ("OpenRouter\n", "zk-public-legal-vendor-leak"),
        }
        inherited = {path: text for path, (text, _) in cases.items()}
        base = self.commit(inherited)
        unchanged = self.commit({"README.md": "Unrelated change"})
        self.assertEqual(self.check(base, unchanged, "OzyrixLtd/website")[0], 0)
        edited = self.commit({path: "\n" + text + "\n" for path, text in inherited.items()})
        self.assertEqual(self.check(base, edited, "OzyrixLtd/website")[0], 0)
        clean = self.commit({path: "\n" for path in inherited})
        self.assertEqual(self.check(edited, clean, "OzyrixLtd/website")[0], 0)
        head = self.commit(inherited | {sc.BASELINE: "\n".join(f"{rule} {path}" for path, (_, rule) in cases.items())})
        rc, output = self.check(clean, head, "OzyrixLtd/website")
        self.assertEqual(rc, 1, output)
        for path, (_, rule) in cases.items():
            self.assertIn(f"new {rule} {path!r}", output)
            self.assertIn(f"{rule} baseline record cannot be added", output)
        rc, output = self.check("", head, "OzyrixLtd/website")
        self.assertEqual(rc, 0, output)
        self.assertNotIn("new zk-", output)

    def test_zk_detects_new_tokens_and_duplicates_not_just_changed_files(self):
        base = self.commit({"src/server.py": 'label = "native_postgres"\n',
                            "profile/README.md": "https://login.sylphx.com\n"})
        head = self.commit({"src/server.py": 'label = "pure_crate"\n',
                            "profile/README.md": "https://login.sylphx.com\n" * 2})
        rc, output = self.check(base, head, "OzyrixLtd/website")
        self.assertEqual(rc, 1, output)
        self.assertIn("'src/server.py': 'pure_crate' (+1)", output)
        self.assertIn("'profile/README.md': 'login.sylphx.com' (+1)", output)

    def test_ratchet_over_commits(self):
        base = self.commit({
            "sylphx.toml": TOML.format(engine="drizzle", dockerfile="none"),
            sc.BASELINE: "migrations sylphx.toml drizzle\n",
        })
        same = self.commit({"README.md": "x\n"})
        self.assertEqual(self.check(base, same)[0], 0)

        added = self.commit({"api/package.json": '{"dependencies": {"fastify": "5"}}'})
        rc, out = self.check(same, added)
        self.assertEqual(rc, 1)
        self.assertIn("ts-server api/package.json fastify", out)

        grown = self.commit({sc.BASELINE: "migrations sylphx.toml drizzle\nts-server api/package.json fastify\n"})
        rc, out = self.check(same, grown)
        self.assertEqual(rc, 1)
        self.assertIn("baseline grew", out)


    LEGACY_STACK = {
        "services/api/sylphx.toml": ('[database.migrations]\nengine = "atlas"\n',
                                     "migrations services/api/sylphx.toml atlas"),
        "services/data/sylphx.toml": ('[database.migrations]\nengine = "drizzle"\n',
                                      "migrations services/data/sylphx.toml drizzle"),
        "services/api/atlas.hcl": ('env "prod" {}\n', "migration-config services/api/atlas.hcl atlas"),
        "apps/web/drizzle.config.ts": ("export default {};\n", "migration-config apps/web/drizzle.config.ts drizzle"),
        "crates/server/Cargo.toml": ("[package]\nname = 'server'\n[dependencies]\nrusqlite = '0.38'\n",
                                     "sqlite-runtime crates/server/Cargo.toml rusqlite"),
        "apps/next/package.json": ('{"dependencies":{"next":"16"}}', "web-runtime apps/next/package.json next"),
        "apps/react/package.json": ('{"dependencies":{"react":"19"}}', "web-runtime apps/react/package.json react"),
        "tools/db/package.json": ('{"devDependencies":{"drizzle-kit":"1"}}',
                                  "migration-package tools/db/package.json drizzle-kit"),
    }

    def test_unrecorded_atlas_next_and_react_are_inherited_on_main_adoption(self):
        workflow = ".github/workflows/ci.yml"
        reference = "steps:\n  - uses: SylphxAI/.github/.github/actions/stack-conformance@{}\n"
        source = {
            "db/atlas.hcl": 'env "prod" {}\n',
            "sylphx.toml": '[database.migrations]\nengine = "atlas"\n',
            "apps/site/package.json": '{"dependencies":{"next":"16","react":"19"}}',
        }
        base = self.commit({**source, workflow: reference.format("a" * 40)})
        head = self.commit({workflow: reference.format("main")})
        self.assertFalse((pathlib.Path(self.repo) / sc.BASELINE).exists())
        rc, out = self.check(base, head)
        self.assertEqual(rc, 0, out)
        records = ["migration-config db/atlas.hcl atlas", "migrations sylphx.toml atlas",
                   "web-runtime apps/site/package.json next", "web-runtime apps/site/package.json react"]
        report = json.loads((pathlib.Path(self.repo) / ".git" / "report.json").read_text())
        for record in records:
            message = f"inherited departure from the default stack: '{record}' (already present at base)"
            self.assertIn(f"::notice::{message}", out)
            self.assertIn(message, report["notices"])
        self.assertEqual(self.check(base, base)[0], 0)
        self.assertEqual(self.check("", head)[0], 1)

        self.git("rm", *source)
        clean = self.commit({"README.md": "clean\n"})
        rc, out = self.check(head, clean)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("inherited departure", out)
        restored = self.commit(source)
        rc, out = self.check(clean, restored)
        self.assertEqual(rc, 1, out)
        for record in records:
            self.assertIn(f"::error::new departure from the default stack: '{record}'", out)

    def test_model_force_push_and_keel_allow_exact_inheritance_not_new_occurrences(self):
        model, push, docker = "src/client.ts", "scripts/publish.sh", "Dockerfile.web"
        source = {
            "Cargo.toml": KeelGameGuardTest.MANIFEST,
            model: 'export const model = "openai/gpt-4o";\n',
            push: "git push -f origin HEAD:pin\n",
            docker: "FROM rust AS pack\nRUN keel pack --profile web\n",
        }
        base = self.commit(source)
        moved = self.commit({docker: "# Packaging\n" + source[docker], "README.md": "unrelated\n"})
        rc, out = self.check(base, moved)
        self.assertEqual(rc, 0, out)
        for kind in ("vendor model pin", "forced branch update", "Keel game boundary"):
            self.assertIn(f"::notice::inherited {kind}", out)
        self.assertEqual(self.check("", moved)[0], 1)

        head = self.commit({model: source[model] * 2, push: source[push] * 2,
                            docker: source[docker] + source[docker].replace("AS pack", "AS other")})
        rc, out = self.check(moved, head)
        self.assertEqual(rc, 1, out)
        for message in ("vendor model id", "force push is forbidden", "keel-pack-source Dockerfile.web:4 other"):
            self.assertIn(message, out)

    def test_new_legacy_stack_fails_with_exact_rule_and_path(self):
        base = self.commit({"README.md": "clean\n"})
        for path, (contents, record) in self.LEGACY_STACK.items():
            with self.subTest(path=path):
                self.git("checkout", "--detach", base)
                head = self.commit({path: contents})
                rc, out = self.check(base, head)
                self.assertEqual(rc, 1, out)
                self.assertIn(f"::error::new departure from the default stack: '{record}'", out)
                # Creating the first baseline in the same PR cannot bless a new departure.
                head = self.commit({sc.BASELINE: record + "\n"})
                rc, out = self.check(base, head)
                self.assertEqual(rc, 1, out)
                self.assertIn(f"::error::baseline grew: '{record}'", out)
                self.assertIn(f"::error::new departure from the default stack: '{record}'", out)

    def test_legacy_stack_baseline_passes_and_can_only_shrink(self):
        files = {path: contents for path, (contents, _) in self.LEGACY_STACK.items()}
        records = {record for _, record in self.LEGACY_STACK.values()}
        base = self.commit({**files, sc.BASELINE: "\n".join(sorted(records)) + "\n"})
        unchanged = self.commit({"README.md": "unrelated change\n"})
        self.assertEqual(self.check(base, unchanged)[0], 0)
        self.assertEqual(self.check("", unchanged)[0], 0)

        path = "apps/web/drizzle.config.ts"
        contents, record = self.LEGACY_STACK[path]
        self.git("rm", path)
        deleted = self.commit({sc.BASELINE: "\n".join(sorted(records - {record})) + "\n"})
        rc, out = self.check(unchanged, deleted)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"::notice::baseline shrank: '{record}'", out)

        restored = self.commit({path: contents, sc.BASELINE: "\n".join(sorted(records)) + "\n"})
        rc, out = self.check(deleted, restored)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"::error::baseline grew: '{record}'", out)

    def test_clean_rust_solidjs_and_sylphx_migrate_need_no_baseline(self):
        base = self.commit({"README.md": "new project\n"})
        head = self.commit({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="crates/api/Dockerfile"),
            "crates/api/Dockerfile": RUST,
            "crates/api/Cargo.toml": "[package]\nname = 'api'\n[dependencies]\ntokio-postgres = '0.7'\n",
            "apps/web/package.json": '{"dependencies":{"solid-js":"1","@solidjs/start":"1"}}',
        })
        rc, out = self.check(base, head)
        self.assertEqual(rc, 0, out)
        self.assertIn("0 departure(s) found, 0 recorded", out)

    def test_pin_adoption_seeds_only_legacy_stack_already_observed_at_base(self):
        old_pin = "ff0119cef5f9965f4b059467bb8c9e2798aa0289"
        workflow = ".github/workflows/ci.yml"
        caller = "steps:\n  - uses: SylphxAI/.github/.github/actions/stack-conformance@{}\n"
        path = "services/api/atlas.hcl"
        content, record = self.LEGACY_STACK[path]
        marker = sc.adoption.RULE_MARKER + sc.adoption.STACK_CONVERGENCE_RULE + "\n"
        baseline = "# preserve existing baseline\n"
        base = self.commit({sc.BASELINE: baseline, workflow: caller.format(old_pin), path: content})
        unchanged_pin = self.commit({sc.BASELINE: baseline + marker + record + "\n"})
        rc, out = self.check(base, unchanged_pin)
        self.assertEqual(rc, 1, out)
        self.assertIn("rule adoption refused", out)

        candidate = self.commit({sc.BASELINE: baseline, workflow: caller.format("e" * 40)})
        with sc.Tree(self.repo, base) as before, sc.Tree(self.repo, candidate) as after:
            plan = sc.adoption.plan_adoption(before, after, "example/app", shared_repo=str(ROOT),
                                             today=sc.datetime.date(2026, 11, 30))
        self.assertIn(marker + record + "\n", plan["baseline_text"])
        next_path = "apps/next/package.json"
        next_content, next_record = self.LEGACY_STACK[next_path]
        adopted = self.commit({sc.BASELINE: plan["baseline_text"]})
        rc, out = self.check(base, adopted)
        self.assertEqual(rc, 0, out)
        extra = self.commit({next_path: next_content, sc.BASELINE: plan["baseline_text"] + next_record + "\n"})
        rc, out = self.check(base, extra)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"::error::new departure from the default stack: '{next_record}'", out)

    def test_solidstart_nitro_check_passes_with_generated_output(self):
        base = self.commit({sc.BASELINE: ""})
        head = self.commit({
            "sylphx.toml": TOML.format(engine="sylphx", dockerfile="Dockerfile"),
            "Dockerfile": NITRO,
            "package.json": json.dumps({"dependencies": {"@solidjs/start": "1", "solid-js": "1"},
                                        "devDependencies": {"vinxi": "0.5"}}),
            ".output/server/index.mjs": "export {};\n",
            # These generated runtime manifests would trip ts-server if scanned.
            ".output/server/package.json": '{"dependencies": {"h3": "1"}}',
            ".vinxi/server/package.json": '{"dependencies": {"h3": "1"}}',
        })
        rc, out = self.check(base, head)
        self.assertEqual(rc, 0, out)
        self.assertIn("0 departure(s) found", out)

    def test_non_web_node_and_bun_checks_fail_closed(self):
        base = self.commit({sc.BASELINE: ""})
        for image, dockerfile in (("node", NITRO), ("bun", BUN)):
            with self.subTest(image=image):
                head = self.commit({
                    "sylphx.toml": TOML.format(engine="sylphx", dockerfile="Dockerfile"),
                    "Dockerfile": dockerfile,
                    "package.json": '{"dependencies": {"postgres": "3"}}',
                })
                rc, out = self.check(base, head)
                self.assertEqual(rc, 1, out)
                self.assertIn("new departure from the default stack: 'bun-node-service Dockerfile'", out)

    def test_explicit_server_framework_check_fails_even_with_solidstart(self):
        base = self.commit({sc.BASELINE: ""})
        head = self.commit({"package.json": '{"dependencies": {"@solidjs/start": "1", "hono": "4"}}'})
        rc, out = self.check(base, head)
        self.assertEqual(rc, 1, out)
        self.assertIn("new departure from the default stack: 'ts-server package.json hono'", out)

    def test_model_pin_adoption_preserves_existing_stack_ratchet(self):
        with mock.patch.object(sc.model_pins, "load_aliases", return_value=ModelPinTest.ALIASES):
            base = self.commit({"src/client.ts": 'call("gpt-5.1-2025-11-13");\n',
                                sc.BASELINE: "# existing stack baseline\n",
                                '.github/workflows/stack.yml': 'uses: SylphxAI/.github/.github/actions/stack-conformance@e3b35a15f62d37933c67e87139058e4c5742d4a4 # main\n'})
            rows = sc.model_pins.scan(sc.Tree(self.repo, base), "", ModelPinTest.ALIASES,
                                      sc.architecture.source_views)["findings"]
            baseline = sc.model_pins.BASELINE_MARKER + "\n" + "\n".join(sc.model_pins.baseline_key(r) for r in rows) + "\n"
            adopted = self.commit({sc.BASELINE: baseline})
            self.assertEqual(self.check(base, adopted)[0], 0)
            same = self.commit({"README.md": "documentation\n"})
            self.assertEqual(self.check(adopted, same)[0], 0)
            self.assertEqual(self.check("", same)[0], 0)
            new = self.commit({"src/other.ts": 'call("claude-opus-4-5-20251101");\n'})
            rc, output = self.check(same, new)
            self.assertEqual(rc, 1)
            self.assertIn("catalog alias", output)
            grown = self.commit({sc.BASELINE: baseline + "model-pin src/other.ts claude-opus-4-5-20251101 1\n"})
            self.assertEqual(self.check(same, grown)[0], 1)

    def test_model_pin_relocation_is_not_adoption(self):
        old = "apps/web/atlas/migrations/initial seed.sql"
        new = "db/migrations/initial seed.sql"
        sql = "INSERT INTO config (model) VALUES ('openai/gpt-4o-mini');\n"
        marker = sc.model_pins.BASELINE_MARKER + "\n"
        old_record = "model-pin apps/web/atlas/migrations/initial%20seed.sql openai/gpt-4o-mini 1\n"
        new_record = "model-pin db/migrations/initial%20seed.sql openai/gpt-4o-mini 1\n"
        # No shared caller pin: treating a move as adoption would refuse it.
        base = self.commit({old: sql, sc.BASELINE: marker + old_record})
        self.git("rm", old)
        head = self.commit({new: sql, sc.BASELINE: marker + new_record})
        self.assertEqual(self.git("rev-parse", f"{base}:{old}"), self.git("rev-parse", f"{head}:{new}"))
        rc, output = self.check(base, head)
        self.assertEqual(rc, 0, output)

    def test_model_pin_relocation_refuses_unproven_records(self):
        old, new, copy = "src/old.ts", "src/new.ts", "src/copy.ts"
        model, other = "openai/gpt-4o-mini", "anthropic/claude-opus-4-5-20251101"
        source = f'call("{model}");\n'
        marker = sc.model_pins.BASELINE_MARKER + "\n"

        def record(path, model_id=model, occurrence=1):
            return f"model-pin {path} {model_id} {occurrence}\n"

        base = self.commit({old: source, sc.BASELINE: marker + record(old)})
        for case, keep_file, keep_record, extra, contents, new_record in (
            ("old file kept", True, False, {}, source, record(new)),
            ("old record kept", False, True, {}, source, record(new)),
            ("edited blob", False, False, {}, source + "// edit\n", record(new)),
            ("increased count", False, False, {}, source * 2, record(new) + record(new, occurrence=2)),
            ("changed model", False, False, {}, source.replace(model, other), record(new, other)),
            ("two destinations", False, False, {copy: source}, source, record(new) + record(copy)),
        ):
            with self.subTest(case=case):
                self.git("checkout", "--quiet", "--detach", base)
                if not keep_file:
                    self.git("rm", old)
                baseline = marker + (record(old) if keep_record else "") + new_record
                head = self.commit({new: contents, sc.BASELINE: baseline, **extra})
                rc, output = self.check(base, head)
                self.assertEqual(rc, 1, output)
                self.assertIn("model-pin baseline cannot grow or seed new debt: " + new_record.splitlines()[0],
                              output)

        self.git("checkout", "--quiet", "--detach", base)
        unrecorded = self.commit({sc.BASELINE: marker})
        self.git("rm", old)
        head = self.commit({new: source, sc.BASELINE: marker + record(new)})
        rc, output = self.check(unrecorded, head)
        self.assertEqual(rc, 1, output)
        self.assertIn("model-pin baseline cannot grow or seed new debt: " + record(new).strip(), output)

    def test_legacy_encoded_source_still_checks_ascii_model_ids(self):
        path = pathlib.Path(self.repo, "client.cs")
        path.write_bytes(b'// Legacy text: \x96\nconst string Model = "gpt-5.1-2025-11-13";\n')
        self.git("add", "client.cs")
        self.git("commit", "-qm", "legacy source")
        with sc.Tree(self.repo, "HEAD") as tree:
            self.assertIsNone(tree.read("client.cs"))
            report = sc.model_pins.scan(tree, "example/app", None, sc.architecture.source_views)
        self.assertEqual(report["unreadable"], [])
        self.assertEqual(len(report["findings"]), 1)

    def test_retired_sql_and_keel_name_checks_do_not_block(self):
        base = self.commit({"README.md": "base"})
        head = self.commit({"Cargo.toml": KeelGameGuardTest.MANIFEST,
                            "src/shop.rs": "struct CoinSku;\n",
                            "src/art.rs": "fn cloud_pixels() -> Vec<u8> { vec![] }\n",
                            "docs/BUILDING.md": "# Build\n",
                            "scripts/measure-rust-debug.py": "pass\n",
                            "adapter/package.json": '{"name":"egress-guard"}',
                            "migrations/01.sql": "CREATE TABLE tasks (status text, assignee uuid, due_at timestamptz);\n"
                            + "\n".join(f"CREATE TABLE {table} (id uuid);" for table in
                                        ("entities", "relations", "contacts", "crm_accounts", "kg_nodes", "session_turns"))})
        rc, out = self.check(base, head)
        self.assertEqual(rc, 0, out)

    def test_fix_with_stale_record_passes_but_cannot_authorize_reintroduction(self):
        api = "api/package.json"
        legacy = '{"dependencies": {"hono": "4"}}'
        base = self.commit({api: legacy, sc.BASELINE: "ts-server api/package.json hono\n"})
        fixed = self.commit({api: "{}"})
        rc, out = self.check(base, fixed)
        self.assertEqual(rc, 0, out)
        self.assertIn("::notice::stale baseline line:", out)
        self.assertEqual(self.check(fixed, fixed)[0], 0)
        restored = self.commit({api: legacy})
        rc, out = self.check(fixed, restored)
        self.assertEqual(rc, 1, out)
        self.assertIn("new departure", out)

    def test_all_counts_clean_checkouts(self):
        self.commit({"sylphx.toml": TOML.format(engine="sylphx", dockerfile="none")})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sc.main(["all", self.repo])
        self.assertIn("Products fully on our own stack (stack conformance): 1 of 1 (100%)", out.getvalue())

    def test_sharded_baseline_dir_migration_and_ratchet(self):
        """A repository can shard .github/stack-departures.txt into
        .github/stack-departures.d/*.txt while preserving the strict
        no-growth, no-stale, no-duplicate ratchet."""
        self.assertTrue(sc.blob_candidate(".github/stack-departures.d/crates.txt"))
        self.assertEqual(sc.baseline_shard_dir(".github/stack-departures.txt"), ".github/stack-departures.d")

        dep_a = "migrations apps/a/sylphx.toml drizzle"
        dep_b = "migrations apps/b/sylphx.toml prisma"
        base = self.commit({
            "apps/a/sylphx.toml": TOML.format(engine="drizzle", dockerfile="none"),
            "apps/b/sylphx.toml": TOML.format(engine="prisma", dockerfile="none"),
            sc.BASELINE: f"# header\n{dep_a}\n{dep_b}\n",
        })
        self.assertEqual(self.check(base, base)[0], 0)

        # Clean migration from monolithic baseline to sharded .d/*.txt passes.
        self.git("rm", sc.BASELINE)
        sharded = self.commit({
            ".github/stack-departures.d/00-headers.txt": "# header\n",
            ".github/stack-departures.d/apps-a.txt": dep_a + "\n",
            ".github/stack-departures.d/apps-b.txt": dep_b + "\n",
        })
        rc, out = self.check(base, sharded)
        self.assertEqual(rc, 0, out)

        # Duplicate record across two different shards is rejected.
        dup = self.commit({".github/stack-departures.d/apps-b.txt": dep_b + "\n" + dep_a + "\n"})
        rc, out = self.check(sharded, dup)
        self.assertEqual(rc, 1, out)
        self.assertIn("duplicate baseline record", out)

        # Smuggling a new departure into a shard is rejected.
        grown = self.commit({
            ".github/stack-departures.d/apps-b.txt": dep_b + "\n",
            "apps/c/sylphx.toml": TOML.format(engine="prisma", dockerfile="none"),
            ".github/stack-departures.d/apps-c.txt": "migrations apps/c/sylphx.toml prisma\n",
        })
        rc, out = self.check(sharded, grown)
        self.assertEqual(rc, 1, out)
        self.assertIn("baseline grew", out)

        # Fixing one departure and deleting its shard passes cleanly.
        self.git("rm", "apps/c/sylphx.toml", ".github/stack-departures.d/apps-c.txt",
                 ".github/stack-departures.d/apps-b.txt")
        shrunk = self.commit({"apps/b/sylphx.toml": TOML.format(engine="sylphx", dockerfile="none")})
        rc, out = self.check(sharded, shrunk)
        self.assertEqual(rc, 0, out)

    def test_approved_sqlite_relocation_from_kernel_to_spiron_cli(self):
        with_sqlite = '[package]\nname = "pkg"\n[dependencies]\nrusqlite = { version = "0.32", features = ["bundled"], optional = true }\n'
        without_sqlite = '[package]\nname = "pkg"\n[dependencies]\nserde = "1"\n'
        base = self.commit({
            "crates/sylphx-agent-kernel/Cargo.toml": with_sqlite,
            "crates/spiron-cli/Cargo.toml": without_sqlite,
        })
        duplicated = self.commit({
            "crates/spiron-cli/Cargo.toml": with_sqlite,
        })
        rc, out = self.check(base, duplicated, repository="SylphxAI/sylphx")
        self.assertEqual(rc, 1, out)
        self.assertIn("new departure from the default stack: 'sqlite-runtime crates/spiron-cli/Cargo.toml rusqlite'", out)

        relocated = self.commit({
            "crates/sylphx-agent-kernel/Cargo.toml": without_sqlite,
            "crates/spiron-cli/Cargo.toml": with_sqlite,
        })
        rc, out = self.check(base, relocated, repository="SylphxAI/sylphx")
        self.assertEqual(rc, 0, out)
        self.assertIn("approved departure relocation", out)

        rc, out = self.check(base, relocated, repository="EpiowAI/epiow")
        self.assertEqual(rc, 1, out)
        self.assertIn("new departure from the default stack: 'sqlite-runtime crates/spiron-cli/Cargo.toml rusqlite'", out)


if __name__ == "__main__":
    unittest.main()
