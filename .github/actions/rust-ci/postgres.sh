#!/usr/bin/env bash
# Disposable loopback-only server; never use an existing cluster or service.
set -euo pipefail
state="$RUNNER_TEMP/rust-ci-postgres"
if [[ "$1" == stop ]]; then
  if [[ -s "$state/data/postmaster.pid" ]]; then
    "$(cat "$state/bin")/pg_ctl" -D "$state/data" -m immediate -w stop
  fi
  rm -rf "$state"
  exit 0
fi
# Gate 3 requires 18 even when pg_config and the apt metapackages track a newer major.
if [[ "${RLS_STRICT_ROLES:-0}" == 1 ]]; then
  bin=/usr/lib/postgresql/18/bin
  if [[ ! -x "$bin/initdb" || ! -x "$bin/psql" ]]; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq --no-install-recommends postgresql-18 postgresql-client-18
  fi
else
  bin=$(pg_config --bindir || true)
  if [[ ! -x "$bin/initdb" ]]; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq --no-install-recommends postgresql postgresql-contrib
    bin=$(pg_config --bindir)
  fi
fi
mkdir -m 700 "$state"
printf '%s\n' "$bin" > "$state/bin"
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
password=$(openssl rand -hex 24)
echo "::add-mask::$password"
"$bin/initdb" -D "$state/data" -U fixture --auth=scram-sha-256 --pwfile=<(echo "$password") --no-locale -E UTF8
"$bin/pg_ctl" -D "$state/data" -l "$state/log" -w start \
  -o "-h 127.0.0.1 -p $port -c unix_socket_directories= -c max_connections=1000 -c max_locks_per_transaction=256 -c shared_preload_libraries=pg_stat_statements -c pg_stat_statements.track=none -c pg_stat_statements.max=100000 -c jit=off"

if [[ "${RLS_STRICT_ROLES:-0}" == 1 ]]; then
  version=$(PGPASSWORD="$password" "$bin/psql" -XwAt -h 127.0.0.1 -p "$port" -U fixture -d postgres -c 'SHOW server_version_num')
  echo "PostgreSQL fixture server_version_num=$version"
  if [[ ! $version =~ ^18[0-9]{4}$ ]]; then
    echo 'Expected PostgreSQL 18' >&2
    exit 1
  fi
fi

# Strictly separate NOSUPERUSER NOBYPASSRLS roles (zero cross-membership) so
# RLS/tenant contracts cannot cheat via combined app+xt or superuser logins.
# Keep DATABASE_URL for legacy callers unless RLS_STRICT_ROLES=1, which
# withholds superuser credentials from $GITHUB_ENV completely.
app_password=$(openssl rand -hex 24)
xt_password=$(openssl rand -hex 24)
migrator_password=$(openssl rand -hex 24)
echo "::add-mask::$app_password"
echo "::add-mask::$xt_password"
echo "::add-mask::$migrator_password"
PGPASSWORD="$password" "$bin/psql" -Xw -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$port" -U fixture -d postgres <<SQL
CREATE ROLE fixture_app LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS PASSWORD '$app_password';
CREATE ROLE fixture_xt LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS PASSWORD '$xt_password';
CREATE ROLE fixture_migrator LOGIN CREATEDB NOINHERIT NOSUPERUSER NOBYPASSRLS PASSWORD '$migrator_password';
GRANT CONNECT, CREATE ON DATABASE postgres TO fixture_migrator;
GRANT USAGE, CREATE ON SCHEMA public TO fixture_migrator;
GRANT USAGE ON SCHEMA public TO fixture_app, fixture_xt;
SQL
{
  if [[ "${RLS_STRICT_ROLES:-0}" != "1" ]]; then
    printf 'DATABASE_URL=postgresql://fixture:%s@127.0.0.1:%s/postgres\n' "$password" "$port"
  fi
  printf 'TEST_APP_DATABASE_URL=postgresql://fixture_app:%s@127.0.0.1:%s/postgres\n' "$app_password" "$port"
  printf 'TEST_XT_DATABASE_URL=postgresql://fixture_xt:%s@127.0.0.1:%s/postgres\n' "$xt_password" "$port"
  printf 'TEST_MIGRATOR_DATABASE_URL=postgresql://fixture_migrator:%s@127.0.0.1:%s/postgres\n' "$migrator_password" "$port"
} >> "$GITHUB_ENV"
