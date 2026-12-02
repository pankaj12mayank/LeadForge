#!/usr/bin/env bash
# Idempotent VPS setup for LeadForge (Ubuntu). No Docker.
set -euo pipefail

DOMAIN="${DOMAIN:-leadforge.example.com}"
APP_DIR="/opt/leadforge"
APP_USER="${APP_USER:-leadforge}"
PYTHON="${PYTHON:-python3}"

echo "[setup] installing system packages..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y postgresql postgresql-contrib python3-venv python3-pip caddy curl git

echo "[setup] creating database and user..."
DB_NAME="${DB_NAME:-leadforge}"
DB_USER="${DB_USER:-leadforge}"
DB_PASSWORD="$(openssl rand -hex 24)"
if sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'" | grep -q 1; then
  # Re-running setup rotates the role to the password written into .env below.
  # Without this the app would keep using a credential the role no longer has.
  sudo -u postgres psql -c "ALTER ROLE \"$DB_USER\" WITH LOGIN PASSWORD '$DB_PASSWORD';"
else
  sudo -u postgres psql -c "CREATE ROLE \"$DB_USER\" WITH LOGIN PASSWORD '$DB_PASSWORD';"
fi
sudo -u postgres createdb -O "$DB_USER" "$DB_NAME" 2>/dev/null || true

echo "[setup] creating unprivileged service user..."
id -u "$APP_USER" >/dev/null 2>&1 || \
  useradd --system --user-group --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"

echo "[setup] creating app directory and venv..."
mkdir -p "$APP_DIR"
if [ ! -d "$APP_DIR/venv" ]; then
  python3 -m venv "$APP_DIR/venv"
fi
"$APP_DIR/venv/bin/pip" install --upgrade pip
"$APP_DIR/venv/bin/pip" install -r "$APP_DIR/requirements.txt"

echo "[setup] writing .env..."
SECRET_KEY="$(openssl rand -hex 32)"
cat > "$APP_DIR/.env" <<EOF
APP_NAME=LeadForge
APP_ENV=prod
SECRET_KEY=$SECRET_KEY
BASE_URL=https://$DOMAIN
PORT=8000
LOG_LEVEL=INFO
LOG_FORMAT=json
DATABASE_URL=postgresql+psycopg2://$DB_USER:$DB_PASSWORD@localhost:5432/$DB_NAME
DB_POOL_SIZE=5
LLM_PROVIDER=none
LLM_TIMEOUT=60
LLM_MAX_RETRIES=3
TRIAL_CREDITS=25
TRIAL_DAYS=14
RATE_LIMIT_JOBS_PER_HOUR=20
KEY_MODE=platform
DATA_REGION=us-east
LAUNCH_REGIONS=
DPA_SIGNED=false
DPIA_SIGNED=false
SUBPROCESSORS_URL=https://$DOMAIN/legal/subprocessors
PRIVACY_EMAIL=privacy@$DOMAIN
DSAR_SLA_DAYS=30
SECRET_KEY_PREVIOUS=
SECURITY_HEADERS_ENABLED=true
PII_LOG_REDACTION=true
LF_DISABLE_EMBEDDED_WORKER=1
METRICS_TOKEN=
READYZ_REQUIRE_MIGRATIONS=true
ALEMBIC_HEAD=m6n7o8p9q0r1
STALE_JOB_MINUTES=15
ALERT_COST_PER_LEAD_USD=0.12
RESTORE_TEST_DB_URL=
EOF
echo "DATABASE_USER=$DB_USER" >> "$APP_DIR/.env.db"
echo "DATABASE_PASSWORD=$DB_PASSWORD" >> "$APP_DIR/.env.db"
echo "DATABASE_NAME=$DB_NAME" >> "$APP_DIR/.env.db"
chmod 600 "$APP_DIR/.env" "$APP_DIR/.env.db"
chown -R "$APP_USER":"$APP_USER" "$APP_DIR"

echo "[setup] migrations + seed..."
cd "$APP_DIR"
"$APP_DIR/venv/bin/alembic" upgrade head
"$APP_DIR/venv/bin/python" -m scripts.seed

echo "[setup] systemd units..."
cat > /etc/systemd/system/leadforge-web.service <<UNIT
[Unit]
Description=LeadForge web
After=network.target postgresql.service

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/.env
ExecStart=$APP_DIR/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
Restart=always
User=$APP_USER
Group=$APP_USER
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ReadWritePaths=$APP_DIR

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/leadforge-worker.service <<UNIT
[Unit]
Description=LeadForge worker
After=network.target postgresql.service

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/.env
ExecStart=$APP_DIR/venv/bin/python -m app.worker
Restart=always
User=$APP_USER
Group=$APP_USER
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ReadWritePaths=$APP_DIR

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now leadforge-web leadforge-worker

echo "[setup] Caddy reverse proxy + HTTPS..."
cat > /etc/caddy/Caddyfile <<CF
$DOMAIN {
    reverse_proxy localhost:8000
}
CF
systemctl enable --now caddy

echo "[setup] daily pg_dump backup as non-root (7-day retention)..."
install -d -o "$APP_USER" -g "$APP_USER" -m 700 /var/backups/leadforge
printf 'localhost:5432:%s:%s:%s\n' "$DB_NAME" "$DB_USER" "$DB_PASSWORD" > "$APP_DIR/.pgpass"
chown "$APP_USER":"$APP_USER" "$APP_DIR/.pgpass"
chmod 600 "$APP_DIR/.pgpass"
cat > /etc/cron.d/leadforge-backup <<CRON
0 2 * * * $APP_USER cd $APP_DIR && PGPASSFILE=$APP_DIR/.pgpass pg_dump -h localhost -U $DB_USER -d $DB_NAME | gzip > /var/backups/leadforge/\$(date +\%F).sql.gz && find /var/backups/leadforge -mtime +7 -delete
CRON
chmod 600 /etc/cron.d/leadforge-backup
service cron reload 2>/dev/null || true

echo "[setup] done. Web: https://$DOMAIN  Worker: systemd leadforge-worker  Backups: $APP_USER cron"
