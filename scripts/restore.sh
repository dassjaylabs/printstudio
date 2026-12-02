#!/usr/bin/env bash
# Restore a backup made by backup.sh. REPLACES the current database (and files if present).
#   ./scripts/restore.sh backups/20261201-120000
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=${1:?usage: restore.sh backups/<timestamp>}
read -r -p "This replaces the current database with $DIR. Type 'restore' to continue: " ok
[[ "$ok" == "restore" ]] || { echo "Aborted."; exit 1; }
docker compose stop app runner
docker compose exec -T db pg_restore -U printstudio -d printstudio --clean --if-exists < "$DIR/db.dump"
[[ -f "$DIR/jobs.tar.gz" ]] && tar -xzf "$DIR/jobs.tar.gz" -C data
docker compose start app runner
echo "✅ Restored from $DIR"
