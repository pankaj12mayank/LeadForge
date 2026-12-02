#!/usr/bin/env bash
# Idempotent, recoverable update: backup -> pull -> install -> migrate -> restart -> health check.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/leadforge}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/readyz}"
LEADFORGE_WORKER_SERVICE="${LEADFORGE_WORKER_SERVICE:-leadforge-worker}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/leadforge}"
cd "$APP_DIR"

# Load the app config so this script also works from a plain sudo shell, where
# DATABASE_URL is not exported. `set -u` would otherwise abort before backup.
if [ ! -f "$APP_DIR/.env" ]; then
  echo "Missing $APP_DIR/.env (run scripts/setup_vps.sh first)." >&2
  exit 2
fi
set -a
# shellcheck disable=SC1091
source "$APP_DIR/.env"
set +a

# libpq tools reject SQLAlchemy's `+psycopg2` scheme suffix.
PG_URL="${DATABASE_URL/postgresql+psycopg2:/postgresql:}"
export PGPASSFILE="${PGPASSFILE:-$APP_DIR/.pgpass}"

mkdir -p "$BACKUP_DIR"
STAMP="$(date +%Y%m%d-%H%M%S)"

# Never use a password on the command line; credentials come from ~/.pgpass.
echo "Creating pre-deploy database backup..."
pg_dump --format=custom --file="$BACKUP_DIR/pre-deploy-$STAMP.dump" "$PG_URL"

# Record current migration so a failed deploy can be rolled back deterministically.
CURRENT_REVISION="$("$APP_DIR/venv/bin/alembic" current | awk '/^[^ ]+ \(head\)/{print $1; exit} /^[^ ]+$/{print $1; exit}')"
echo "$CURRENT_REVISION" > "$BACKUP_DIR/revision-$STAMP.txt"

git pull --ff-only
"$APP_DIR/venv/bin/pip" install -r requirements.txt
"$APP_DIR/venv/bin/alembic" upgrade head
"$APP_DIR/venv/bin/python" -m scripts.seed

restart_service() {
  systemctl restart leadforge-web
  if [ -n "${LEADFORGE_WORKER_SERVICE:-}" ]; then
    systemctl restart "$LEADFORGE_WORKER_SERVICE"
  fi
}
restart_service

# Health gate: do not declare success unless the app answers.
for attempt in $(seq 1 12); do
  if curl --fail --silent --show-error "$HEALTH_URL" >/dev/null; then
    echo "update complete and healthy"
    exit 0
  fi
  sleep 5
done

echo "Health check failed after update — restoring previous revision and backup." >&2
"$APP_DIR/venv/bin/alembic" downgrade "$CURRENT_REVISION"
pg_restore --clean --if-exists --dbname="$PG_URL" "$BACKUP_DIR/pre-deploy-$STAMP.dump"
restart_service
exit 1
