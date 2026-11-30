#!/usr/bin/env bash
# Restore the latest backup into a scratch DB and verify it is queryable.
# Never touches the production database. Requires RESTORE_TEST_DB_URL.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/leadforge}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/leadforge}"
cd "$APP_DIR"
set -a
# shellcheck disable=SC1091
source "$APP_DIR/.env"
set +a

: "${RESTORE_TEST_DB_URL:?Set RESTORE_TEST_DB_URL to a disposable Postgres URL}"
LATEST="$(ls -1t "$BACKUP_DIR"/*.dump 2>/dev/null | head -n 1 || true)"
if [ -z "$LATEST" ]; then
  echo "No .dump backup found in $BACKUP_DIR" >&2
  exit 2
fi

echo "Restoring $LATEST into scratch database..."
pg_restore --clean --if-exists --no-owner --dbname="$RESTORE_TEST_DB_URL" "$LATEST"

"$APP_DIR/venv/bin/python" - "$RESTORE_TEST_DB_URL" <<'PY'
import sys
from sqlalchemy import create_engine, text

url = sys.argv[1]
engine = create_engine(url)
with engine.connect() as conn:
    conn.execute(text("SELECT 1"))
    tables = {
        row[0]
        for row in conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname='public'")
        )
    }
    required = {"organizations", "users", "jobs", "leads", "alembic_version"}
    missing = required - tables
    if missing:
        raise SystemExit(f"restore drill failed: missing tables {sorted(missing)}")
    revision = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    print(f"RESTORE DRILL OK (revision={revision})")
PY
