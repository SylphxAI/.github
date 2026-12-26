"""Exercise the same disposable PostgreSQL fixture used by rust-ci partitions."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from urllib.parse import urlsplit


SCRIPT = Path(__file__).resolve().parents[1] / '.github/actions/rust-ci/postgres.sh'


class RustCiPostgres(unittest.TestCase):
    def test_application_login_enforces_row_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            exports = Path(temp) / 'github_env'
            env = dict(os.environ, RUNNER_TEMP=temp, GITHUB_ENV=str(exports))
            command = ['bash', str(SCRIPT)]
            # initdb rejects root, including inside development containers.
            if os.geteuid() == 0:
                import shutil
                shutil.chown(temp, user='postgres')
                command = ['runuser', '-u', 'postgres', '--', *command]

            def fixture(action):
                subprocess.run([*command, action], env=env, check=True,
                               stdout=subprocess.DEVNULL)

            try:
                fixture('start')
                urls = dict(line.split('=', 1) for line in exports.read_text().splitlines())
                psql = Path((Path(temp) / 'rust-ci-postgres/bin').read_text().strip()) / 'psql'

                def query(key, sql):
                    url = urlsplit(urls[key])
                    return subprocess.check_output(
                        [psql, '-XwqAt', '-v', 'ON_ERROR_STOP=1'], input=sql, text=True,
                        env=dict(env, PGDATABASE=url.path[1:], PGHOST=url.hostname,
                                 PGPORT=str(url.port), PGUSER=url.username, PGPASSWORD=url.password),
                    ).strip()

                flags = 'SELECT current_user, rolsuper, rolbypassrls, rolinherit, rolcreatedb FROM pg_roles WHERE rolname = current_user;'
                self.assertEqual(query('DATABASE_URL', flags), 'fixture|t|t|t|t')
                self.assertEqual(query('TEST_APP_DATABASE_URL', flags), 'fixture_app|f|f|f|f')
                self.assertEqual(query('TEST_XT_DATABASE_URL', flags), 'fixture_xt|f|f|f|f')
                self.assertEqual(query('TEST_MIGRATOR_DATABASE_URL', flags), 'fixture_migrator|f|f|f|t')
                overlap = (
                    "SELECT pg_has_role('fixture_app', 'fixture_xt', 'MEMBER'), "
                    "pg_has_role('fixture_xt', 'fixture_app', 'MEMBER'), "
                    "pg_has_role('fixture_app', 'fixture_migrator', 'MEMBER'), "
                    "pg_has_role('fixture_xt', 'fixture_migrator', 'MEMBER');"
                )
                self.assertEqual(query('DATABASE_URL', overlap), 'f|f|f|f')
                count = 'SELECT count(*) FROM accounts;'
                query('DATABASE_URL', '''
                    CREATE TABLE accounts (id int);
                    INSERT INTO accounts VALUES (1), (2);
                    ALTER TABLE accounts ENABLE ROW LEVEL SECURITY;
                    CREATE POLICY visible ON accounts USING (id = 1);
                    GRANT SELECT ON accounts TO fixture_app;
                ''')
                self.assertEqual(query('DATABASE_URL', count), '2')
                self.assertEqual(query('TEST_APP_DATABASE_URL', count), '1')
                with self.assertRaises(subprocess.CalledProcessError):
                    query('TEST_XT_DATABASE_URL', count)
            finally:
                fixture('stop')

    def test_strict_mode_withholds_superuser_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            exports = Path(temp) / 'github_env'
            env = dict(os.environ, RUNNER_TEMP=temp, GITHUB_ENV=str(exports), RLS_STRICT_ROLES='1')
            command = ['bash', str(SCRIPT)]
            if os.geteuid() == 0:
                import shutil
                shutil.chown(temp, user='postgres')
                command = ['runuser', '-u', 'postgres', '--', *command]
            try:
                subprocess.run([*command, 'start'], env=env, check=True, stdout=subprocess.DEVNULL)
                urls = dict(line.split('=', 1) for line in exports.read_text().splitlines())
                self.assertNotIn('DATABASE_URL', urls)
                self.assertEqual(
                    set(urls),
                    {'TEST_APP_DATABASE_URL', 'TEST_XT_DATABASE_URL', 'TEST_MIGRATOR_DATABASE_URL'},
                )
                psql = Path((Path(temp) / 'rust-ci-postgres/bin').read_text().strip()) / 'psql'

                def query(key, sql):
                    url = urlsplit(urls[key])
                    return subprocess.check_output(
                        [psql, '-XwqAt', '-v', 'ON_ERROR_STOP=1'], input=sql, text=True,
                        env=dict(env, PGDATABASE=url.path[1:], PGHOST=url.hostname,
                                 PGPORT=str(url.port), PGUSER=url.username, PGPASSWORD=url.password),
                    ).strip()

                self.assertEqual(int(query('TEST_APP_DATABASE_URL', 'SHOW server_version_num')) // 10000, 18)
                # Real DDL + FORCE RLS executed strictly as NOSUPERUSER NOBYPASSRLS fixture_migrator.
                query('TEST_MIGRATOR_DATABASE_URL', '''
                    CREATE TABLE items (tenant text NOT NULL, val int NOT NULL);
                    INSERT INTO items VALUES ('t1', 10), ('t2', 20);
                    ALTER TABLE items ENABLE ROW LEVEL SECURITY;
                    ALTER TABLE items FORCE ROW LEVEL SECURITY;
                    CREATE POLICY app_iso ON items FOR SELECT TO fixture_app
                        USING (tenant = current_setting('app.tenant', true));
                    CREATE POLICY xt_iso ON items FOR SELECT TO fixture_xt
                        USING (false);
                    GRANT SELECT ON items TO fixture_app, fixture_xt;
                ''')
                self.assertEqual(
                    query('TEST_APP_DATABASE_URL', "SET app.tenant = 't1'; SELECT count(*) FROM items;"),
                    '1',
                )
                self.assertEqual(query('TEST_XT_DATABASE_URL', 'SELECT count(*) FROM items;'), '0')
                with self.assertRaises(subprocess.CalledProcessError):
                    query('TEST_APP_DATABASE_URL', 'CREATE TABLE forbidden_ddl (id int);')
            finally:
                subprocess.run([*command, 'stop'], env=env, check=True, stdout=subprocess.DEVNULL)
            self.assertFalse((Path(temp) / 'rust-ci-postgres').exists())
