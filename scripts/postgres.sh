#!/usr/bin/env bash
# Private project cluster. No TCP listener and no connection to system databases.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
runtime="${BILLING_PG_DIR:-.local}"
case "$runtime" in .local|runtime.nosync) ;; *) exit 2 ;; esac
export PGDATA="$PWD/$runtime/pgdata"
socket="$PWD/$runtime/socket"
bin="$(pg_config --bindir)"
mkdir -p "$socket"
case "${1:-start}" in
  start)
    if [[ ! -f "$PGDATA/PG_VERSION" ]]; then
      "$bin/initdb" -D "$PGDATA" -U sandbox --auth-local=trust --auth-host=reject --encoding=UTF8 --locale=C > "$runtime/initdb.log"
      cat >> "$PGDATA/postgresql.conf" <<'CONF'
listen_addresses = ''
port = 55463
timezone = 'UTC'
CONF
    fi
    if ! "$bin/pg_ctl" -D "$PGDATA" status >/dev/null; then
      "$bin/pg_ctl" -D "$PGDATA" -l "$PWD/$runtime/postgres.log" -o "-k '$socket'" -w start
    fi ;;
  stop) "$bin/pg_ctl" -D "$PGDATA" -m fast -w stop ;;
  *) exit 2 ;;
esac
