#!/usr/bin/env bash
# FilamentDB installer for Ubuntu Server (24.04 or newer, no Docker).
# Run from the unpacked folder:  sudo bash install.sh
# Safe to re-run to update: it keeps the database, users and settings.
set -euo pipefail

APP_DIR=/opt/filamentdb
DATA_DIR=/var/lib/filamentdb
CONF_DIR=/etc/filamentdb
ENV_FILE=$CONF_DIR/filamentdb.env
SVC_USER=filamentdb
APP_PORT=8017            # internal port, only reachable from this machine

[[ $EUID -eq 0 ]] || { echo "Run with sudo:  sudo bash install.sh"; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"

ask() { local p="$1" d="${2:-}" v; read -rp "$p${d:+ [$d]}: " v; echo "${v:-$d}"; }

echo "== FilamentDB install =="
. /etc/os-release 2>/dev/null || true
if [[ "${ID:-}" != "ubuntu" ]]; then
  echo "This installer is written for Ubuntu Server; this looks like ${PRETTY_NAME:-an unknown system}."
  [[ $(ask "Continue anyway? (y/N)") == [yY]* ]] || exit 1
fi

# Answers are remembered in $CONF_DIR/install.conf for re-runs
[[ -f $CONF_DIR/install.conf ]] && . $CONF_DIR/install.conf
echo
echo "Hostname: the name people will type in their browser, e.g. filament.example.lan."
echo "Leave it blank to answer on any name or the server's IP address."
[[ -n "${HOSTNAME_FQDN:-}" ]] && echo "(Press Enter to keep '${HOSTNAME_FQDN}', or type - to clear it.)"
HOSTNAME_FQDN=$(ask "Hostname" "${HOSTNAME_FQDN:-}")
[[ "$HOSTNAME_FQDN" == "-" ]] && HOSTNAME_FQDN=""
HOSTNAME_FQDN="${HOSTNAME_FQDN,,}"
if [[ -n "$HOSTNAME_FQDN" && ! "$HOSTNAME_FQDN" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]]; then
  echo "'$HOSTNAME_FQDN' isn't a valid hostname"; exit 1
fi
WEB_PORT=$(ask "Web port" "${WEB_PORT:-80}")
[[ "$WEB_PORT" =~ ^[0-9]+$ ]] && (( WEB_PORT > 0 && WEB_PORT < 65536 )) || { echo "Bad port"; exit 1; }

echo "== Packages"
if ! apt-get update -qq; then
  echo "WARNING: apt-get update had errors (Ubuntu mirror busy?). Continuing with cached lists."
fi
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  python3 python3-venv nginx sqlite3 curl ca-certificates >/dev/null

echo "== Service user and folders"
id $SVC_USER &>/dev/null || useradd --system --home $DATA_DIR --shell /usr/sbin/nologin $SVC_USER
install -d -o $SVC_USER -g $SVC_USER -m 750 $DATA_DIR
install -d -m 750 $CONF_DIR
cat > $CONF_DIR/install.conf <<EOF
HOSTNAME_FQDN=$HOSTNAME_FQDN
WEB_PORT=$WEB_PORT
EOF

echo "== App files -> $APP_DIR"
install -d $APP_DIR
rm -rf $APP_DIR/app                       # drop files removed in this version
cp -r "$SRC/app" "$SRC/manage.py" "$SRC/requirements.txt" "$SRC/deploy" $APP_DIR/
[[ -d $APP_DIR/venv ]] || python3 -m venv $APP_DIR/venv
$APP_DIR/venv/bin/pip install -q --upgrade pip
$APP_DIR/venv/bin/pip install -q -r $APP_DIR/requirements.txt
chown -R root:root $APP_DIR

if [[ ! -f $ENV_FILE ]]; then
  cat > $ENV_FILE <<EOF
FILAMENTDB_DB=$DATA_DIR/filamentdb.sqlite3
FILAMENTDB_SECRET=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
FILAMENTDB_HTTPS_ONLY=0
EOF
fi
chown root:$SVC_USER $ENV_FILE; chmod 640 $ENV_FILE

# Helper so you can run manage.py with the right settings:  sudo filamentdb create-user bob
# (runuser + env instead of "sudo -E", which sudo-rs on newer Ubuntu doesn't have)
cat > /usr/local/bin/filamentdb <<EOF
#!/usr/bin/env bash
[[ \$EUID -eq 0 ]] || { echo "Run with sudo: sudo filamentdb \$*"; exit 1; }
mapfile -t SETTINGS < <(grep -E '^FILAMENTDB_[A-Z_]+=' $ENV_FILE)
cd $APP_DIR || exit 1
exec runuser -u $SVC_USER -- env "\${SETTINGS[@]}" $APP_DIR/venv/bin/python manage.py "\$@"
EOF
chmod 755 /usr/local/bin/filamentdb
filamentdb init-db

echo "== systemd service"
sed "s#@APP_DIR@#$APP_DIR#g; s#@ENV_FILE@#$ENV_FILE#g; s#@USER@#$SVC_USER#g; s#@PORT@#$APP_PORT#g; s#@DATA_DIR@#$DATA_DIR#g" \
  "$SRC/deploy/filamentdb.service" > /etc/systemd/system/filamentdb.service
systemctl daemon-reload
systemctl enable --now filamentdb
systemctl restart filamentdb

echo "== nginx"
if [[ -n "$HOSTNAME_FQDN" ]]; then
  SERVER_NAME=$HOSTNAME_FQDN; DEFAULT=""
else
  SERVER_NAME=_; DEFAULT=" default_server"
fi
# Ubuntu's stock "Welcome to nginx" site would grab requests by IP; remove it if it's untouched
if [[ -L /etc/nginx/sites-enabled/default && "$(readlink -f /etc/nginx/sites-enabled/default)" == /etc/nginx/sites-available/default ]]; then
  rm -f /etc/nginx/sites-enabled/default
  echo "Disabled nginx's stock default site (it's still in sites-available)."
fi
sed "s#@PORT80@#$WEB_PORT#g; s#@DEFAULT@#$DEFAULT#g; s#@SERVER_NAME@#$SERVER_NAME#g; s#@PORT@#$APP_PORT#g; s#@APP_DIR@#$APP_DIR#g" \
  "$SRC/deploy/nginx-filamentdb.conf" > /etc/nginx/sites-available/filamentdb
ln -sf /etc/nginx/sites-available/filamentdb /etc/nginx/sites-enabled/filamentdb
if ! nginx -t 2>/tmp/filamentdb-nginx.err; then
  cat /tmp/filamentdb-nginx.err
  echo "nginx config test failed. If another site already uses port $WEB_PORT as the default,"
  echo "re-run the installer and enter a hostname or a different port."
  rm -f /etc/nginx/sites-enabled/filamentdb
  exit 1
fi
systemctl enable --now nginx
systemctl reload nginx

if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$WEB_PORT"/tcp >/dev/null && echo "Firewall (ufw): opened port $WEB_PORT"
fi

echo "== First admin user"
if ! filamentdb has-users; then
  while :; do
    ADMIN=$(ask "Admin username")
    [[ -n "$ADMIN" ]] && filamentdb create-user "$ADMIN" --admin && break
    echo "Try again."
  done
else
  echo "Users already exist, skipping."
fi

echo
echo "== Checks"
systemctl is-active filamentdb >/dev/null && echo "app:    running" || echo "app:    NOT running (journalctl -u filamentdb)"
curl -fs -H "Host: ${HOSTNAME_FQDN:-localhost}" "http://127.0.0.1:$WEB_PORT/healthz" >/dev/null \
  && echo "nginx:  ok" || echo "nginx:  check failed (journalctl -u nginx)"

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
SUFFIX=$([[ "$WEB_PORT" == 80 ]] || echo ":$WEB_PORT")
echo
if [[ -n "$HOSTNAME_FQDN" ]]; then
  echo "Browse to http://$HOSTNAME_FQDN$SUFFIX"
  echo "(Point $HOSTNAME_FQDN at ${IP:-the server IP} in your DNS or hosts file first.)"
else
  echo "Browse to http://${IP:-SERVER-IP}$SUFFIX"
fi
echo "First steps: Settings -> add your printer model and nozzle, then add product lines and colors."
