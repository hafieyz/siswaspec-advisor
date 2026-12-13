#!/usr/bin/env bash
# Run the advisor's SQL against a throwaway local Postgres, never a real one.
#
#   dev/test-pg.sh
#
# Needs Postgres 14+ binaries (initdb, pg_ctl, psql) on PATH or in
# /usr/lib/postgresql/*/bin. Builds a fresh database in a temp folder, loads
# every migration (the newest twice, to prove it is idempotent), runs
# tests/test_postgres_limits.py with ADVISOR_TEST_DSN (the advisor role) set, then deletes it.
set -euo pipefail
cd "$(dirname "$0")/.."

PGBIN=$(dirname "$(command -v initdb 2>/dev/null || ls -d /usr/lib/postgresql/*/bin/initdb | tail -1)")
TMP=$(mktemp -d)
PORT=${PGPORT_TEST:-54330}
AS=()
if [ "$(id -u)" = 0 ]; then AS=(runuser -u nobody --); chmod 777 "$TMP"; fi

cleanup() { "${AS[@]}" "$PGBIN/pg_ctl" -D "$TMP/data" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$TMP"; }
trap cleanup EXIT

"${AS[@]}" "$PGBIN/initdb" -D "$TMP/data" -U siswaspec --auth=trust -E UTF8 --no-locale >/dev/null
"${AS[@]}" "$PGBIN/pg_ctl" -D "$TMP/data" -o "-p $PORT -k $TMP -c listen_addresses=''" -l "$TMP/log" -w start >/dev/null

OWNER="postgresql://siswaspec@/postgres?host=$TMP&port=$PORT"
for m in migrations/*.sql; do
  echo "migration: $m"
  "$PGBIN/psql" "$OWNER" -q -v ON_ERROR_STOP=1 -v advisor_password=x -f "$m" >/dev/null
done
last=$(ls migrations/*.sql | tail -1)
echo "migration again (idempotent): $last"
"$PGBIN/psql" "$OWNER" -q -v ON_ERROR_STOP=1 -v advisor_password=x -f "$last" >/dev/null

# Connect as the advisor's own role, so the grants are tested too.
ADVISOR_TEST_OWNER_DSN="$OWNER" \
  ADVISOR_TEST_DSN="postgresql://siswaspec_advisor@/postgres?host=$TMP&port=$PORT" \
  python -m pytest -q tests/test_postgres_limits.py -rs
