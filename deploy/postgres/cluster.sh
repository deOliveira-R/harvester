#!/usr/bin/env bash
# A Postgres cluster for one enclave, run as an ordinary user (no root, no containers).
#
#   deploy/postgres/cluster.sh init  <dir> [database]   initdb, Unix socket only, then enclave.sql
#   deploy/postgres/cluster.sh start <dir>
#   deploy/postgres/cluster.sh stop  <dir>
#   deploy/postgres/cluster.sh status <dir>
#
# <dir> holds data/ (the cluster), run/ (the socket) and log. Connect with
#   host=<dir>/run dbname=<database> user=harvester
# Authentication is peer: only the OS user that ran init can connect, as any of the
# roles postgres, harvester or grimoire (pg_ident map "enclave"). With separate
# service users, edit pg_ident.conf to map each user to its own role.
#
# Binaries: $PG_BIN, else the ones bundled in the pgserver wheel (pip install pgserver).
set -euo pipefail

cmd=${1:?usage: cluster.sh init|start|stop|status <dir> [database]}
root=$(realpath -m "${2:?cluster directory required}")
database=${3:-enclave}
here=$(cd "$(dirname "$0")" && pwd)

if [[ -z "${PG_BIN:-}" ]]; then
    PG_BIN=$(python -c 'import os, pgserver; print(os.path.join(os.path.dirname(pgserver.__file__), "pginstall", "bin"))')
fi

case "$cmd" in
init)
    if [[ -e "$root/data/PG_VERSION" ]]; then
        echo "Cluster already initialised in $root/data" >&2
        exit 1
    fi
    mkdir -p "$root/run"
    chmod 700 "$root" "$root/run"
    "$PG_BIN/initdb" -D "$root/data" -U postgres --encoding=UTF8 --no-locale \
        --auth-local=peer --auth-host=reject >/dev/null
    me=$(id -un)
    cat >> "$root/data/postgresql.conf" <<EOF

# Enclave cluster (deploy/postgres/cluster.sh): Unix socket only.
listen_addresses = ''
unix_socket_directories = '$root/run'
EOF
    cat > "$root/data/pg_hba.conf" <<EOF
local all all peer map=enclave
EOF
    cat >> "$root/data/pg_ident.conf" <<EOF
enclave $me postgres
enclave $me harvester
enclave $me grimoire
EOF
    "$PG_BIN/pg_ctl" -D "$root/data" -l "$root/log" -w start >/dev/null
    "$PG_BIN/psql" -h "$root/run" -U postgres -d postgres -v ON_ERROR_STOP=1 -qc "CREATE DATABASE $database"
    "$PG_BIN/psql" -h "$root/run" -U postgres -d "$database" -v ON_ERROR_STOP=1 -q -f "$here/enclave.sql"
    echo "Initialised $database in $root (socket $root/run)"
    ;;
start)
    "$PG_BIN/pg_ctl" -D "$root/data" -l "$root/log" -w start
    ;;
stop)
    "$PG_BIN/pg_ctl" -D "$root/data" -m fast -w stop
    ;;
status)
    "$PG_BIN/pg_ctl" -D "$root/data" status
    ;;
*)
    echo "unknown command: $cmd" >&2
    exit 2
    ;;
esac
