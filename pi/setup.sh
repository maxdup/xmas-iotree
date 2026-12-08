#!/usr/bin/env bash
# Sets up a Raspberry Pi to run the tree: the web app and API (Apache),
# the LED worker (a systemd service) and RabbitMQ between them.
#
#   git clone https://github.com/maxdup/xmas-iotree.git /var/www/xmas-iotree
#   cd /var/www/xmas-iotree
#   sudo pi/setup.sh                       # asks for an optional upload password
#   sudo pi/setup.sh --password SECRET     # or set it directly ("" for none)
#
# Safe to run again: it only (re)writes its own config and restarts services.
# Tested on Raspberry Pi OS / Raspbian 11 (bullseye).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OWNER="${SUDO_USER:-$(stat -c %U "$ROOT")}"
GROUP="$(id -gn "$OWNER")"
SITE=/etc/apache2/sites-available/xmas-iotree.conf
SERVICE=/etc/systemd/system/neopixel.service

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

if [[ $EUID -ne 0 ]]; then
  echo "Run it with sudo: sudo $0 $*" >&2
  exit 1
fi

PASSWORD_SET=0
PASSWORD=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --password) PASSWORD="${2-}"; PASSWORD_SET=1; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

echo "Setting up the tree in $ROOT for user $OWNER"

step "System packages"
apt-get update
# numpy/scipy/OpenCV come from apt: pip would compile them for hours on a Pi.
apt-get install -y apache2 libapache2-mod-wsgi-py3 rabbitmq-server \
  python3-pip python3-venv python3-numpy python3-scipy python3-opencv git

step "LED worker packages (system Python, runs as root)"
PIP_FLAGS=()
if compgen -G "/usr/lib/python3*/EXTERNALLY-MANAGED" > /dev/null; then
  PIP_FLAGS+=(--break-system-packages)   # Raspberry Pi OS 12 and newer
fi
pip3 install "${PIP_FLAGS[@]}" -r "$ROOT/workers/requirements.txt"

step "API packages (virtualenv in api/env)"
sudo -u "$OWNER" python3 -m venv "$ROOT/api/env"
sudo -u "$OWNER" "$ROOT/api/env/bin/pip" install -r "$ROOT/api/requirements.txt"

step "Folders and permissions"
mkdir -p "$ROOT/data"
chown -R "$OWNER:$GROUP" "$ROOT/data" "$ROOT/scripts"

if [[ $PASSWORD_SET -eq 0 && -t 0 && ! -f "$ROOT/data/settings.json" ]]; then
  echo "Uploaded scripts run as root on the Pi. An upload password stops anyone"
  echo "else on your Wi-Fi from uploading code (playing scripts stays open)."
  read -r -s -p "Upload password (leave empty for none): " PASSWORD; echo
  PASSWORD_SET=1
fi
if [[ $PASSWORD_SET -eq 1 ]]; then
  if [[ -n "$PASSWORD" ]]; then
    PASSWORD="$PASSWORD" python3 -c 'import json, os; print(json.dumps({"upload_password": os.environ["PASSWORD"]}))' \
      > "$ROOT/data/settings.json"
    chown "$OWNER:$GROUP" "$ROOT/data/settings.json"
    chmod 600 "$ROOT/data/settings.json"
    echo "Upload password set."
  else
    rm -f "$ROOT/data/settings.json"
    echo "No upload password."
  fi
fi

step "Apache"
cat > "$SITE" <<EOF
# Written by pi/setup.sh
<VirtualHost *:80>
    ErrorLog \${APACHE_LOG_DIR}/error.log
    CustomLog \${APACHE_LOG_DIR}/access.log combined

    # Run the app as $OWNER, so it can manage the files in $ROOT.
    WSGIDaemonProcess xmas-iotree user=$OWNER group=$GROUP threads=8
    WSGIProcessGroup xmas-iotree
    WSGIApplicationGroup %{GLOBAL}
    WSGIScriptAlias / $ROOT/flaskapp.wsgi

    <Directory $ROOT>
        Require all granted
    </Directory>
</VirtualHost>
EOF
a2enmod -q wsgi
a2dissite -q 000-default || true
a2ensite -q xmas-iotree
apache2ctl configtest
systemctl enable --now apache2
systemctl restart apache2

step "RabbitMQ"
systemctl enable --now rabbitmq-server

step "LED worker service"
cat > "$SERVICE" <<EOF
# Written by pi/setup.sh
[Unit]
Description=Tree LED worker
After=network.target rabbitmq-server.service
Wants=rabbitmq-server.service

[Service]
Type=simple
WorkingDirectory=$ROOT
ExecStart=/usr/bin/python3 $ROOT/workers/neopixels.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable neopixel
systemctl restart neopixel

step "Done"
ADDR="$(hostname -I | awk '{print $1}')"
cat <<EOF
The tree is at http://$ADDR

  On your computer:  python tree.py pull $ADDR
  Calibrate:         http://$ADDR/calibrate  (see the README for the camera setting)

The web page is built on your computer, not on the Pi: run pi/deploy.sh $ADDR
from your checkout to build and copy it over.
EOF
if [[ ! -f "$ROOT/webapp/build/index.html" ]]; then
  echo
  echo "Note: webapp/build is missing, so the web page won't load until you deploy it."
fi
