# Deployment

## Render / Railway
- Push to git; the platform builds from `requirements.txt`.
- `Procfile` defines the web process and the dedicated worker
  (`web: uvicorn app.main:app ...`, `worker: python -m app.worker`).
- `render.yaml` defines one web service, one worker, and a managed
  `leadforge-db` Postgres. The web release command is
  `alembic upgrade head && python -m scripts.seed`.
- Set `ADMIN_EMAIL` and `ADMIN_PASSWORD` in the Render dashboard. Without them
  the seed step creates plans but no system-owner login.
- `SECRET_KEY` is shared through the `leadforge-shared` env-var group so both
  services derive the same encryption key (provider vault, webhook secrets).
- Set the remaining env vars in the dashboard (see `.env.example` and
  `docs/PRODUCTION_SETUP.md`). Verify `/healthz` and `/readyz` after deploy.

## VPS (Ubuntu)
```bash
sudo ./scripts/setup_vps.sh   # DOMAIN=your.domain
# creates DB, venv, installs deps, runs alembic + seed, systemd units, Caddy HTTPS, backups
./scripts/update.sh           # git pull, deps, migrate, seed, restart
./scripts/rollback.sh         # previous revision, migrate, restart
```
Services: `leadforge-web` (embedded worker disabled) and `leadforge-worker`
(dedicated queue runner). Web behind Caddy at `https://$DOMAIN`.

## Local dev
```bash
python scripts/dev_db.py            # embedded Postgres on 54320
cp .env.example .env                # set DATABASE_URL to dev_db URL
python -m alembic upgrade head
python -m scripts.seed
uvicorn app.main:app --reload       # worker starts automatically
```
