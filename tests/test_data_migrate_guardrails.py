import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "actions" / "stack-conformance"))
sys.path.insert(0, str(ROOT / ".github" / "actions" / "migration-guard"))

import migration_guard as guard  # noqa: E402
import platform_ratchets  # noqa: E402
import stack_conformance  # noqa: E402


class DataMigrateGuardrailsTests(unittest.TestCase):
    def test_ledger_tables_include_native_data_migrate_ledger(self):
        self.assertIn("_data_schema_migrations", platform_ratchets.MIGRATION_LEDGER_TABLES)

    def test_rls_migration_covers_db_sql_directory(self):
        self.assertTrue(stack_conformance.rls_migration("db/sql/20261212000000_init.sql"))
        self.assertTrue(stack_conformance.rls_migration("atlas/migrations/0001_init.sql"))
        self.assertFalse(stack_conformance.rls_migration("docs/example.sql"))

    def test_legacy_migration_runner_flags_new_sqlx_migrate_in_rust(self):
        src = 'pub fn run() {\n    let m = sqlx::migrate!("./migrations");\n}\n'
        hits = list(
            platform_ratchets.legacy_migration_runner_findings(
                "crates/app/src/db.rs",
                src,
                {2},
                {},
                repository="SylphxAI/app",
            )
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][0], 2)
        self.assertEqual(hits[0][1], platform_ratchets.LEGACY_MIGRATION_RUNNER_RULE)

        # #[cfg(test)] and data-migrate crate itself are exempt.
        test_src = '#[cfg(test)]\nmod tests {\n    fn t() { let _ = sqlx::migrate!("./m"); }\n}\n'
        self.assertEqual(
            list(
                platform_ratchets.legacy_migration_runner_findings(
                    "crates/app/src/db.rs",
                    test_src,
                    {3},
                    {},
                    repository="SylphxAI/app",
                )
            ),
            [],
        )
        self.assertEqual(
            list(
                platform_ratchets.legacy_migration_runner_findings(
                    "crates/data-migrate/src/legacy.rs",
                    src,
                    {2},
                    {},
                    repository="SylphxAI/sylphx-data",
                )
            ),
            [],
        )

    def test_legacy_migration_runner_flags_atlas_in_dockerfile_and_allows_data_migrate(self):
        bad_docker = (
            "FROM arigaio/atlas:1.3.10-distroless AS atlas\n"
            "RUN curl -sSfL https://release.ariga.io/atlas/atlas-linux-amd64 -o /usr/local/bin/atlas\n"
            "CMD [\"atlas\", \"migrate\", \"apply\"]\n"
        )
        hits = list(
            platform_ratchets.legacy_migration_runner_findings(
                "db/migrator/Dockerfile",
                bad_docker,
                {1, 2, 3},
                {},
                repository="SylphxAI/app",
            )
        )
        self.assertEqual([line for line, _, _ in hits], [1, 2])

        good_docker = (
            "FROM debian:bookworm-slim\n"
            "COPY --from=download /tmp/data-migrate /usr/local/bin/data-migrate\n"
            "RUN /usr/local/bin/data-migrate --version\n"
        )
        self.assertEqual(
            list(
                platform_ratchets.legacy_migration_runner_findings(
                    "db/migrator/Dockerfile",
                    good_docker,
                    {1, 2, 3},
                    {},
                    repository="SylphxAI/app",
                )
            ),
            [],
        )

    def test_legacy_migration_runner_flags_legacy_toml_engine_and_allows_sylphx(self):
        for bad_engine in ("atlas", "drizzle", "sqlx"):
            toml = f'[database.migrations]\nengine = "{bad_engine}"\n'
            hits = list(
                platform_ratchets.legacy_migration_runner_findings(
                    "sylphx.toml",
                    toml,
                    {2},
                    {},
                    repository="SylphxAI/app",
                )
            )
            self.assertEqual(len(hits), 1, bad_engine)
            self.assertEqual(hits[0][1], platform_ratchets.LEGACY_MIGRATION_RUNNER_RULE)

        for good_engine in ("sylphx", "data-migrate", "custom"):
            toml = f'[database.migrations]\nengine = "{good_engine}"\n'
            self.assertEqual(
                list(
                    platform_ratchets.legacy_migration_runner_findings(
                        "sylphx.toml",
                        toml,
                        {2},
                        {},
                        repository="SylphxAI/app",
                    )
                ),
                [],
                good_engine,
            )

    def test_migration_guard_accepts_data_migrate_v1_concurrent_index_contract(self):
        declaration = {
            "schema": "public",
            "table": "orders",
            "index": "idx_orders_created_at",
            "columns": ["created_at"],
            "lock_timeout_ms": 2000,
            "statement_timeout_ms": 60000,
        }
        sql = (
            f"-- migration:concurrent-index-v1 {json.dumps(declaration, separators=(',', ':'))}\n"
            'CREATE INDEX CONCURRENTLY "idx_orders_created_at" ON "public"."orders" USING btree ("created_at");\n'
        )
        self.assertEqual(guard.check_sql(sql, "postgres", "data-migrate-v1"), [])
        # Legacy atlas-qualified-v1 still requires -- atlas:txmode none header.
        self.assertTrue(guard.check_sql(sql, "postgres", "atlas-qualified-v1"))


if __name__ == "__main__":
    unittest.main()
