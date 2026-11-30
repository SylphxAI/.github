"""Lossless forward conversions, with Git-backed history and snapshot parity."""
import subprocess

from pathlib import Path
import tempfile
import unittest

from test_migration_guard import guard


WIDENINGS = [
    ("numeric(5,1)", "decimal(6,2)"), ("numeric(3,1)", "numeric(4,2)"),
    ("numeric(4,1)", "decimal(5,2)"), ("numeric(4)", "numeric(6,2)"),
    ("numeric(4,1)", "numeric"), ("numeric(2,-2)", "numeric(5,1)"),
    ("int2", "integer"), ("int", "int8"), ("bigint", "decimal"),
    ("smallint", "numeric(7,2)"), ("int4", "numeric(12,2)"), ("int8", "numeric(21,2)"),
    ("real", "double precision"), ("float4", "float8"),
    ("varchar(50)", "character varying(255)"), ("varchar(255)", "text"),
    ("character varying(10)", "varchar"), ("varchar", "text"),
    ("char(40)", "varchar(50)"), ("character(40)", "text"),
    ("varchar(50)", "VARCHAR ( 50 )"),
]
NARROWINGS = [
    ("numeric(5,1)", "numeric(5,2)"), ("numeric(6,2)", "numeric(5,2)"),
    ("numeric(6,2)", "numeric(5,1)"), ("numeric(6,2)", "numeric(7,1)"),
    ("numeric", "numeric(20,5)"), ("int2", "numeric(6,2)"),
    ("int4", "numeric(11,2)"), ("bigint", "numeric(20,2)"),
    ("bigint", "numeric(19,-1)"), ("bigint", "int"),
    ("double precision", "real"), ("varchar(50)", "varchar(20)"),
    ("text", "varchar(255)"), ("numeric(4,1)[]", "numeric(5,2)[]"),
    ("custom.numeric(4,1)", "numeric(5,2)"), ("varchar(10) COLLATE \"C\"", "varchar(40)"),
]


class LosslessTypeTests(unittest.TestCase):
    def test_forward_and_snapshot_agree(self):
        for before, after in WIDENINGS + NARROWINGS:
            with self.subTest(before=before, after=after):
                old = f"CREATE TABLE app.amounts (amount {before});"
                new = f"CREATE TABLE app.amounts (amount {after});"
                sql = f"{old}\nALTER TABLE app.amounts ALTER COLUMN amount TYPE {after};"
                expected = (before, after) in WIDENINGS
                self.assertEqual(not guard.check_sql(sql, "postgres"), expected)
                self.assertEqual(not guard.check_schema(old, new, "postgres"), expected)


    def test_types_evolve_across_statements_and_qualified_names(self):
        sql = '''
        CREATE TABLE "public".Entries ("Total" smallint, rate real, code varchar(50));
        ALTER TABLE PUBLIC.entries ADD COLUMN extra numeric(3,1);
        ALTER TABLE "entries" ALTER "Total" TYPE integer,
          ALTER rate TYPE double precision, ALTER code TYPE varchar(255);
        ALTER TABLE public.entries ALTER COLUMN "Total" SET DATA TYPE bigint,
          ALTER COLUMN code SET DATA TYPE text, ALTER extra SET DATA TYPE numeric(4,2);
        ALTER TABLE entries ALTER "Total" TYPE numeric;
        '''
        assert guard.check_sql(sql, "postgres") == []
        assert guard.check_sql(sql + 'ALTER TABLE entries ALTER "Total" TYPE bigint;', "postgres")


    def test_stale_history_cannot_authorize_alter(self):
        for intervening in [
            "ALTER TABLE entries ALTER n TYPE bigint;",
            "ALTER TABLE entries DROP COLUMN n;",
            "ALTER TABLE entries RENAME n TO new_n;",
            "ALTER TABLE entries RENAME TO new_entries;",
            "ALTER TABLE entries SET SCHEMA other;",
            "DROP TABLE entries; CREATE TABLE entries (n bigint);",
            "DO $$ BEGIN ALTER TABLE entries ALTER n TYPE bigint; END $$;",
            "SET search_path = other, public;",
            "SELECT set_config('search_path', 'other, public', false);",
            "CREATE TEMP TABLE entries (n bigint);",
            "BEGIN; ALTER TABLE entries ALTER n TYPE bigint; ROLLBACK;",
        ]:
            with self.subTest(intervening=intervening):
                facts = guard.ColumnTypeHistory()
                old = 'CREATE TABLE entries (n smallint); ' + intervening
                facts.replay(guard.sql_statements(guard.lex(old, "postgres")[0], "postgres"), "postgres")
                errors = guard.check_sql('ALTER TABLE entries ALTER n TYPE integer;', 'postgres', type_history=facts)
                assert errors == [(1, "column type change (narrowing cannot be excluded)")]



    def test_unknown_column_and_using_need_a_contract(self):
        old = "CREATE TABLE t (quantity numeric(5,1));"
        for stmt in ("ALTER TABLE t ALTER qty TYPE numeric(6,2);",
                     "ALTER TABLE t ALTER quantity TYPE numeric(6,2) USING 0;",
                     "ALTER TABLE t ALTER quantity TYPE numeric(5,1) USING 0;",
                     'ALTER TABLE t ALTER "Quantity" TYPE numeric(6,2);',
                     "ALTER TABLE other.t ALTER quantity TYPE numeric(6,2);",
                     "ALTER TABLE t ALTER quantity SET DATA TYPE numeric(6,2) USING round(quantity);"):
            assert "column type change" in str(guard.check_sql(old + "\n" + stmt, "postgres"))
            assert guard.check_sql(old + "\n-- contract: released-expand\n" + stmt, "postgres") == []


    def test_same_alter_cannot_supply_earlier_type(self):
        sql = "ALTER TABLE t ADD COLUMN qty numeric(5,1), ALTER qty TYPE numeric(6,2);"
        assert "column type change" in str(guard.check_sql(sql, "postgres"))


    def test_earlier_contracted_using_records_declared_destination(self):
        sql = '''
        CREATE TABLE t (quantity bigint);
        -- contract: released-expand
        ALTER TABLE t ALTER quantity SET DATA TYPE numeric(5,1) USING 0;
        ALTER TABLE t ALTER quantity TYPE numeric(6,2);
        '''
        assert guard.check_sql(sql, "postgres") == []


    def test_snapshot_is_dialect_aware(self):
        for dialect, before, after, passes in [
            ("mysql", "decimal(5,1)", "numeric(6,2)", True),
            ("mysql", "smallint", "bigint", True),
            ("mysql", "bigint", "decimal", False),  # MySQL DECIMAL defaults to (10,0)
            ("mysql", "decimal(6,2)", "decimal", False),
            ("mysql", "int unsigned", "int", False),
            ("mysql", "varchar(20) DEFAULT '' CHARACTER SET utf8mb4", "varchar(50) DEFAULT '' CHARACTER SET latin1", False),
            ("sqlite", "varchar(20)", "varchar(50)", False),  # no typmod enforcement
            ("sqlite", "integer", "integer", True),
            ("mysql", "double precision", "real", False),
        ]:
            with self.subTest(dialect=dialect, before=before, after=after):
                self.assertEqual(not guard.check_schema(f"CREATE TABLE demo (x {before});",
                                                        f"CREATE TABLE demo (x {after});", dialect), passes)


    def repo(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)

        def git(*args):
            return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()
        git("init", "-q")
        git("config", "user.name", "Migration tests")
        git("config", "user.email", "test@example.invalid")

        def commit(**files):
            for path, sql in files.items():
                p = tmp_path / path
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(sql)
            git("add", ".")
            git("commit", "-qm", "fixture")
            return git("rev-parse", "HEAD")

        return tmp_path, commit


    def test_git_history_accepts_epiow_style_widening_without_marker(self):
        root, commit = self.repo()
        base = commit(**{
            "db/001_initial.sql": 'CREATE TABLE "leave_types" (entitlement numeric(5,1), hours numeric(4,1));',
            "db/002_added.sql": '''
                ALTER TABLE leave_types ADD COLUMN IF NOT EXISTS threshold numeric(3,1) DEFAULT 0;
                CREATE TABLE IF NOT EXISTS approval_levels (from_days numeric(5,1));
                ALTER TABLE leave_types ALTER entitlement TYPE numeric(6,1);
            ''',
        })
        new_file = "db/003_precision.sql"
        head = commit(**{new_file: '''
            ALTER TABLE public.leave_types ALTER COLUMN entitlement TYPE numeric(7,2),
                ALTER COLUMN threshold SET DATA TYPE numeric(4,2), ALTER COLUMN hours TYPE numeric(5,2);
            ALTER TABLE approval_levels ALTER from_days TYPE numeric(6,2);
            ALTER TABLE IF EXISTS leave_types ALTER COLUMN entitlement TYPE numeric(8,3);
        '''})
        (root / new_file).write_text("DROP TABLE leave_types;")  # Git, not worktree bytes
        assert guard.check_range(root, base, head, ["db"], "postgres") == ([], 1)
        subprocess.check_call(["git", "-C", str(root), "restore", new_file])
        edited = commit(**{"db/001_initial.sql": "-- contract: released\nCREATE TABLE leave_types (entitlement smallint);"})
        errors, count = guard.check_range(root, base, edited, ["db"], "postgres")
        assert count == 1 and len(errors) == 1
        assert "merged migration was modified" in errors[0]


    def test_does_not_borrow_history_from_another_directory_or_dialect(self):
        root, commit = self.repo()
        base = commit(**{
            "db/sub/001_initial.sql": "CREATE TABLE t (qty smallint);",
            "db/002_initial.mysql.sql": "CREATE TABLE t (qty smallint);",
        })
        head = commit(**{"db/003_new.sql": "ALTER TABLE t ALTER COLUMN qty TYPE integer;"})
        errors, count = guard.check_range(root, base, head, ["db"], "postgres", dialect_from_suffix=True)
        assert count == 1 and len(errors) == 1 and "narrowing cannot be excluded" in errors[0]


    def test_conditional_declarations_do_not_overwrite_existing_type(self):
        root, commit = self.repo()
        base = commit(**{"db/001_initial.sql": "CREATE TABLE t (qty bigint);"})
        head = commit(**{
            "db/002_noop.sql": "CREATE TABLE IF NOT EXISTS t (qty smallint); ALTER TABLE t ADD COLUMN IF NOT EXISTS qty smallint;",
            "db/003_new.sql": "ALTER TABLE t ALTER COLUMN qty TYPE integer;",
        })
        errors, count = guard.check_range(root, base, head, ["db"], "postgres")
        assert count == 2 and len(errors) == 1 and "db/003_new.sql:1: column type change" in errors[0]
