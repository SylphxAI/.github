#!/usr/bin/env bash
# Disposable loopback-only server; never use an existing cluster or service.
set -euo pipefail
state="$RUNNER_TEMP/rust-ci-postgres"
if [[ "$1" == stop ]]; then
  if [[ -s "$state/data/postmaster.pid" ]]; then
    "$(cat "$state/bin")/pg_ctl" -D "$state/data" -m immediate -w stop
  fi
  exit 0
fi
bin=$(pg_config --bindir || true)
if [[ ! -x "$bin/initdb" ]]; then
  sudo apt-get update -qq
  sudo apt-get install -y -qq --no-install-recommends postgresql postgresql-contrib
  bin=$(pg_config --bindir)
fi
mkdir -m 700 "$state"
printf '%s\n' "$bin" > "$state/bin"
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
password=$(openssl rand -hex 24)
echo "::add-mask::$password"
"$bin/initdb" -D "$state/data" -U fixture --auth=scram-sha-256 --pwfile=<(echo "$password") --no-locale -E UTF8
"$bin/pg_ctl" -D "$state/data" -l "$state/log" -w start \
  -o "-h 127.0.0.1 -p $port -c unix_socket_directories= -c max_connections=1000 -c max_locks_per_transaction=256 -c shared_preload_libraries=pg_stat_statements -c pg_stat_statements.track=none -c pg_stat_statements.max=100000 -c jit=off"

# Keep DATABASE_URL for migrations and existing callers. RLS tests opt in by
# granting fixture_app the needed privileges and using TEST_APP_DATABASE_URL
# for application queries. Keep table ownership with the migration role.
app_password=$(openssl rand -hex 24)
echo "::add-mask::$app_password"
PGPASSWORD="$password" "$bin/psql" -Xw -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$port" -U fixture -d postgres <<SQL
CREATE ROLE fixture_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$app_password';
SQL
{
  printf 'DATABASE_URL=postgresql://fixture:%s@127.0.0.1:%s/postgres\n' "$password" "$port"
  printf 'TEST_APP_DATABASE_URL=postgresql://fixture_app:%s@127.0.0.1:%s/postgres\n' "$app_password" "$port"
} >> "$GITHUB_ENV"
