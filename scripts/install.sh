#!/usr/bin/env bash
# Install the watchdog as a systemd service on Ubuntu 22.04/24.04.
# Usage: sudo scripts/install.sh [--no-start]
set -euo pipefail

APP_DIR=/opt/baremetal-llm-watchdog
CONF_DIR=/etc/llm-watchdog
ENV_FILE=/etc/default/llm-watchdog
UNIT=/etc/systemd/system/baremetal-llm-watchdog.service
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
START=1
[[ "${1:-}" == "--no-start" ]] && START=0

if [[ "$(id -u)" -ne 0 ]]; then
    echo "run as root" >&2
    exit 1
fi
command -v python3 >/dev/null 2>&1 || { echo "python3 is required" >&2; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || { echo "Python 3.10 or newer is required" >&2; exit 1; }
python3 -c 'import venv, ensurepip' 2>/dev/null \
    || { echo "install python3-venv first: apt install python3-venv" >&2; exit 1; }

id llm-watchdog >/dev/null 2>&1 \
    || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin llm-watchdog

install -d -m 0755 "$APP_DIR" "$CONF_DIR"
rm -rf "$APP_DIR/watchdog"
cp -r "$SRC/watchdog" "$APP_DIR/watchdog"
cp "$SRC/requirements.txt" "$APP_DIR/requirements.txt"
find "$APP_DIR/watchdog" -name '__pycache__' -type d -prune -exec rm -rf {} +

if [[ ! -x "$APP_DIR/venv/bin/python" ]]; then
    python3 -m venv "$APP_DIR/venv"
fi
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"
chown -R root:root "$APP_DIR"

if [[ ! -f "$CONF_DIR/config.yaml" ]]; then
    install -m 0644 "$SRC/config.example.yaml" "$CONF_DIR/config.yaml"
    echo "Wrote $CONF_DIR/config.yaml from the example. Edit the probes section."
fi
if [[ ! -f "$ENV_FILE" ]]; then
    install -m 0640 -o root -g llm-watchdog /dev/null "$ENV_FILE"
    echo '# SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...' > "$ENV_FILE"
    echo "Created $ENV_FILE. Put SLACK_WEBHOOK_URL there."
fi

install -m 0644 "$SRC/systemd/baremetal-llm-watchdog.service" "$UNIT"
systemctl daemon-reload
systemctl enable baremetal-llm-watchdog.service >/dev/null

if [[ "$START" == "1" ]]; then
    systemctl restart baremetal-llm-watchdog.service
    systemctl --no-pager --lines=5 status baremetal-llm-watchdog.service || true
else
    echo "Installed and enabled. Start with: systemctl start baremetal-llm-watchdog"
fi
