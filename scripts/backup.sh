#!/usr/bin/env bash
# Back up the database and order files to ./backups/<timestamp>/ (contains customer data; keep private).
#   ./scripts/backup.sh            # DB + files
#   ./scripts/backup.sh --db-only
set -euo pipefail
cd "$(dirname "$0")/.."
TS=$(date +%Y%m%d-%H%M%S); OUT=backups/$TS; mkdir -p "$OUT"
docker compose exec -T db pg_dump -U printstudio -Fc printstudio > "$OUT/db.dump"
if [[ "${1:-}" != "--db-only" ]]; then
  tar -czf "$OUT/jobs.tar.gz" -C data jobs
fi
ls -lh "$OUT"
echo "✅ Backup written to $OUT"
