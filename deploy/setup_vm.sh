#!/usr/bin/env bash
# CRIXONE — one-time setup of a fresh Debian/Ubuntu VM. Safe to re-run.
#
#   git clone https://github.com/Rajeshyadav7981/creckstars.git ~/creckstars
#   cd ~/creckstars && bash deploy/setup_vm.sh
#
# Override defaults with env vars: API_DOMAIN, WEB_DOMAIN, WEB_ROOT, DB_NAME, DB_USER.
set -euo pipefail

API_DOMAIN="${API_DOMAIN:-crixone.in}"
WEB_DOMAIN="${WEB_DOMAIN:-app.${API_DOMAIN}}"
WEB_ROOT="${WEB_ROOT:-/var/www/crixone-web}"
DB_NAME="${DB_NAME:-creckstars}"
DB_USER="${DB_USER:-creckstars}"
PYTHON_VERSION="3.11"

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="$(id -un)"
ENV_FILE="${PROJECT_ROOT}/.env"

log() { echo; echo "== [setup] $*"; }
[ "$RUN_USER" != "root" ] || { echo "Run as your normal sudo user, not root."; exit 1; }
cd "$PROJECT_ROOT"

log "system packages"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  nginx postgresql postgresql-contrib redis-server certbot python3-certbot-nginx \
  git git-lfs curl ca-certificates build-essential libpq-dev

if [ "$(swapon --noheadings | wc -l)" -eq 0 ] && [ ! -f /swapfile ]; then
  log "adding 2G swap"
  sudo fallocate -l 2G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap -q /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

sudo systemctl enable --now postgresql redis-server nginx

log "python ${PYTHON_VERSION} virtualenv"
if [ ! -x "${PROJECT_ROOT}/venv/bin/python" ]; then
  command -v uv >/dev/null 2>&1 || curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
  uv venv --python "$PYTHON_VERSION" --seed "${PROJECT_ROOT}/venv"
fi
"${PROJECT_ROOT}/venv/bin/pip" install -q --upgrade pip
"${PROJECT_ROOT}/venv/bin/pip" install -q -r requirements.txt

log ".env"
if [ ! -f "$ENV_FILE" ]; then
  SECRET_KEY="$(openssl rand -hex 48)"
  DB_PASSWORD="$(openssl rand -hex 24)"
  sed -e "s|__SECRET_KEY__|${SECRET_KEY}|" \
      -e "s|__DB_PASSWORD__|${DB_PASSWORD}|" \
      -e "s|__API_DOMAIN__|${API_DOMAIN}|g" \
      -e "s|__WEB_DOMAIN__|${WEB_DOMAIN}|g" \
      deploy/env.production.example > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "created ${ENV_FILE} with a generated SECRET_KEY and DB_PASSWORD"
else
  echo "keeping existing ${ENV_FILE}"
fi
DB_PASSWORD="$(grep -E '^DB_PASSWORD=' "$ENV_FILE" | head -1 | cut -d= -f2-)"

log "postgres role, database, extensions"
PSQL="sudo -u postgres psql -v ON_ERROR_STOP=1 -q"
if [ -z "$($PSQL -d postgres -Atc "SELECT 1 FROM pg_roles WHERE rolname='${DB_USER}'")" ]; then
  $PSQL -d postgres -c "CREATE ROLE ${DB_USER} LOGIN PASSWORD '${DB_PASSWORD}'"
else
  $PSQL -d postgres -c "ALTER ROLE ${DB_USER} LOGIN PASSWORD '${DB_PASSWORD}'"
fi
if [ -z "$($PSQL -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname='${DB_NAME}'")" ]; then
  $PSQL -d postgres -c "CREATE DATABASE ${DB_NAME} OWNER ${DB_USER}"
fi
$PSQL -d "$DB_NAME" -c "CREATE EXTENSION IF NOT EXISTS pg_trgm" \
                    -c "CREATE EXTENSION IF NOT EXISTS cube" \
                    -c "CREATE EXTENSION IF NOT EXISTS earthdistance"

TABLES="$($PSQL -d "$DB_NAME" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname='public'")"
if [ "$TABLES" -eq 0 ]; then
  log "empty database: loading schema.sql"
  sudo -u postgres psql -v ON_ERROR_STOP=1 -q -d "$DB_NAME" < schema.sql >/dev/null
  $PSQL -d "$DB_NAME" -c "DO \$\$ DECLARE r RECORD; BEGIN
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname='public' LOOP
      EXECUTE format('ALTER TABLE public.%I OWNER TO ${DB_USER}', r.tablename); END LOOP;
    FOR r IN SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema='public' LOOP
      EXECUTE format('ALTER SEQUENCE public.%I OWNER TO ${DB_USER}', r.sequence_name); END LOOP;
  END \$\$;"
else
  echo "database already has ${TABLES} tables: schema.sql not loaded"
fi

log "migrations"
set -a; . "$ENV_FILE"; set +a
bash scripts/migrate.sh

mkdir -p "${PROJECT_ROOT}/uploads/profiles" "${PROJECT_ROOT}/uploads/posts" "${PROJECT_ROOT}/uploads/tournaments"

log "systemd service"
sudo tee /etc/systemd/system/creckstars.service >/dev/null <<UNIT
[Unit]
Description=CRIXONE API
After=network-online.target postgresql.service redis-server.service
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=${PROJECT_ROOT}
EnvironmentFile=${ENV_FILE}
Environment=PATH=${PROJECT_ROOT}/venv/bin:/usr/bin:/bin
ExecStartPre=${PROJECT_ROOT}/scripts/migrate.sh
ExecStart=${PROJECT_ROOT}/venv/bin/uvicorn src.app.api.fastapi_app:app --host 127.0.0.1 --port 7981 --workers 2
KillSignal=SIGTERM
TimeoutStopSec=45
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

sudo tee /etc/systemd/system/creckstars-backup.service >/dev/null <<UNIT
[Unit]
Description=CRIXONE nightly backup
After=network-online.target postgresql.service

[Service]
Type=oneshot
User=${RUN_USER}
WorkingDirectory=${PROJECT_ROOT}
EnvironmentFile=${ENV_FILE}
ExecStart=${PROJECT_ROOT}/scripts/backup.sh
UNIT
sudo cp scripts/creckstars-backup.timer /etc/systemd/system/creckstars-backup.timer

sudo systemctl daemon-reload
sudo systemctl enable --now creckstars-backup.timer
sudo systemctl enable creckstars
sudo systemctl restart creckstars

log "nginx site"
sudo mkdir -p "$WEB_ROOT"
sudo chown -R "${RUN_USER}:www-data" "$WEB_ROOT"
if [ ! -f "${WEB_ROOT}/index.html" ]; then
  echo '<!doctype html><title>CRIXONE</title><p>Web app not deployed yet.</p>' > "${WEB_ROOT}/index.html"
fi
if [ ! -f /etc/nginx/sites-available/crixone ] || ! grep -q "managed by Certbot" /etc/nginx/sites-available/crixone; then
  sed -e "s|__API_DOMAIN__|${API_DOMAIN}|g" \
      -e "s|__WEB_DOMAIN__|${WEB_DOMAIN}|g" \
      -e "s|__WEB_ROOT__|${WEB_ROOT}|g" \
      deploy/nginx/crixone.conf | sudo tee /etc/nginx/sites-available/crixone >/dev/null
else
  echo "nginx site already has certbot TLS config: left unchanged"
fi
sudo ln -sf /etc/nginx/sites-available/crixone /etc/nginx/sites-enabled/crixone
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx

if command -v iptables >/dev/null 2>&1 && sudo iptables -S INPUT | grep -q -- "-j REJECT"; then
  log "opening ports 80/443 in the VM firewall"
  for port in 80 443; do
    sudo iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null \
      || sudo iptables -I INPUT 1 -p tcp --dport "$port" -j ACCEPT
  done
  if command -v netfilter-persistent >/dev/null 2>&1; then
    sudo netfilter-persistent save >/dev/null
  fi
fi

log "health check"
for _ in $(seq 1 15); do
  if curl -fsS http://127.0.0.1:7981/health >/dev/null 2>&1; then
    echo "API healthy on 127.0.0.1:7981"
    curl -fsS -o /dev/null -H "Host: ${API_DOMAIN}" http://127.0.0.1/health && echo "nginx proxy OK"
    echo
    echo "Next: point DNS for ${API_DOMAIN} and ${WEB_DOMAIN} at this VM, then run:"
    echo "  sudo certbot --nginx --redirect -d ${API_DOMAIN} -d ${WEB_DOMAIN}"
    exit 0
  fi
  sleep 2
done
echo "API did not become healthy. Check: sudo journalctl -u creckstars -n 80 --no-pager"
exit 1
