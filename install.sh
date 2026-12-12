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
LOG=/var/log/filamentdb-install.log

[[ $EUID -eq 0 ]] || { echo "Run with sudo:  sudo bash install.sh"; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"

ask() { local p="$1" d="${2:-}" v; read -rp "$p${d:+ [$d]}: " v; echo "${v:-$d}"; }

# ------------------------------------------------------------------ progress display
TOTAL=9; STEP=0
NOTES=$(mktemp)
trap 'rm -f "$NOTES"; [[ -t 1 ]] && printf "\e[?25h"' EXIT       # always give the cursor back
trap 'echo; echo "Stopped."; exit 130' INT
note() { echo "$*" >> "$NOTES"; }          # shown in the summary at the end
if [[ -t 1 ]]; then TTY=1; else TTY=0; fi   # spinner only on a real terminal
if [[ "$(locale charmap 2>/dev/null)" == "UTF-8" ]]; then
  SPIN=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏); OK="✓"; FAIL="✗"
else
  SPIN=('|' '/' '-' '\'); OK="ok"; FAIL="FAILED"
fi
if [[ $TTY == 1 ]]; then G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; D=$'\e[2m'; B=$'\e[1m'; N=$'\e[0m'
else G=; R=; Y=; D=; B=; N=; fi

line()   { printf '%s[%d/%d]%s %s' "$B" "$STEP" "$TOTAL" "$N" "$1"; }
header() { STEP=$((STEP + 1)); line "$1"; }

# step "Label" command [args...]
#   Runs the command (or shell function) with its output going to $LOG and a spinner
#   on screen. On failure shows the end of the log and stops the install.
# soft_step: same, but a failure is only a warning.
_run() {
  local soft=$1 label=$2; shift 2
  header "$label"
  echo "=== [$STEP/$TOTAL] $label  ($(date '+%F %T'))" >> "$LOG"
  local from=$(( $(wc -l < "$LOG") + 1 ))   # where this step's output starts in the log
  local start=$SECONDS rc=0
  ( set -euo pipefail; "$@" ) >> "$LOG" 2>&1 &
  local pid=$! i=0
  if [[ $TTY == 1 ]]; then
    printf '\e[?25l'                         # hide the cursor while spinning
    while kill -0 "$pid" 2>/dev/null; do
      printf '\r\e[K'; line "$label"
      printf '  %s %s%ds%s' "${SPIN[i % ${#SPIN[@]}]}" "$D" $((SECONDS - start)) "$N"
      sleep 0.15; i=$((i + 1))
    done
  fi
  wait "$pid" || rc=$?
  local took=$((SECONDS - start))
  if [[ $TTY == 1 ]]; then printf '\r\e[K\e[?25h'; line "$label"; fi
  if [[ $rc -eq 0 ]]; then
    printf '  %s%s%s %s(%ds)%s\n' "$G" "$OK" "$N" "$D" "$took" "$N"
  elif [[ $soft == 1 ]]; then
    printf '  %s! warning, continuing%s %s(details in %s)%s\n' "$Y" "$N" "$D" "$LOG" "$N"
  else
    printf '  %s%s%s\n\n' "$R" "$FAIL" "$N"
    echo "What went wrong (full log: $LOG):"
    tail -n "+$from" "$LOG" | tail -n 25 | sed 's/^/  /'
    echo; echo "The install stopped. Fix the problem above and run sudo bash install.sh again."
    exit 1
  fi
}
step()      { _run 0 "$@"; }
soft_step() { _run 1 "$@"; }

# ------------------------------------------------------------------ questions
echo "${B}FilamentDB installer${N}"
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

echo
echo "Installing. Full details go to $LOG"
echo "== FilamentDB install $(date '+%F %T')" >> "$LOG"

# ------------------------------------------------------------------ steps
# apt waits up to 5 minutes if Ubuntu's automatic updates are already running
APT_OPTS=(-o DPkg::Lock::Timeout=300)

do_apt_update() { apt-get "${APT_OPTS[@]}" update; }

do_apt_install() {
  DEBIAN_FRONTEND=noninteractive apt-get "${APT_OPTS[@]}" install -y \
    python3 python3-venv nginx sqlite3 curl ca-certificates
}

do_user_dirs() {
  id $SVC_USER &>/dev/null || useradd --system --home $DATA_DIR --shell /usr/sbin/nologin $SVC_USER
  install -d -o $SVC_USER -g $SVC_USER -m 750 $DATA_DIR
  install -d -m 750 $CONF_DIR
  printf 'HOSTNAME_FQDN=%s\nWEB_PORT=%s\n' "$HOSTNAME_FQDN" "$WEB_PORT" > $CONF_DIR/install.conf
}

do_app_files() {
  install -d $APP_DIR
  rm -rf $APP_DIR/app                       # drop files removed in this version
  cp -r "$SRC/app" "$SRC/manage.py" "$SRC/requirements.txt" "$SRC/deploy" $APP_DIR/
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
}

do_python() {
  [[ -d $APP_DIR/venv ]] || python3 -m venv $APP_DIR/venv
  $APP_DIR/venv/bin/pip install --disable-pip-version-check --upgrade pip
  $APP_DIR/venv/bin/pip install --disable-pip-version-check -r $APP_DIR/requirements.txt
  chown -R root:root $APP_DIR
}

do_database() { filamentdb init-db; }

do_service() {
  sed "s#@APP_DIR@#$APP_DIR#g; s#@ENV_FILE@#$ENV_FILE#g; s#@USER@#$SVC_USER#g; s#@PORT@#$APP_PORT#g; s#@DATA_DIR@#$DATA_DIR#g" \
    "$SRC/deploy/filamentdb.service" > /etc/systemd/system/filamentdb.service
  systemctl daemon-reload
  systemctl enable filamentdb
  systemctl restart filamentdb
}

do_nginx() {
  local server_name default
  if [[ -n "$HOSTNAME_FQDN" ]]; then server_name=$HOSTNAME_FQDN; default=""
  else server_name=_; default=" default_server"; fi
  # Ubuntu's stock "Welcome to nginx" site would grab requests by IP; remove it if it's untouched
  if [[ -L /etc/nginx/sites-enabled/default && "$(readlink -f /etc/nginx/sites-enabled/default)" == /etc/nginx/sites-available/default ]]; then
    rm -f /etc/nginx/sites-enabled/default
    note "Disabled nginx's stock default site (it's still in /etc/nginx/sites-available)."
  fi
  sed "s#@PORT80@#$WEB_PORT#g; s#@DEFAULT@#$default#g; s#@SERVER_NAME@#$server_name#g; s#@PORT@#$APP_PORT#g; s#@APP_DIR@#$APP_DIR#g" \
    "$SRC/deploy/nginx-filamentdb.conf" > /etc/nginx/sites-available/filamentdb
  ln -sf /etc/nginx/sites-available/filamentdb /etc/nginx/sites-enabled/filamentdb
  if ! nginx -t; then
    rm -f /etc/nginx/sites-enabled/filamentdb
    echo "nginx config test failed. If another site already uses port $WEB_PORT as the default,"
    echo "re-run the installer and enter a hostname or a different port."
    return 1
  fi
  systemctl enable nginx
  systemctl reload-or-restart nginx
  if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow "$WEB_PORT"/tcp && note "Firewall (ufw): opened port $WEB_PORT."
  fi
}

soft_step "Updating package lists"           do_apt_update
step      "Installing system packages"       do_apt_install
step      "Creating service user and folders" do_user_dirs
step      "Copying app files"                do_app_files
step      "Installing Python packages"       do_python
step      "Setting up the database"          do_database
step      "Starting the FilamentDB service"  do_service
step      "Configuring nginx"                do_nginx

# Interactive, so no spinner
header "First admin user"; echo
if ! filamentdb has-users >> "$LOG" 2>&1; then
  while :; do
    ADMIN=$(ask "  Admin username")
    [[ -n "$ADMIN" ]] && filamentdb create-user "$ADMIN" --admin && break
    echo "  Try again."
  done
else
  echo "  Users already exist, skipping."
fi

# ------------------------------------------------------------------ summary
echo
APP_OK=0; WEB_OK=0
for _ in 1 2 3 4 5 6 7 8 9 10; do          # give the app a few seconds to start
  curl -fs "http://127.0.0.1:$APP_PORT/healthz" >/dev/null 2>&1 && { APP_OK=1; break; }
  sleep 1
done
curl -fs -H "Host: ${HOSTNAME_FQDN:-localhost}" "http://127.0.0.1:$WEB_PORT/healthz" >/dev/null 2>&1 && WEB_OK=1
[[ $APP_OK == 1 ]] && echo "  app:    ${G}running${N}" || echo "  app:    ${R}NOT running${N} (journalctl -u filamentdb)"
[[ $WEB_OK == 1 ]] && echo "  nginx:  ${G}ok${N}"      || echo "  nginx:  ${R}check failed${N} (journalctl -u nginx)"
[[ -s $NOTES ]] && sed 's/^/  /' "$NOTES"

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
SUFFIX=$([[ "$WEB_PORT" == 80 ]] || echo ":$WEB_PORT")
echo
if [[ -n "$HOSTNAME_FQDN" ]]; then
  echo "${B}Done.${N} Browse to http://$HOSTNAME_FQDN$SUFFIX"
  echo "(Point $HOSTNAME_FQDN at ${IP:-the server IP} in your DNS or hosts file first.)"
else
  echo "${B}Done.${N} Browse to http://${IP:-SERVER-IP}$SUFFIX"
fi
echo "First steps: Settings -> add your printer model and nozzle, then add product lines and colors."
