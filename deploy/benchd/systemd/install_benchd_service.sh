#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
SERVICE_SRC="$SCRIPT_DIR/benchd.service"
ENV_EXAMPLE_SRC="$SCRIPT_DIR/benchd.env.example"
SERVICE_DST="/etc/systemd/system/benchd.service"
ENV_DST="/etc/default/benchd"

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "Please run as root (sudo)." >&2
  exit 1
fi

if ! id -u bench >/dev/null 2>&1; then
  useradd --system --home-dir /opt/benchd --shell /usr/sbin/nologin bench
fi

mkdir -p /opt
if [ ! -d /opt/benchd ]; then
  cp -R "$REPO_ROOT" /opt/benchd
fi

mkdir -p /var/lib/benchd/artifacts
chown -R bench:bench /var/lib/benchd
chown -R bench:bench /opt/benchd

cp "$SERVICE_SRC" "$SERVICE_DST"
if [ ! -f "$ENV_DST" ]; then
  cp "$ENV_EXAMPLE_SRC" "$ENV_DST"
fi

systemctl daemon-reload
systemctl enable benchd.service
systemctl restart benchd.service
systemctl status benchd.service --no-pager
