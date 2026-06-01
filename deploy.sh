#!/usr/bin/env bash
# Deploy Vote4Ohio Flask app to /var/www/html/ionic (vote4ohio.com DocumentRoot).
# Run from project root: ./deploy.sh
#
# First-time server setup (once):
#   sudo cp docs/vote4ohio.service /etc/systemd/system/
#   sudo cp docs/apache-proxy.conf /etc/apache2/conf-available/vote4ohio-flask.conf
#   sudo a2enconf vote4ohio-flask
#   sudo cp .env.example /var/www/html/ionic/.env   # then edit MYSQL_PASSWORD
#   sudo systemctl daemon-reload && sudo systemctl enable --now vote4ohio
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="/var/www/html/ionic"

echo "Deploying Vote4Ohio from $SRC to $DEST"

sudo mkdir -p "$DEST/data"
sudo rsync -av --delete \
  --exclude='.venv' \
  --exclude='venv' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='.git' \
  --exclude='.env' \
  --exclude='.vote4ohio.pid' \
  --exclude='vote4ohio.log' \
  --exclude='.gitignore' \
  "$SRC/" "$DEST/"

if [[ ! -f "$DEST/.env" ]]; then
  echo "Creating $DEST/.env from .env.example — edit MYSQL_PASSWORD before going live."
  sudo cp "$DEST/.env.example" "$DEST/.env"
fi
sudo chown www-data:www-data "$DEST/.env"
sudo chmod 640 "$DEST/.env"

echo "Installing Python dependencies in $DEST/.venv ..."
if sudo test -w "$DEST"; then
  sudo python3 -m venv "$DEST/.venv" 2>/dev/null || true
  sudo "$DEST/.venv/bin/pip" install -q --upgrade pip
  sudo "$DEST/.venv/bin/pip" install -q -r "$DEST/requirements.txt"
  sudo chown -R www-data:www-data "$DEST"
  sudo chmod 775 "$DEST/data"
else
  sudo python3 -m venv "$DEST/.venv" 2>/dev/null || true
  sudo "$DEST/.venv/bin/pip" install -q --upgrade pip
  sudo "$DEST/.venv/bin/pip" install -q -r "$DEST/requirements.txt"
  sudo chown -R www-data:www-data "$DEST"
  sudo chmod 775 "$DEST/data"
fi
if systemctl is-enabled --quiet vote4ohio 2>/dev/null; then
  echo "Starting/restarting vote4ohio service..."
  sudo systemctl restart vote4ohio
  sleep 2
  if systemctl is-active --quiet vote4ohio; then
    echo "vote4ohio service is running."
  else
    echo "vote4ohio failed to start. Check: sudo journalctl -u vote4ohio -n 30" >&2
    exit 1
  fi
else
  echo "vote4ohio not enabled yet. Run:"
  echo "  sudo systemctl enable --now vote4ohio"
fi

echo ""
echo "Deployed to $DEST"
echo "Gunicorn bind (default): 127.0.0.1:5322 — see docs/apache-proxy.conf for Apache ProxyPass."
