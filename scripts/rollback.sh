#!/usr/bin/env bash
# Safe schema rollback. Never discards git work and never runs blind seed overwrite.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/leadforge}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/readyz}"
LEADFORGE_WORKER_SERVICE="${LEADFORGE_WORKER_SERVICE:-leadforge-worker}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/leadforge}"
TARGET_REVISION="${1:-}"
cd "$APP_DIR"

if [ -z "$TARGET_REVISION" ]; then
  echo "Usage: $0 <alembic-revision> [backup-file]" >&2
  "$APP_DIR/venv/bin/alembic" history
  exit 2
fi

BACKUP_FILE="${2:-}"
if [ -n "$BACKUP_FILE" ]; then
  if [ ! -f "$BACKUP_FILE" ]; then
    echo "Backup file not found: $BACKUP_FILE" >&2
    exit 2
  fi
  # Load the app config so this works from a plain sudo shell too, then hand
  # libpq a URL it understands (it rejects SQLAlchemy's `+psycopg2` suffix).
  if [ -f "$APP_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source "$APP_DIR/.env"
    set +a
  fi
  : "${DATABASE_URL:?DATABASE_URL is not set (missing $APP_DIR/.env?)}"
  PG_URL="${DATABASE_URL/postgresql+psycopg2:/postgresql:}"
  export PGPASSFILE="${PGPASSFILE:-$APP_DIR/.pgpass}"
  pg_restore --clean --if-exists --dbname="$PG_URL" "$BACKUP_FILE"
fi

# Roll the schema back explicitly. No `git reset --hard`, no data destruction.
"$APP_DIR/venv/bin/alembic" downgrade "$TARGET_REVISION"

systemctl restart leadforge-web
if [ -n "${LEADFORGE_WORKER_SERVICE:-}" ]; then
  systemctl restart "$LEADFORGE_WORKER_SERVICE"
fi

for attempt in $(seq 1 12); do
  if curl --fail --silent --show-error "$HEALTH_URL" >/dev/null; then
    echo "rolled back to $TARGET_REVISION and healthy"
    exit 0
  fi
  sleep 5
done

echo "Rollback health check failed — manual intervention required." >&2
echo "Last backups in $BACKUP_DIR" >&2
exit 1
