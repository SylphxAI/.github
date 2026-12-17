"""SQL refusal matrix and real Git history tests for migration-guard."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github/actions/migration-guard"
SPEC = importlib.util.spec_from_file_location("migration_guard", ACTION / "migration_guard.py")
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)


class SqlTests(unittest.TestCase):
    def test_postgres_policy_delete_is_not_dml(self):
        for sql in (
            "CREATE POLICY prune ON app.records FOR DELETE USING (id = 42);",
            "CREATE POLICY prune ON app.records\n"
            "    FOR /* command selector */ DELETE\n"
            "    USING (EXISTS (SELECT 1 FROM app.tenants WHERE id = tenant_id));",
            'CREATE POLICY "delete policy" ON app.records AS PERMISSIVE\n'
            '    FOR DELETE TO "cleanup role" USING (id = 42);',
            "ALTER POLICY delete ON app.records TO cleanup_role USING (id = 42);",
        ):
            with self.subTest(sql=sql):
                self.assertEqual(guard.check_sql(sql, "postgres"), [])

    def test_postgres_unbounded_delete_still_requires_its_own_where(self):
        policy = "CREATE POLICY prune ON app.records FOR DELETE USING (id = 42);"
        for delete in (
            "DELETE FROM app.records;",
            "WITH cte AS (SELECT 1) DELETE /* target */ FROM app.records;",
            "WITH gone AS (DELETE FROM app.records RETURNING id) SELECT * FROM gone WHERE id = 42;",
            "MERGE INTO app.records r USING app.retired s ON r.id = s.id WHEN MATCHED THEN DELETE;",
        ):
            with self.subTest(delete=delete):
                self.assertEqual(guard.check_sql(delete, "postgres"), [(1, "DELETE without WHERE")])
                self.assertEqual(guard.check_sql(policy + "\n" + delete, "postgres"), [(2, "DELETE without WHERE")])
        self.assertEqual(guard.check_sql(policy + "\nDELETE FROM app.records WHERE id = 42;", "postgres"), [])

    def test_foreign_key_delete_actions_have_separate_contract_policy(self):
        for dialect in ("postgres", "mysql"):
            for action in ("RESTRICT", "NO ACTION"):
                sql = f"ALTER TABLE accounts ADD CONSTRAINT account_owner FOREIGN KEY (owner_id) REFERENCES owners(id) ON DELETE {action};"
                with self.subTest(dialect=dialect, action=action):
                    self.assertEqual(guard.check_sql(sql, dialect), [])
                    self.assertIn((1, "DELETE without WHERE"), guard.check_sql(sql + "DELETE FROM accounts;", dialect))
            self.assertEqual(guard.check_sql("ALTER TABLE accounts ADD FOREIGN KEY (owner_id) REFERENCES owners(id);", dialect), [])
            for action in ("CASCADE", "SET NULL"):
                sql = f"ALTER TABLE accounts ADD FOREIGN KEY (owner_id) REFERENCES owners(id) ON DELETE {action};"
                with self.subTest(dialect=dialect, action=action):
                    self.assertIn(f"ON DELETE {action}", str(guard.check_sql(sql, dialect)))
                    self.assertEqual(guard.check_sql("-- contract: released-expand-42\n" + sql, dialect), [])

    def test_destructive_matrix_and_released_expand_marker(self):
        common = [
            "DROP TABLE accounts;", "DROP TABLE IF EXISTS accounts;",
            "DROP SCHEMA public CASCADE;", "DROP DATABASE app;",
            "ALTER TABLE accounts DROP COLUMN balance;", "ALTER TABLE accounts DROP balance;",
            "TRUNCATE accounts;", "TRUNCATE TABLE accounts;",
            "DELETE FROM accounts;", "UPDATE accounts SET balance = 0;",
            "ALTER TABLE accounts RENAME TO accounts_old;",
            "ALTER TABLE accounts RENAME COLUMN balance TO old_balance;",
            "ALTER TABLE accounts ADD COLUMN region text NOT NULL;",
            "ALTER TABLE accounts ADD region varchar(24) NOT NULL;",
            "ALTER TABLE accounts ADD nickname text, ADD region text NOT NULL;",
            "CREATE TABLE IF NOT EXISTS accounts (id int); ALTER TABLE accounts ADD region text NOT NULL;",
            "ALTER TABLE accounts ALTER COLUMN region SET NOT NULL;",
            "ALTER TABLE accounts ALTER COLUMN region TYPE varchar(2);",
            "ALTER TABLE accounts ALTER COLUMN region SET DATA TYPE integer;",
            "DELETE FROM accounts WHERE id = 1; UPDATE accounts SET balance = 0;",
            "UPDATE accounts SET balance = (SELECT balance FROM other WHERE id = 1);",
            "WITH selected AS (SELECT id FROM other WHERE id = 1) DELETE FROM accounts;",
            "WITH gone AS (DELETE FROM accounts RETURNING id) SELECT * FROM gone WHERE id = 1;",
            "ALTER /* comment */ TABLE accounts DROP /* comment */ COLUMN balance;",
            "EXECUTE 'DROP TABLE accounts';",
        ]
        extra = {
            "postgres": [
                "SET standard_conforming_strings = off; SELECT 1;",
                'SET "standard_conforming_strings"=off; SELECT \'a\\\'b\'; DROP TABLE accounts; -- \';',
                "ALTER TABLE accounts DROP identity;",
                "ALTER TABLE accounts DROP index;",
                "ALTER FOREIGN TABLE accounts DROP nickname;",
                "DROP OWNED BY app;",
                "DROP TYPE account_state CASCADE;",
                "DROP DOMAIN account_state CASCADE;",
                'ALTER TABLE "public"."accounts" DROP COLUMN "balance";',
                "DO $$ BEGIN EXECUTE 'DROP TABLE accounts'; END $$;",
                "CREATE OR REPLACE FUNCTION cleanup() RETURNS void AS $$ DELETE FROM accounts; $$ LANGUAGE SQL;",
                "/* outer /* inner */ still comment */ DROP TABLE accounts;",
            ],
            "mysql": [
                "SET sql_mode='NO_BACKSLASH_ESCAPES'; SELECT 'a\\'; DROP TABLE accounts; -- ';",
                "SET @@session.sql_mode='NO_BACKSLASH_ESCAPES'; SELECT 'a\\'; DROP TABLE accounts; -- ';",
                "SET @@session.`sql_mode`='NO_BACKSLASH_ESCAPES'; SELECT 'a\\'; DROP TABLE accounts; -- ';",
                "UPDATE accounts SET nickname = @where;",
                "SET @'a\\'b' = 1; DROP TABLE accounts; -- ';",
                'SET @"a\\"b" = 1; DROP TABLE accounts; -- ";',
                "SELECT `a\\`; DROP TABLE accounts; -- `;",
                "UPDATE accounts SET nickname = @@global.where;",
                "DELETE FROM accounts ORDER BY @where;",
                "CREATE EVENT cleanup ON SCHEDULE EVERY 1 DAY DO CALL cleanup_accounts();",
                "ALTER TABLE accounts DISCARD TABLESPACE;",
                "ALTER TABLE accounts CONVERT TO CHARACTER SET ascii;",
                "DROP TEMPORARY TABLE accounts;",
                "ALTER TABLE `accounts` DROP COLUMN `balance`;",
                "ALTER TABLE accounts ADD (id int, region text NOT NULL);",
                "ALTER TABLE accounts MODIFY COLUMN balance smallint;",
                "ALTER TABLE accounts CHANGE COLUMN balance old_balance int;",
                "RENAME TABLE accounts TO archived_accounts;",
                "DELETE accounts FROM accounts JOIN other ON accounts.id = other.id;",
                "/*!50000 DROP TABLE accounts */;",
                "/*M!100100 TRUNCATE accounts */;",
                "SELECT 1--2; DROP TABLE accounts;",
            ],
        }
        for dialect in ("postgres", "mysql"):
            for sql in common + extra[dialect]:
                with self.subTest(dialect=dialect, sql=sql):
                    marker = "-- contract: https://example.com/releases/expand-42\n"
                    # These five inputs change quote rules before further SQL.
                    # A marker cannot make default-mode tokenization reliable.
                    mode_cases = extra[dialect][:2 if dialect == "postgres" else 3]
                    if sql in mode_cases:
                        for candidate in (sql, marker + sql):
                            with self.assertRaisesRegex(guard.SqlError, "lexical mode change must be the final"):
                                guard.check_sql(candidate, dialect)
                        continue
                    self.assertTrue(guard.check_sql(sql, dialect))
                    annotated = marker + sql
                    if sql.startswith("CREATE TABLE IF NOT EXISTS"):
                        annotated = marker + sql.replace("; ALTER", ";\n" + marker + "ALTER")
                    elif sql.startswith("DELETE FROM accounts WHERE"):
                        annotated = marker + sql.replace("; UPDATE", ";\n" + marker + "UPDATE")
                    elif dialect == "mysql" and sql.startswith(("SET @'", 'SET @"', "SELECT `", "SELECT 1--2")):
                        annotated = marker + sql.replace("DROP TABLE accounts;", "\n" + marker + "DROP TABLE accounts;")
                    self.assertEqual(guard.check_sql(annotated, dialect), [])

    def test_additive_and_scoped_data_changes_pass(self):
        safe = [
            "CREATE TABLE accounts (id int NOT NULL, region varchar(8) NOT NULL);",
            "CREATE TABLE event (id int, event text);",
            "ALTER TABLE accounts ADD COLUMN nickname text;",
            "ALTER TABLE accounts ADD COLUMN region text NOT NULL DEFAULT 'unknown';",
            "ALTER TABLE accounts ADD COLUMN region text NOT NULL DEFAULT concat('a', 'b');",
            "ALTER TABLE accounts ADD COLUMN id bigint GENERATED ALWAYS AS IDENTITY NOT NULL;",
            "ALTER TABLE accounts ADD COLUMN id bigserial NOT NULL;",
            "ALTER TABLE accounts ADD CHECK (balance IS NOT NULL);",
            "ALTER TABLE accounts DROP CONSTRAINT balance_check;",
            "ALTER TABLE accounts ALTER COLUMN region SET DEFAULT 'unknown'; ALTER TABLE accounts ALTER COLUMN region SET NOT NULL;",
            "ALTER TABLE accounts ALTER COLUMN region SET DEFAULT 'unknown', ALTER COLUMN region SET NOT NULL;",
            "CREATE TABLE fresh (id int); ALTER TABLE fresh ADD region text NOT NULL;",
            "DELETE FROM accounts WHERE id = 42;",
            "UPDATE accounts SET balance = 0 WHERE id = 42;",
            "WITH selected AS (SELECT id FROM other) DELETE FROM accounts WHERE id IN (SELECT id FROM selected);",
            "WITH gone AS (DELETE FROM accounts WHERE id = 42 RETURNING id) SELECT * FROM gone;",
            "SELECT * FROM accounts FOR UPDATE;",
            "CREATE TABLE links (id int REFERENCES accounts ON UPDATE CASCADE);",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON accounts TO app_role;",
            "REVOKE UPDATE, DELETE ON accounts FROM app_role;",
            "INSERT INTO accounts (id) VALUES (1) ON DUPLICATE KEY UPDATE id = 1;",
            "INSERT INTO accounts (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET id = 1;",
            "SELECT TRUNCATE(1.23, 1);",
            "SELECT 'DROP TABLE accounts; DELETE FROM accounts;'; -- TRUNCATE accounts\n",
            "/* DROP TABLE accounts; */ SELECT 1;",
        ]
        for dialect in ("postgres", "mysql"):
            for sql in safe:
                with self.subTest(dialect=dialect, sql=sql):
                    self.assertEqual(guard.check_sql(sql, dialect), [])

    def test_defaults_do_not_leak_between_tables_columns_or_later_statements(self):
        for sql in [
            "ALTER TABLE other ALTER region SET DEFAULT 'x'; ALTER TABLE accounts ALTER region SET NOT NULL;",
            "ALTER TABLE accounts ALTER nickname SET DEFAULT 'x'; ALTER TABLE accounts ALTER region SET NOT NULL;",
            "ALTER TABLE accounts ALTER region SET NOT NULL; ALTER TABLE accounts ALTER region SET DEFAULT 'x';",
            "ALTER TABLE accounts ALTER region SET DEFAULT 'x'; ALTER TABLE accounts ALTER region DROP DEFAULT; ALTER TABLE accounts ALTER region SET NOT NULL;",
            'ALTER TABLE "Accounts" ALTER region SET DEFAULT 1; ALTER TABLE accounts ALTER region SET NOT NULL;',
        ]:
            with self.subTest(sql=sql):
                self.assertTrue(guard.check_sql(sql, "postgres"))

    def test_marker_must_be_real_nonempty_comment(self):
        for marker in ["-- contract:", "-- contract: !!!", "/* -- contract: release-1 */", "SELECT '-- contract: release-1';", "SELECT $$\n-- contract: release-1\n$$;"]:
            with self.subTest(marker=marker):
                self.assertTrue(guard.check_sql(marker + "\nDROP TABLE accounts;", "postgres"))
        self.assertEqual(guard.check_sql("  -- CONTRACT: release-1\nDROP TABLE accounts;", "postgres"), [])

    def test_unterminated_sql_fails_even_with_marker(self):
        for sql in ["SELECT 'oops", "/* oops", "DO $$oops"]:
            with self.subTest(sql=sql), self.assertRaises(guard.SqlError):
                guard.check_sql("-- contract: release-1\n" + sql, "postgres")

    def test_comments_strings_and_identifiers_preserve_lines(self):
        sql = "SELECT '-- not a comment', 'it''s safe';\n/* comment */\nALTER TABLE accounts DROP COLUMN balance;"
        self.assertIn((3, "DROP COLUMN"), guard.check_sql(sql, "postgres"))
        self.assertEqual(guard.check_sql('CREATE TABLE "drop" ("rename" text, "truncate" text);', "postgres"), [])
        self.assertEqual(guard.check_sql("SELECT 'a\\\'--b';", "mysql"), [])
        self.assertEqual(guard.check_sql("SET @'a\\'b' = 1;", "mysql"), [])
        self.assertEqual(guard.check_sql('SET @"a\\"b" = 1;', "mysql"), [])


class ConcurrentIndexTests(unittest.TestCase):
    declaration = {"schema": "public", "table": "events", "index": "events_owner_idx",
                   "columns": ["owner_id"], "where_null": "deleted_at",
                   "lock_timeout_ms": 3000, "statement_timeout_ms": 240000}
    statement = 'CREATE INDEX CONCURRENTLY "events_owner_idx" ON "public"."events" USING btree ("owner_id") WHERE "deleted_at" IS NULL;'

    def source(self, declaration=None, statement=None):
        return ("-- atlas:txmode none\n\n-- migration:concurrent-index-v1 "
                + json.dumps(self.declaration if declaration is None else declaration)
                + "\n" + (self.statement if statement is None else statement) + "\n")

    def test_future_unsafe_concurrent_index_is_rejected(self):
        for sql in [
            "SET lock_timeout='5s'; DROP INDEX CONCURRENTLY IF EXISTS public.future_idx; CREATE INDEX CONCURRENTLY future_idx ON public.events(owner_id);",
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS future_idx ON public.events(owner_id);",
            "CREATE /* comment */ UNIQUE INDEX CONCURRENTLY future_idx ON public.events(owner_id);",
        ]:
            for marker in ("", "-- contract: released-expand-42\n"):
                with self.subTest(sql=sql, marker=marker):
                    self.assertTrue(guard.check_sql(marker + sql, "postgres"))

    def test_supported_contract_requires_explicit_runtime_adoption(self):
        self.assertTrue(guard.check_sql(self.source(), "postgres"))
        self.assertEqual(guard.check_sql(self.source(), "postgres", "atlas-qualified-v1"), [])

    def test_file_directive_requires_atlas_blank_line_separator(self):
        malformed = self.source().replace("-- atlas:txmode none\n\n", "-- atlas:txmode none\n")
        self.assertIn("separated from content by a blank line", str(
            guard.check_sql(malformed, "postgres", "atlas-qualified-v1")))
        self.assertIn("first line", str(guard.check_sql(
            "-- another comment\n" + self.source(), "postgres", "atlas-qualified-v1")))

    def test_finite_bounds_and_exact_supported_statement(self):
        for key, value in [("lock_timeout_ms", 0), ("statement_timeout_ms", 0),
                           ("lock_timeout_ms", 3001), ("statement_timeout_ms", 240001),
                           ("lock_timeout_ms", True), ("statement_timeout_ms", "240000")]:
            with self.subTest(key=key, value=value):
                self.assertTrue(guard.check_sql(self.source(self.declaration | {key: value}), "postgres", "atlas-qualified-v1"))
        for statement in [self.statement.replace("CREATE INDEX", "CREATE UNIQUE INDEX"),
                          self.statement.replace("CONCURRENTLY", "CONCURRENTLY IF NOT EXISTS"),
                          self.statement + "\nSELECT 1;", self.statement.replace('"owner_id"', 'lower("owner_id")'),
                          "SET lock_timeout='3s';\n" + self.statement]:
            with self.subTest(statement=statement):
                self.assertTrue(guard.check_sql(self.source(statement=statement), "postgres", "atlas-qualified-v1"))
        for declaration in [self.declaration | {"unknown": 1}, self.declaration | {"columns": []},
                            self.declaration | {"table": "bad\nname"}, self.declaration | {"schema": "x" * 64}]:
            self.assertTrue(guard.check_sql(self.source(declaration), "postgres", "atlas-qualified-v1"))
        self.assertTrue(guard.check_sql(self.source().replace('-- atlas:txmode none', '-- atlas:txmode none\n-- atlas:txmode file'), "postgres", "atlas-qualified-v1"))
        self.assertTrue(guard.check_sql(self.source().replace('{"schema":', '{"schema":"other","schema":'), "postgres", "atlas-qualified-v1"))

    def test_quoted_identifiers_are_generated_without_interpolation(self):
        declaration = self.declaration | {"schema": "Tenant", "table": 'Event"Log', "index": "Owner Index"}
        statement = 'CREATE INDEX CONCURRENTLY "Owner Index" ON "Tenant"."Event""Log" USING btree ("owner_id") WHERE "deleted_at" IS NULL;'
        self.assertEqual(guard.check_sql(self.source(declaration, statement), "postgres", "atlas-qualified-v1"), [])
        with self.assertRaises(guard.SqlError):
            guard.check_sql(self.source(declaration, statement.replace('"Event""Log"', '"Event"Log"')), "postgres", "atlas-qualified-v1")
        paren_col_decl = self.declaration | {"columns": ["owner(id)"]}
        paren_col_stmt = 'CREATE INDEX CONCURRENTLY "events_owner_idx" ON "public"."events" USING btree ("owner(id)") WHERE "deleted_at" IS NULL;'
        self.assertEqual(guard.check_sql(self.source(paren_col_decl, paren_col_stmt), "postgres", "atlas-qualified-v1"), [])
        self.assertTrue(
            guard.check_sql(
                self.source(paren_col_decl, paren_col_stmt.replace('"owner(id)"', "owner(id)")),
                "postgres",
                "atlas-qualified-v1",
            )
        )
        paren_where_decl = {k: v for k, v in paren_col_decl.items() if k != "where_null"} | {"where": "deleted_at IS NULL"}
        paren_where_stmt = 'CREATE INDEX CONCURRENTLY "events_owner_idx" ON "public"."events" ("owner(id)") WHERE deleted_at IS NULL;'
        self.assertEqual(guard.check_sql(self.source(paren_where_decl, paren_where_stmt), "postgres", "atlas-qualified-v1"), [])
        self.assertTrue(
            guard.check_sql(
                self.source(paren_where_decl, paren_where_stmt.replace('"owner(id)"', "owner(id)")),
                "postgres",
                "atlas-qualified-v1",
            )
        )

    def test_expression_keys_and_partial_where_predicates_in_qualified_contract(self):
        where_pred = (
            "method = 'sylphx.app.v1.DeliveryExecutionService.RealizeCellResource' "
            "AND request_type = 'sylphx.app.v1.DeliveryRealizationRequest' "
            "AND lower(btrim(trim(state), '\"')) IN ("
            "'operation_state_pending', 'operation_state_waiting', 'operation_state_running')"
        )
        declaration = {
            "schema": "public",
            "table": "platform_operations",
            "index": "platform_operations_delivery_active_target_idx",
            "columns": ['lower(btrim(trim(state), \'"\'))', "target"],
            "where": where_pred,
            "lock_timeout_ms": 3000,
            "statement_timeout_ms": 240000,
        }
        statement = """CREATE INDEX CONCURRENTLY platform_operations_delivery_active_target_idx
  ON public.platform_operations (lower(btrim(trim(state), '"')), target)
  WHERE method = 'sylphx.app.v1.DeliveryExecutionService.RealizeCellResource'
    AND request_type = 'sylphx.app.v1.DeliveryRealizationRequest'
    AND lower(btrim(trim(state), '"')) IN (
      'operation_state_pending', 'operation_state_waiting', 'operation_state_running'
    );"""
        self.assertEqual(guard.check_sql(self.source(declaration, statement), "postgres", "atlas-qualified-v1"), [])
        dict_col_decl = declaration | {"columns": [{"expr": 'lower(btrim(trim(state), \'"\'))'}, "target"]}
        self.assertEqual(guard.check_sql(self.source(dict_col_decl, statement), "postgres", "atlas-qualified-v1"), [])
        for bad_stmt in [
            statement.replace("btrim(trim(state)", "ltrim(trim(state)"),
            statement.replace(", target)", ", id)"),
            statement.replace(", target)", ", target,)"),
            statement.replace("(lower(btrim(", "(, lower(btrim("),
            statement.replace(", target)", ",, target)"),
            statement.replace("'operation_state_waiting'", "'operation_state_cancelled'"),
            statement.replace("WHERE method =", "WHERE true AND method ="),
        ]:
            with self.subTest(bad_stmt=bad_stmt):
                self.assertTrue(guard.check_sql(self.source(declaration, bad_stmt), "postgres", "atlas-qualified-v1"))
        single_expr_decl = {k: v for k, v in self.declaration.items() if k != "where_null"} | {
            "columns": [{"expr": "lower(state)"}],
        }
        single_expr_stmt = 'CREATE INDEX CONCURRENTLY "events_owner_idx" ON "public"."events" (lower(state));'
        self.assertEqual(guard.check_sql(self.source(single_expr_decl, single_expr_stmt), "postgres", "atlas-qualified-v1"), [])
        for bad_single_stmt in [
            single_expr_stmt.replace("(lower(state))", "(lower(state),)"),
            single_expr_stmt.replace("(lower(state))", "(,lower(state))"),
            single_expr_stmt.replace("(lower(state))", "(lower(state),,id)"),
        ]:
            with self.subTest(bad_single_stmt=bad_single_stmt):
                self.assertTrue(guard.check_sql(self.source(single_expr_decl, bad_single_stmt), "postgres", "atlas-qualified-v1"))
        for bad_decl in [
            declaration | {"where_null": "deleted_at"},
            declaration | {"columns": ["evil_func(state)", "target"]},
            declaration | {"where": "EXISTS (SELECT 1 FROM platform_operations)"},
        ]:
            with self.subTest(bad_decl=bad_decl):
                self.assertTrue(guard.check_sql(self.source(bad_decl, statement), "postgres", "atlas-qualified-v1"))
        num_decl = {k: v for k, v in self.declaration.items() if k != "where_null"} | {
            "where": "owner_id = 1 AND (deleted_at IS NULL OR status = 2)",
        }
        num_stmt = (
            'CREATE INDEX CONCURRENTLY "events_owner_idx" ON "public"."events" ("owner_id") '
            "WHERE owner_id = 1 AND (deleted_at IS NULL OR status = 2);"
        )
        self.assertEqual(guard.check_sql(self.source(num_decl, num_stmt), "postgres", "atlas-qualified-v1"), [])
        self.assertTrue(
            guard.check_sql(
                self.source(num_decl, num_stmt.replace("owner_id = 1", 'owner_id = "1"')),
                "postgres",
                "atlas-qualified-v1",
            )
        )
        quoted_id_decl = num_decl | {"where": 'owner_id = "1" AND (deleted_at IS NULL OR status = 2)'}
        self.assertTrue(guard.check_sql(self.source(quoted_id_decl, num_stmt), "postgres", "atlas-qualified-v1"))
        sci_decl = num_decl | {"where": 'owner_id = "1e1"'}
        sci_quoted_stmt = (
            'CREATE INDEX CONCURRENTLY "events_owner_idx" ON "public"."events" ("owner_id") '
            'WHERE owner_id = "1e1";'
        )
        self.assertEqual(guard.check_sql(self.source(sci_decl, sci_quoted_stmt), "postgres", "atlas-qualified-v1"), [])
        self.assertTrue(
            guard.check_sql(
                self.source(sci_decl, sci_quoted_stmt.replace('"1e1"', "1e1")),
                "postgres",
                "atlas-qualified-v1",
            )
        )
        self.assertNotEqual(
            guard.canon_index_tokens(guard.lex('owner_id = "1e1"', "postgres")[0]),
            guard.canon_index_tokens(guard.lex("owner_id = 1e1", "postgres")[0]),
        )
        case_decl = num_decl | {"where": '"OwnerId" = 1'}
        case_quoted_stmt = (
            'CREATE INDEX CONCURRENTLY "events_owner_idx" ON "public"."events" ("owner_id") '
            'WHERE "OwnerId" = 1;'
        )
        self.assertEqual(guard.check_sql(self.source(case_decl, case_quoted_stmt), "postgres", "atlas-qualified-v1"), [])
        self.assertTrue(
            guard.check_sql(
                self.source(case_decl, case_quoted_stmt.replace('"OwnerId"', "ownerid")),
                "postgres",
                "atlas-qualified-v1",
            )
        )


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.write("db/0001_initial.sql", "CREATE TABLE accounts (id int);")
        self.base = self.commit()

    def git(self, *args):
        return guard.git(self.root, *args).strip()

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "Fixture")
        return self.git("rev-parse", "HEAD")

    def check(self, dirs=None):
        return guard.check_range(self.root, self.base, "HEAD", dirs or ["db"], "postgres")

    def test_new_nested_migration_is_inspected(self):
        self.write("db/nested/0002_drop.sql", "ALTER TABLE accounts DROP COLUMN balance;")
        self.commit()
        errors, count = self.check()
        self.assertEqual(count, 1)
        self.assertIn("DROP COLUMN", "\n".join(errors))

    def test_actual_added_path_adopts_concurrent_contract_without_rechecking_history(self):
        old = "CREATE INDEX CONCURRENTLY IF NOT EXISTS historical_idx ON public.accounts(id);"
        self.write("db/0002_historical.sql", old)
        self.base = self.commit()
        fixture = ConcurrentIndexTests()
        self.write("db/0003_future.sql", fixture.source())
        self.commit()
        self.assertTrue(self.check()[0])
        self.assertEqual(guard.check_range(self.root, self.base, "HEAD", ["db"], "postgres",
                                          concurrent_index_runtime="atlas-qualified-v1"), ([], 1))
        self.write("db/0002_historical.sql", old + "\n-- changed")
        self.commit()
        self.assertIn("merged migration", "\n".join(guard.check_range(
            self.root, self.base, "HEAD", ["db"], "postgres", concurrent_index_runtime="atlas-qualified-v1")[0]))

    def test_additive_migration_and_missing_future_directory_pass(self):
        self.write("db/0002_nickname.sql", "ALTER TABLE accounts ADD nickname text;")
        self.commit()
        self.assertEqual(self.check(["db", "future"]), ([], 1))

    def test_merged_edit_with_marker_still_fails(self):
        self.write("db/0001_initial.sql", "-- contract: release-1\nCREATE TABLE accounts (id bigint);")
        self.commit()
        self.assertIn("merged migration", "\n".join(self.check()[0]))

    def test_merged_delete_and_rename_fail(self):
        self.git("mv", "db/0001_initial.sql", "db/0002_initial.sql")
        self.commit()
        self.assertIn("merged migration", "\n".join(self.check()[0]))
        self.git("rm", "db/0002_initial.sql")
        self.commit()
        self.assertIn("merged migration", "\n".join(self.check()[0]))

    def migration_cutover(self, legacy="atlas/migrations", filename="001.sql"):
        path = f"{legacy}/{filename}"
        sql = "ALTER TABLE accounts ADD FOREIGN KEY (owner_id) REFERENCES owners(id) ON DELETE CASCADE;\n"
        self.write(path, sql)
        self.migration_workflow(legacy)
        self.base = self.commit()
        return path, sql

    def migration_workflow(self, directory):
        scope = "\n".join("            " + line for line in directory.splitlines())
        self.write(".github/workflows/migration-guard.yml", f"""name: Migration Guard
jobs:
  migration-guard:
    steps:
      - uses: SylphxAI/.github/.github/actions/migration-guard@ff0119cef5f9965f4b059467bb8c9e2798aa0289
        with:
          dialect: postgres
          migration-directories: |
{scope}
""")

    def check_cutover(self, dirs="migrations"):
        self.migration_workflow(dirs)
        self.commit()
        env = {
            "GITHUB_WORKSPACE": str(self.root),
            "GITHUB_WORKFLOW_REF": "SylphxAI/example/.github/workflows/migration-guard.yml@refs/pull/1/merge",
            "GITHUB_JOB": "migration-guard",
            "MIGRATION_BASE": self.base,
            "MIGRATION_HEAD": "HEAD",
            "MIGRATION_DIALECT": "postgres",
            "MIGRATION_DIRECTORIES": dirs,
        }
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = guard.main([], env)
        return result, output.getvalue()

    def test_pure_migration_move_with_head_only_or_both_scopes(self):
        initial = self.base
        for legacy in ("atlas/migrations", "drizzle"):
            for scope in ("migrations", f"{legacy}\nmigrations"):
                with self.subTest(legacy=legacy, scope=scope):
                    self.git("reset", "--hard", initial)
                    before, _ = self.migration_cutover(legacy)
                    (self.root / "migrations").mkdir(exist_ok=True)
                    self.git("mv", before, "migrations/001.sql")
                    result, output = self.check_cutover(scope)
                    self.assertEqual(result, 0, output)
                    self.assertIn("0 new SQL migration file", output)

    def test_pure_migration_move_without_workflow_when_both_scopes_supplied(self):
        before, _ = self.migration_cutover()
        (self.root / "migrations").mkdir()
        self.git("mv", before, "migrations/001.sql")
        self.commit()
        self.assertEqual(self.check(["atlas/migrations", "migrations"]), ([], 0))

    def test_move_with_one_byte_edit_fails_even_if_new_sql_is_additive(self):
        before, _ = self.migration_cutover()
        self.write(before, "SELECT 1;\n")
        self.base = self.commit()
        self.git("rm", before)
        self.write("migrations/001.sql", "SELECT 2;\n")
        result, output = self.check_cutover()
        self.assertEqual(result, 1, output)
        self.assertIn(before + ": merged migration", output)

    def test_deleted_migration_fails_even_with_head_only_scope(self):
        before, _ = self.migration_cutover()
        self.git("rm", before)
        result, output = self.check_cutover()
        self.assertEqual(result, 1, output)
        self.assertIn(before + ": merged migration", output)

    def test_destructive_copy_from_retained_source_is_checked(self):
        _, sql = self.migration_cutover()
        self.write("migrations/001.sql", sql)
        result, output = self.check_cutover()
        self.assertEqual(result, 1, output)
        self.assertIn("migrations/001.sql:1: ON DELETE CASCADE", output)

    def test_removing_fixture_is_not_proof_of_migration_provenance(self):
        _, sql = self.migration_cutover()
        self.write("tests/fixtures/001.sql", sql)
        self.base = self.commit()
        (self.root / "migrations").mkdir()
        self.git("mv", "tests/fixtures/001.sql", "migrations/001.sql")
        result, output = self.check_cutover("tests/fixtures\nmigrations")
        self.assertEqual(result, 1, output)
        self.assertIn("migrations/001.sql:1: ON DELETE CASCADE", output)

    def test_existing_unscoped_sql_is_checked_when_its_directory_is_adopted(self):
        self.migration_cutover()
        self.write("migrations/001.sql", "DROP TABLE accounts;")
        self.base = self.commit()
        result, output = self.check_cutover()
        self.assertEqual(result, 1, output)
        self.assertIn("migrations/001.sql:1: DROP TABLE", output)

    def test_schema_snapshot_remains_checked_alongside_pure_move(self):
        before, _ = self.migration_cutover()
        self.write("db/schema.sql", "CREATE TABLE accounts (id int, balance int);")
        self.base = self.commit()
        self.write("db/schema.sql", "CREATE TABLE accounts (id int);")
        (self.root / "migrations").mkdir()
        self.git("mv", before, "migrations/001.sql")
        self.commit()
        errors, count = guard.check_range(self.root, self.base, "HEAD", ["atlas/migrations", "migrations"],
                                          "postgres", schemas=["db/schema.sql"])
        self.assertEqual(count, 0)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("balance", errors[0])

    def test_new_destructive_sql_is_checked_alongside_pure_move(self):
        before, _ = self.migration_cutover()
        self.write("migrations/002_drop.sql", "DROP TABLE accounts;")
        self.git("mv", before, "migrations/001.sql")
        result, output = self.check_cutover()
        self.assertEqual(result, 1, output)
        self.assertIn("migrations/002_drop.sql:1: DROP TABLE", output)
        self.assertNotIn("001.sql:", output)

    def test_one_removal_cannot_exempt_two_identical_destinations(self):
        before, sql = self.migration_cutover()
        self.write("migrations/a/001.sql", sql)
        self.write("migrations/b/001.sql", sql)
        self.git("rm", before)
        result, output = self.check_cutover()
        self.assertEqual(result, 1, output)
        self.assertIn(before + ": merged migration", output)
        self.assertIn("ON DELETE CASCADE", output)

    def test_equal_multiplicity_of_identical_blobs_is_preserved(self):
        before, sql = self.migration_cutover()
        second = "atlas/migrations/nested/001.sql"
        self.write(second, sql)
        self.base = self.commit()
        self.write("migrations/a/001.sql", sql)
        self.write("migrations/b/001.sql", sql)
        self.git("rm", before, second)
        result, output = self.check_cutover()
        self.assertEqual(result, 0, output)

    def test_relocated_revision_counts_toward_new_migration_ordering(self):
        before, _ = self.migration_cutover(filename="0009_historical.sql")
        self.write("migrations/0008_backdated.sql", "SELECT 1;")
        self.git("mv", before, "migrations/0009_historical.sql")
        result, output = self.check_cutover()
        self.assertEqual(result, 1, output)
        self.assertIn("above 9 already on the base", output)

    def _run_workflow_step(self, dirs: str, *, dialect: str = "postgres", runtime: str = "") -> tuple[int, str]:
        env = {
            "GITHUB_WORKSPACE": str(self.root),
            "GITHUB_WORKFLOW_REF": "SylphxAI/example/.github/workflows/migration-guard.yml@refs/pull/1/merge",
            "GITHUB_JOB": "migration-guard",
            "MIGRATION_BASE": self.base,
            "MIGRATION_HEAD": "HEAD",
            "MIGRATION_DIALECT": dialect,
            "MIGRATION_DIRECTORIES": dirs,
            "MIGRATION_CONCURRENT_INDEX_RUNTIME": runtime,
        }
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = guard.main([], env)
        return result, output.getvalue()

    def _write_two_step_workflow(self, first_dirs: str, second_dirs: str, *,
                                 second_dialect: str = "postgres", second_if: str = "",
                                 second_runtime: str = "atlas-qualified-v1"):
        first_scope = "\n".join("            " + line for line in first_dirs.splitlines())
        second_scope = "\n".join("            " + line for line in second_dirs.splitlines())
        cond = f"        if: {second_if}\n" if second_if else ""
        runtime_line = f"          concurrent-index-runtime: {second_runtime}\n" if second_runtime else ""
        self.write(".github/workflows/migration-guard.yml", f"""name: Migration Guard
jobs:
  migration-guard:
    steps:
      - uses: SylphxAI/.github/.github/actions/migration-guard@main
        with:
          dialect: postgres
          migration-directories: |
{first_scope}
      - uses: SylphxAI/.github/.github/actions/migration-guard@main
{cond}        with:
          dialect: {second_dialect}
{runtime_line}          migration-directories: |
{second_scope}
""")

    def test_multi_step_workflow_scope_transfer_preserves_history_and_checks_new_sql(self):
        self.write("services/ai/migrations/0001_init.sql", "CREATE TABLE ai_items (id int PRIMARY KEY);\n")
        self.write("services/data/schema/migrations/0001_init.sql",
                   "CREATE TABLE data_items (id int PRIMARY KEY, owner_id int REFERENCES ai_items(id) ON DELETE CASCADE, due_at timestamptz);\n")
        self.write("services/workflows/migrations/0001_init.sql", "CREATE TABLE wf_runs (id int PRIMARY KEY);\n")
        self._write_two_step_workflow(
            "services/ai/migrations\nservices/data/schema/migrations",
            "services/workflows/migrations",
        )
        self.base = self.commit()

        # Move services/data/schema/migrations from step 1 to step 2 (atlas-qualified-v1) and add a new concurrent index migration.
        self._write_two_step_workflow(
            "services/ai/migrations",
            "services/data/schema/migrations\nservices/workflows/migrations",
        )
        self.write(
            "services/data/schema/migrations/0002_reclaim_idx.sql",
            ConcurrentIndexTests().source(),
        )
        self.commit()

        rc1, out1 = self._run_workflow_step("services/ai/migrations")
        self.assertEqual(rc1, 0, out1)
        self.assertIn("0 new SQL migration file", out1)

        rc2, out2 = self._run_workflow_step(
            "services/data/schema/migrations\nservices/workflows/migrations",
            runtime="atlas-qualified-v1",
        )
        self.assertEqual(rc2, 0, out2)
        self.assertIn("1 new SQL migration file", out2)

        # Mutating a historical file in the transferred directory fails immutability in both steps.
        self.write("services/data/schema/migrations/0001_init.sql", "CREATE TABLE data_items (id int PRIMARY KEY);\n")
        self.commit()
        rc1_mut, out1_mut = self._run_workflow_step("services/ai/migrations")
        self.assertEqual(rc1_mut, 1, out1_mut)
        self.assertIn("services/data/schema/migrations/0001_init.sql: merged migration", out1_mut)
        rc2_mut, out2_mut = self._run_workflow_step(
            "services/data/schema/migrations\nservices/workflows/migrations",
            runtime="atlas-qualified-v1",
        )
        self.assertEqual(rc2_mut, 1, out2_mut)
        self.assertIn("services/data/schema/migrations/0001_init.sql: merged migration", out2_mut)

    def test_multi_step_workflow_refuses_unscoped_adoption_expressions_conditionals_and_dialect_crossing(self):
        # Unscoped directory adopted into step 2 still has its historical destructive SQL checked.
        self.write("services/ai/migrations/0001_init.sql", "CREATE TABLE ai_items (id int PRIMARY KEY);\n")
        self.write("services/workflows/migrations/0001_init.sql", "CREATE TABLE wf_runs (id int PRIMARY KEY);\n")
        self.write("services/new/migrations/0001_drop.sql", "DROP TABLE accounts;\n")
        self._write_two_step_workflow("services/ai/migrations", "services/workflows/migrations")
        self.base = self.commit()
        self._write_two_step_workflow("services/ai/migrations", "services/workflows/migrations\nservices/new/migrations")
        self.commit()
        rc, out = self._run_workflow_step("services/workflows/migrations\nservices/new/migrations", runtime="atlas-qualified-v1")
        self.assertEqual(rc, 1, out)
        self.assertIn("services/new/migrations/0001_drop.sql:1: DROP TABLE", out)

        # Expression in any base guard step refuses workflow scope edits.
        self._write_two_step_workflow("services/ai/migrations", "${{ inputs.dirs }}")
        self.base = self.commit()
        self._write_two_step_workflow("services/ai/migrations", "services/workflows/migrations")
        self.commit()
        rc, out = self._run_workflow_step("services/workflows/migrations", runtime="atlas-qualified-v1")
        self.assertEqual(rc, 1, out)
        self.assertIn("literal base migration-directories", out)

        # Conditional step-level `if:` on a base guard step refuses workflow scope edits.
        self._write_two_step_workflow("services/ai/migrations", "services/workflows/migrations", second_if="false")
        self.base = self.commit()
        self._write_two_step_workflow("services/ai/migrations", "services/workflows/migrations")
        self.commit()
        rc, out = self._run_workflow_step("services/workflows/migrations", runtime="atlas-qualified-v1")
        self.assertEqual(rc, 1, out)
        self.assertIn("literal base migration-directories", out)

        # Cross-dialect transfer (mysql -> postgres) never grandfathers mysql SQL as historical postgres SQL.
        self.write("services/legacy_mysql/0001_drop.sql", "DROP TABLE legacy_accounts;\n")
        self._write_two_step_workflow(
            "services/ai/migrations",
            "services/legacy_mysql",
            second_dialect="mysql",
            second_runtime="",
        )
        self.base = self.commit()
        self._write_two_step_workflow(
            "services/ai/migrations\nservices/legacy_mysql",
            "services/workflows/migrations",
            second_dialect="mysql",
            second_runtime="",
        )
        self.commit()
        rc, out = self._run_workflow_step("services/ai/migrations\nservices/legacy_mysql", dialect="postgres")
        self.assertEqual(rc, 1, out)
        self.assertIn("services/legacy_mysql/0001_drop.sql:1: DROP TABLE", out)

    def test_numbered_migration_must_follow_merged_chain_even_with_marker(self):
        self.write("db/0000_backdated.sql", "-- contract: release-1\nSELECT 1;")
        self.commit()
        self.assertIn("above 1", "\n".join(self.check()[0]))

    def test_duplicate_new_versions_fail(self):
        self.write("db/0002_one.sql", "SELECT 1;")
        self.write("db/0002_two.sql", "SELECT 2;")
        self.commit()
        self.assertIn("unique", "\n".join(self.check()[0]))

    def test_symlink_cannot_read_uninspected_sql(self):
        os.symlink("0001_initial.sql", self.root / "db/0002_link.sql")
        self.commit()
        self.assertIn("regular SQL file", "\n".join(self.check()[0]))

    def test_branch_behind_main_uses_common_ancestor(self):
        self.git("checkout", "-qb", "feature")
        self.write("note.txt", "feature")
        feature = self.commit()
        self.git("checkout", "-q", "main")
        self.write("db/0002_main.sql", "SELECT 1;")
        newer_main = self.commit()
        self.assertEqual(guard.check_range(self.root, newer_main, feature, ["db"], "postgres"), ([], 0))

    def test_branch_behind_main_cannot_insert_migration_before_newer_main_top(self):
        self.git("checkout", "-qb", "feature")
        self.write("db/0002_feature.sql", "SELECT 1;")
        feature = self.commit()
        self.git("checkout", "-q", "main")
        self.write("db/0003_main.sql", "SELECT 1;")
        newer_main = self.commit()
        errors, count = guard.check_range(self.root, newer_main, feature, ["db"], "postgres")
        self.assertEqual(count, 1)
        self.assertIn("above 3 already on the base", "\n".join(errors))

    def test_future_timestamp_migration_is_refused(self):
        from datetime import datetime, timedelta, timezone
        future_prefix = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y%m%d%H%M%S")
        self.write(f"db/{future_prefix}_hkt_mistake.sql", "SELECT 1;")
        self.commit()
        errors, _ = self.check()
        self.assertIn("is in the future (more than 15 minutes ahead of UTC)", "\n".join(errors))

    def test_clock_governed_store_accepts_48_day_clock_after_quiet_days(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        base_clock = (now + timedelta(days=44)).strftime("%Y%m%d%H%M%S")
        self.write("scripts/migrations/clock-stores.txt", "db\n")
        self.write(f"db/{base_clock}_earlier_clock.sql", "SELECT 1;")
        self.base = self.commit()
        current_clock = (now + timedelta(days=48)).strftime("%Y%m%d%H%M%S")
        self.write(f"db/{current_clock}_current_clock.sql", "SELECT 1;")
        self.commit()
        self.assertEqual(self.check(), ([], 1))
        ahead_of_clock = (now + timedelta(days=48, hours=8)).strftime("%Y%m%d%H%M%S")
        self.write(f"db/{ahead_of_clock}_beyond_clock.sql", "SELECT 1;")
        self.commit()
        errors, _ = self.check()
        self.assertIn("is in the future (more than 15 minutes ahead of UTC)", "\n".join(errors))

    def test_main_reports_failure_and_never_executes_sql(self):
        self.write("db/0002_drop.sql", "DROP TABLE accounts;")
        self.commit()
        env = {"GITHUB_WORKSPACE": str(self.root), "MIGRATION_BASE": self.base, "MIGRATION_HEAD": "HEAD", "MIGRATION_DIALECT": "postgres", "MIGRATION_DIRECTORIES": "db\nfuture"}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(guard.main([], env), 1)
        self.assertIn("DROP TABLE", output.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(guard.main([], {**env, "MIGRATION_BASE": "missing-ref"}), 1)

    def test_merge_group_checks_against_target_branch_when_queue_ahead_has_violation(self):
        self.git("checkout", "-qb", "queue-ahead")
        self.write("db/0002_bad_ahead.sql", "DROP TABLE accounts;")
        ahead = self.commit()
        self.write("db/0003_good_second.sql", "ALTER TABLE accounts ADD nickname text;")
        second = self.commit()
        event_path = self.root / "event.json"
        event_path.write_text(json.dumps({
            "merge_group": {"base_ref": "refs/heads/main", "base_sha": ahead, "head_sha": second},
        }))
        env = {
            "GITHUB_WORKSPACE": str(self.root),
            "GITHUB_EVENT_PATH": str(event_path),
            "MIGRATION_DIALECT": "postgres",
            "MIGRATION_DIRECTORIES": "db",
        }
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(guard.main([], env), 1)
        self.assertIn("0002_bad_ahead.sql", output.getvalue())

    def _queue(self, ahead_version: str, behind_version: str) -> dict[str, str]:
        # Two PRs branch from the same main; the queue squashes the first onto
        # main and builds the second entry on top of it.
        base = self.base
        self.git("checkout", "-qb", "queue")
        self.write(f"db/{ahead_version}_ahead.sql", "ALTER TABLE accounts ADD nickname text;")
        self.commit()
        self.write(f"db/{behind_version}_behind.sql", "ALTER TABLE accounts ADD alias text;")
        entry = self.commit()
        event_path = self.root / "event.json"
        event_path.write_text(json.dumps({
            "merge_group": {"base_ref": "refs/heads/main", "base_sha": base, "head_sha": entry},
        }))
        return {
            "GITHUB_WORKSPACE": str(self.root),
            "GITHUB_EVENT_PATH": str(event_path),
            "MIGRATION_DIALECT": "postgres",
            "MIGRATION_DIRECTORIES": "db",
        }

    def test_merge_group_entry_must_sort_above_migrations_queued_ahead(self):
        env = self._queue("0003", "0002")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(guard.main([], env), 1)
        text = output.getvalue()
        self.assertIn("0002_behind.sql: migration version must be unique and above 3 already on the base", text)
        self.assertIn("rename it to a newer UTC timestamp", text)
        self.assertNotIn("0003_ahead.sql: migration version", text)

    def test_merge_group_entry_above_migrations_queued_ahead_passes(self):
        env = self._queue("0002", "0003")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(guard.main([], env), 0)
        self.assertIn("Migration safety check passed", output.getvalue())

    def test_merge_group_entry_without_readable_parent_fails_closed(self):
        env = self._queue("0002", "0003")
        real_run = subprocess.run

        def no_parent(cmd, *args, **kwargs):
            if cmd[-1].endswith("^1^{commit}"):
                return subprocess.CompletedProcess(cmd, 1, "", "")
            return real_run(cmd, *args, **kwargs)

        with unittest.mock.patch.object(guard.subprocess, "run", side_effect=no_parent):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(guard.main([], env), 1)
        self.assertIn("cannot read the merge group head's parent", output.getvalue())

    def test_short_numeric_withdrawal_on_followup_push(self):
        import hashlib
        directory = "server/.drizzle"
        old = f"{directory}/0066_growth_liveops.sql"
        replacement = f"{directory}/20261216041500_growth_liveops.sql"
        registry = "scripts/migrations/unapplied-withdrawals.json"
        sql = "ALTER TABLE players ALTER COLUMN score TYPE bigint;\n"
        self.write(f"{directory}/20261205185000_players.sql", "CREATE TABLE players (score int);\n")
        previous = self.commit()
        self.write(old, sql)
        blocked = self.commit()
        errors, _ = guard.check_range(self.root, previous, blocked, [directory], "postgres")
        self.assertIn("above 20261205185000", "\n".join(errors))
        entry = {
            "path": old,
            "sha256": hashlib.sha256(sql.encode()).hexdigest(),
            "evidence": {
                "observed_at": "2026-12-16T04:14:00Z",
                "database": "test/production",
                "atlas_revision_rows": 0,
                "file_digest_rows": 0,
                "positive_control_version": "20261205185000",
                "reason": "Blocked before deployment; correcting the version.",
            },
        }
        self.git("mv", old, replacement)
        self.write(registry, json.dumps([entry]))
        head = self.commit()
        self.write("event.json", json.dumps({"before": blocked}))
        base, tip = guard.event_range({"GITHUB_EVENT_PATH": str(self.root / "event.json"), "GITHUB_SHA": head})
        self.assertEqual((base, tip), (blocked, head))
        self.assertEqual(guard.check_range(self.root, base, tip, [directory], "postgres"), ([], 1))

        def assert_refused():
            errors, _ = guard.check_range(self.root, blocked, "HEAD", [directory], "postgres")
            self.assertIn(f"{old}: merged migration", "\n".join(errors))

        with unittest.mock.patch.dict(os.environ, {"ATLAS_APPLIED_VERSIONS": "20261205185000,0066"}):
            assert_refused()
        self.write(registry, json.dumps([{**entry, "sha256": "0" * 64}]))
        self.commit()
        assert_refused()
        self.git("rm", registry)
        self.commit()
        assert_refused()

        for prefix in ("006x", "066", "123456789012345"):
            with self.subTest(prefix=prefix):
                old = f"{directory}/{prefix}_growth_liveops.sql"
                self.write(old, sql)
                blocked = self.commit()
                self.git("rm", old)
                self.write(registry, json.dumps([{**entry, "path": old}]))
                self.commit()
                assert_refused()

    def test_recorded_unapplied_withdrawal_and_refusals(self):
        import hashlib
        from datetime import datetime, timezone

        clock = unittest.mock.patch.object(guard, "datetime", wraps=datetime)
        self.addCleanup(clock.stop)
        clock.start().now.return_value = datetime(2026, 12, 18, 4, tzinfo=timezone.utc)

        unapplied = "db/20261217091104_unapplied_kind.sql"
        sql = "ALTER TABLE accounts ADD COLUMN nickname text;\n"
        self.write(unapplied, sql)
        base = self.commit()
        digest = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        valid_entry = {
            "path": unapplied,
            "sha256": digest,
            "evidence": {
                "observed_at": "2026-10-31T03:33:58Z",
                "database": "platform/sylphx_prod",
                "atlas_revision_rows": 0,
                "file_digest_rows": 0,
                "positive_control_version": "20261217010724",
                "reason": "Never applied in production; replaced by 20261218033442.",
            },
        }
        self.git("rm", unapplied)
        self.write("scripts/migrations/unapplied-withdrawals.json", json.dumps([valid_entry]))
        self.write("db/20261218033442_replacement.sql", "ALTER TABLE accounts ADD COLUMN nickname text;\n")
        self.commit()
        self.assertEqual(guard.check_range(self.root, base, "HEAD", ["db"], "postgres"), ([], 1))
        with unittest.mock.patch.dict(os.environ, {"ATLAS_APPLIED_VERSIONS": "20261217091104"}):
            self.assertIn("merged migration", "\n".join(guard.check_range(self.root, base, "HEAD", ["db"], "postgres")[0]))
        for bad_evidence in [
            {**valid_entry["evidence"], "atlas_revision_rows": 1},
            {**valid_entry["evidence"], "atlas_revision_rows": False},
            {**valid_entry["evidence"], "file_digest_rows": 1},
            {**valid_entry["evidence"], "positive_control_version": "20261217091104"},
            {**valid_entry["evidence"], "positive_control_version": "123"},
            {**valid_entry["evidence"], "observed_at": "not-a-timestamp"},
            {**valid_entry["evidence"], "database": "   "},
            {**valid_entry["evidence"], "reason": ""},
        ]:
            self.write("scripts/migrations/unapplied-withdrawals.json", json.dumps([{**valid_entry, "evidence": bad_evidence}]))
            self.commit()
            self.assertIn("merged migration", "\n".join(guard.check_range(self.root, base, "HEAD", ["db"], "postgres")[0]))
        self.write("scripts/migrations/unapplied-withdrawals.json", json.dumps([{**valid_entry, "sha256": "0" * 64}]))
        self.commit()
        self.assertIn("merged migration", "\n".join(guard.check_range(self.root, base, "HEAD", ["db"], "postgres")[0]))
        self.write("scripts/migrations/unapplied-withdrawals.json", json.dumps([valid_entry, valid_entry]))
        self.commit()
        self.assertIn("merged migration", "\n".join(guard.check_range(self.root, base, "HEAD", ["db"], "postgres")[0]))

        archive = "db-withdrawn/20261217091104_unapplied_kind.sql"
        receipt = "docs/audit/2026-10-31-zero-step.json"
        receipt_body = '{"applied": 0, "total": 2}\n'
        receipt_digest = hashlib.sha256(receipt_body.encode("utf-8")).hexdigest()
        self.write(archive, sql)
        self.write(receipt, receipt_body)
        zero_step_entry = {
            "path": unapplied,
            "sha256": digest,
            "archive": archive,
            "evidence": {
                "observed_at": "2026-10-31T16:14:55.854572+00:00",
                "database": "platform/sylphx_prod",
                "atlas_revision_rows": 1,
                "atlas_applied_statements": 0,
                "atlas_total_statements": 2,
                "atlas_error": "pq: lock retry budget exhausted (55P03)",
                "atlas_partial_hashes": None,
                "file_digest_rows": 0,
                "positive_control_version": "20261217010724",
                "schema_objects_absent": ["accounts.nickname"],
                "reason": "Zero-step failed revision archived before replacement.",
                "receipt": receipt,
                "receipt_sha256": receipt_digest,
            },
        }
        self.write("scripts/migrations/unapplied-withdrawals.json", json.dumps([zero_step_entry]))
        self.commit()
        self.assertEqual(guard.check_range(self.root, base, "HEAD", ["db"], "postgres"), ([], 1))
        for bad_zero_step in [
            {**zero_step_entry, "archive": "db-withdrawn/wrong_name.sql"},
            {**zero_step_entry, "evidence": {**zero_step_entry["evidence"], "atlas_applied_statements": 1}},
            {**zero_step_entry, "evidence": {**zero_step_entry["evidence"], "atlas_partial_hashes": ["h1"]}},
            {**zero_step_entry, "evidence": {**zero_step_entry["evidence"], "schema_objects_absent": []}},
            {**zero_step_entry, "evidence": {**zero_step_entry["evidence"], "receipt_sha256": "0" * 64}},
        ]:
            self.write("scripts/migrations/unapplied-withdrawals.json", json.dumps([bad_zero_step]))
            self.commit()
            self.assertIn("merged migration", "\n".join(guard.check_range(self.root, base, "HEAD", ["db"], "postgres")[0]))
        self.write(archive, "ALTER TABLE accounts ADD COLUMN nickname text; -- altered\n")
        self.write("scripts/migrations/unapplied-withdrawals.json", json.dumps([zero_step_entry]))
        self.commit()
        self.assertIn("merged migration", "\n".join(guard.check_range(self.root, base, "HEAD", ["db"], "postgres")[0]))

    def test_catalog_backed_check_constraint_widening_and_refusals(self):
        widening = """
        DO $widen$
        DECLARE
          current_def text;
          kinds text[];
          kind_list text;
        BEGIN
          PERFORM set_config('lock_timeout', '2s', true);
          SELECT pg_get_constraintdef(oid) INTO current_def
            FROM pg_constraint
           WHERE conname = 'child_resources_kind_check'
             AND conrelid = 'public.child_resources'::regclass;
          SELECT array_agg(DISTINCT m[1] ORDER BY m[1]) INTO kinds
            FROM regexp_matches(current_def, '''([A-Za-z.]+)''::text', 'g') AS m;
          SELECT string_agg(quote_literal(k), ', ' ORDER BY k) INTO kind_list
            FROM unnest(kinds || ARRAY['VMPodScrape']) AS k;
          EXECUTE format(
            'ALTER TABLE public.child_resources DROP CONSTRAINT child_resources_kind_check, '
            'ADD CONSTRAINT child_resources_kind_check CHECK (kind = ANY (ARRAY[%s])) NOT VALID',
            kind_list
          );
        END
        $widen$;
        """
        self.assertEqual(guard.check_sql(widening, "postgres"), [])
        for bad in [
            widening.replace("NOT VALID", ""),
            widening.replace("DROP CONSTRAINT child_resources_kind_check", "DROP CONSTRAINT other_check"),
            widening.replace("'lock_timeout'", "'search_path'"),
            widening.replace("EXECUTE format(", "kind_list := '''x'''; EXECUTE format("),
            widening.replace(", '\n            'ADD", ", ' 'ADD"),
        ]:
            with self.subTest(bad=bad):
                self.assertIn("dynamic SQL", str(guard.check_sql(bad, "postgres")))

    def test_concurrent_index_requires_timeouts_and_preceding_drop_without_if_not_exists(self):
        good = """
        -- atlas:txmode none
        SET lock_timeout = '5s';
        SET statement_timeout = '30s';
        DROP INDEX CONCURRENTLY IF EXISTS public.devices_holder_idx;
        CREATE INDEX CONCURRENTLY devices_holder_idx
          ON public.devices (org_id, project_id, env_id, holder_agent_id);
        """
        self.assertEqual(guard.violations(good, "postgres"), [])
        for runtime in ["", "atlas-qualified-v1"]:
            self.assertIn("concurrent index:", str(guard.check_sql(good, "postgres", runtime)))
            self.assertIn("concurrent index:", str(guard.check_sql(
                "-- contract: released-expand\n" + good, "postgres", runtime)))

        good_set_config = """
        -- atlas:txmode none
        SELECT set_config('lock_timeout', '5000ms', false);
        SELECT set_config('statement_timeout', '30000ms', false);
        DROP INDEX CONCURRENTLY IF EXISTS devices_holder_idx;
        CREATE UNIQUE INDEX CONCURRENTLY "devices_holder_idx" ON devices (id);
        """
        self.assertEqual(guard.violations(good_set_config, "postgres"), [])

        # Spiron 20270101170000_devices_holder_index.sql failure shape: missing statement_timeout.
        spiron_missing_stmt_timeout = """
        -- atlas:txmode none
        SET lock_timeout = '5s';
        DROP INDEX CONCURRENTLY IF EXISTS public.devices_holder_idx;
        CREATE INDEX CONCURRENTLY devices_holder_idx
          ON public.devices (org_id, project_id, env_id, holder_agent_id);
        """
        errors = str(guard.violations(spiron_missing_stmt_timeout, "postgres"))
        self.assertIn("DROP INDEX CONCURRENTLY requires preceding non-zero lock_timeout and statement_timeout", errors)
        self.assertIn("CREATE INDEX CONCURRENTLY requires preceding non-zero lock_timeout and statement_timeout", errors)

        for bad, expected in [
            (
                good.replace("SET lock_timeout = '5s';", ""),
                "requires preceding non-zero lock_timeout and statement_timeout",
            ),
            (
                good.replace("SET statement_timeout = '30s';", "SET statement_timeout = '0s';"),
                "requires preceding non-zero lock_timeout and statement_timeout",
            ),
            (
                good.replace("SET statement_timeout = '30s';", "SET statement_timeout = '30s'; RESET statement_timeout;"),
                "requires preceding non-zero lock_timeout and statement_timeout",
            ),
            (
                good.replace("DROP INDEX CONCURRENTLY IF EXISTS public.devices_holder_idx;", ""),
                "requires a preceding DROP INDEX CONCURRENTLY IF EXISTS for the same index",
            ),
            (
                good.replace("DROP INDEX CONCURRENTLY IF EXISTS public.devices_holder_idx;", "DROP INDEX IF EXISTS public.devices_holder_idx;"),
                "requires a preceding DROP INDEX CONCURRENTLY IF EXISTS for the same index",
            ),
            (
                good.replace("DROP INDEX CONCURRENTLY IF EXISTS public.devices_holder_idx;", "DROP INDEX CONCURRENTLY public.devices_holder_idx;"),
                "requires a preceding DROP INDEX CONCURRENTLY IF EXISTS for the same index",
            ),
            (
                good.replace("DROP INDEX CONCURRENTLY IF EXISTS public.devices_holder_idx;", "DROP INDEX CONCURRENTLY IF EXISTS other_schema.devices_holder_idx;"),
                "requires a preceding DROP INDEX CONCURRENTLY IF EXISTS for the same index",
            ),
            (
                good.replace("CREATE INDEX CONCURRENTLY devices_holder_idx", "CREATE INDEX CONCURRENTLY IF NOT EXISTS devices_holder_idx"),
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS skips an invalid index shell",
            ),
            (
                good + "\nCREATE INDEX CONCURRENTLY devices_holder_idx ON public.devices (id);",
                "requires a preceding DROP INDEX CONCURRENTLY IF EXISTS for the same index",
            ),
        ]:
            with self.subTest(bad=bad):
                self.assertIn(expected, str(guard.violations(bad, "postgres")))



    def test_paired_hot_table_resume_safe_concurrent_index_is_accepted_in_range(self):
        self.write(
            "db/20261106020001_owner_lookup_index.sql",
            """-- atlas:txmode none
SET lock_timeout = 0;
SET statement_timeout = '600s';
CREATE INDEX CONCURRENTLY IF NOT EXISTS child_resources_unfinished_owner_idx
    ON public.child_resources (env_service_id)
    WHERE lifecycle_state <> 'deleted';
RESET statement_timeout;
RESET lock_timeout;
""",
        )
        self.write(
            "db/20261106020002_owner_lookup_index_valid.sql",
            """DO $validity$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_index
                  WHERE indexrelid = to_regclass('public.child_resources_unfinished_owner_idx')
                    AND indisvalid AND indisready) THEN
    RAISE EXCEPTION 'child_resources_unfinished_owner_idx missing or invalid; repair concurrent build before resuming';
  END IF;
END
$validity$;
""",
        )
        self.commit()
        errors, count = self.check()
        self.assertEqual(count, 2)
        self.assertEqual(errors, [])

    def test_unpaired_concurrent_index_if_not_exists_is_rejected_in_range(self):
        self.write(
            "db/20261106020001_owner_lookup_index.sql",
            """-- atlas:txmode none
SET lock_timeout = 0;
SET statement_timeout = '600s';
CREATE INDEX CONCURRENTLY IF NOT EXISTS child_resources_unfinished_owner_idx
    ON public.child_resources (env_service_id);
RESET statement_timeout;
RESET lock_timeout;
""",
        )
        self.commit()
        errors, count = self.check()
        self.assertEqual(count, 1)
        self.assertTrue(any("concurrent index:" in e for e in errors), errors)

    def test_unconditional_concurrent_index_pair_is_rejected_without_runtime_adoption(self):
        self.write("db/20261226150000_clock_anchor.sql", "SELECT 1;")
        self.base = self.commit()
        index_sql = """-- atlas:txmode none
SET lock_timeout = 0;
SET statement_timeout = '240s';
DROP INDEX CONCURRENTLY IF EXISTS public.platform_operations_delivery_active_target_idx;
CREATE INDEX CONCURRENTLY platform_operations_delivery_active_target_idx
  ON public.platform_operations (lower(btrim(trim(state), '"')), target)
  WHERE method = 'sylphx.app.v1.DeliveryExecutionService.RealizeCellResource'
    AND request_type = 'sylphx.app.v1.DeliveryRealizationRequest'
    AND lower(btrim(trim(state), '"')) IN (
      'operation_state_pending', 'operation_state_waiting', 'operation_state_running'
    );
RESET statement_timeout;
RESET lock_timeout;
"""
        validity_sql = """DO $delivery_active_operations_index_validity$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_index
    WHERE indexrelid = to_regclass('public.platform_operations_delivery_active_target_idx')
      AND indisvalid AND indisready
  ) THEN
    RAISE EXCEPTION 'platform_operations_delivery_active_target_idx missing or invalid; repair concurrent build before resuming';
  END IF;
END
$delivery_active_operations_index_validity$;
"""
        self.write("db/20261226155550_delivery_active_operations_index.sql", index_sql)
        self.write("db/20261226155605_delivery_active_operations_index_validity.sql", validity_sql)
        self.commit()
        errors, count = self.check()
        self.assertEqual(count, 2)
        self.assertTrue(any("concurrent index:" in e for e in errors), errors)
        self.assertTrue(guard.check_sql(index_sql, "postgres", later_bodies=(validity_sql,)))


class EventAndManifestTests(unittest.TestCase):
    def test_pr_group_push_and_explicit_ranges(self):
        for event, expected in [
            ({"pull_request": {"base": {"sha": "pr-base"}, "head": {"sha": "pr-head"}}}, ("pr-base", "pr-head")),
            ({"merge_group": {"base_sha": "group-base", "head_sha": "group-head"}}, ("group-base", "group-head")),
            ({"before": "push-base"}, ("push-base", "push-head")),
        ]:
            with self.subTest(event=event), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "event.json"
                path.write_text(json.dumps(event))
                env = {"GITHUB_EVENT_PATH": str(path), "GITHUB_SHA": "push-head"}
                self.assertEqual(guard.event_range(env), expected)
                self.assertEqual(guard.event_range({**env, "MIGRATION_BASE": "explicit-base", "MIGRATION_HEAD": "explicit-head"}), ("explicit-base", "explicit-head"))

    def test_no_base_and_invalid_configuration_fail_closed(self):
        for env in [{}, {"MIGRATION_BASE": "0" * 40}]:
            with self.assertRaises(ValueError):
                guard.event_range(env)
        for raw in ["", "../outside", "/absolute", "db/*.sql"]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                guard.directories(raw)

    def test_manifest_uses_environment_and_bundled_script(self):
        import yaml
        manifest = yaml.safe_load((ACTION / "action.yml").read_text())
        step = manifest["runs"]["steps"][0]
        self.assertEqual(manifest["runs"]["using"], "composite")
        self.assertIn("$GITHUB_ACTION_PATH/migration_guard.py", step["run"])
        self.assertNotIn("${{", step["run"])
        self.assertEqual(step["env"]["MIGRATION_DIRECTORIES"], "${{ inputs.migration-directories }}")
        self.assertEqual(manifest["inputs"]["dialect-from-suffix"]["default"], "false")
        self.assertEqual(step["env"]["MIGRATION_DIALECT_FROM_SUFFIX"], "${{ inputs.dialect-from-suffix }}")
        self.assertEqual(step["env"]["MIGRATION_CONCURRENT_INDEX_RUNTIME"], "${{ inputs.concurrent-index-runtime }}")


if __name__ == "__main__":
    unittest.main()
