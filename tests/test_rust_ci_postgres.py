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

                flags = 'SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user;'
                self.assertEqual(query('DATABASE_URL', flags), 'fixture|t|t')
                self.assertEqual(query('TEST_APP_DATABASE_URL', flags), 'fixture_app|f|f')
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
            finally:
                fixture('stop')
