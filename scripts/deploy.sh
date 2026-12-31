#!/usr/bin/env bash
# One-click deploy: WebDAV + XDRIVE server on a VPS. Run as root.
# Generates credentials locally (0600), installs systemd units, keeps one backup.
set -euo pipefail
if [ "$(id -u)" -ne 0 ]; then
  echo "Run this deployment script as root." >&2
  exit 1
fi

DIR=/opt/xdrive
BACKUP=/root/backups/xdrive-latest
if ! getent group xdrive >/dev/null 2>&1; then
  groupadd --system xdrive
fi
if ! id -u xdrive >/dev/null 2>&1; then
  useradd --system --gid xdrive --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin xdrive
else
  usermod --gid xdrive xdrive
fi
install -d -o xdrive -g xdrive -m 0750 "$DIR/store" "$DIR/store/xdrive-store"
chown -R xdrive:xdrive "$DIR/store"
mkdir -p "$BACKUP"
for f in server.json webdav.py credentials.env; do [ -f "$DIR/$f" ] && cp -a "$DIR/$f" "$BACKUP/" || true; done

if [ ! -f "$DIR/credentials.env" ]; then
  umask 077
  cat > "$DIR/credentials.env" <<EOF
WEBDAV_ROOT=$DIR/store
WEBDAV_USER=xdrive
WEBDAV_PASS=$(head -c 24 /dev/urandom | base64 | tr -d '/+=')
WEBDAV_PORT=18081
EOF
fi
chmod 600 "$DIR/credentials.env"
install -m 755 "$(dirname "$0")/webdav.py" "$DIR/webdav.py"
install -m 755 "$(dirname "$0")/clean-store.sh" "$DIR/clean-store.sh"
cp "$(dirname "$0")/../systemd/"*.service "$(dirname "$0")/../systemd/"*.timer /etc/systemd/system/
command -v xray >/dev/null || echo "WARN: xray not found in PATH; install Xray-core (same version both ends) before enabling xdrive-server"
systemctl daemon-reload
systemctl enable xdrive-webdav.service xdrive-clean.timer
# Restart is required so an already-running root-owned instance adopts User=xdrive.
systemctl restart xdrive-webdav.service
systemctl start xdrive-clean.timer
echo "WebDAV up on 127.0.0.1:18081 (User=xdrive)"
echo "Next: fill config/server.json (xray vlessenc + uuid), copy to $DIR/server.json, then:"
echo "  systemctl enable --now xdrive-server.service"
echo "Then point your domain/CDN at this host; see caddy/ snippet."
