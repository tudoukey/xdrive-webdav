#!/usr/bin/env bash
# Restore the latest successful deployment backup created by deploy.sh.
set -euo pipefail
if [ "$(id -u)" -ne 0 ]; then
  echo "Run rollback as root." >&2
  exit 1
fi
DIR=/opt/xdrive
BACKUP=/root/backups/xdrive-latest
[ -d "$BACKUP" ] || { echo "No backup found at $BACKUP" >&2; exit 1; }
if [ -f "$BACKUP/SHA256SUMS" ]; then
  (cd "$BACKUP" && sha256sum -c SHA256SUMS)
fi

systemctl stop xdrive-server.service xdrive-webdav.service 2>/dev/null || true
for f in server.json webdav.py clean-store.sh credentials.env; do
  if [ -f "$BACKUP/$f" ]; then
    cp -a "$BACKUP/$f" "$DIR/$f"
  fi
done
for f in xdrive-webdav.service xdrive-server.service xdrive-clean.service xdrive-clean.timer; do
  if [ -f "$BACKUP/$f" ]; then
    install -o root -g root -m 0644 "$BACKUP/$f" "/etc/systemd/system/$f"
  fi
done
[ -f "$DIR/credentials.env" ] && chmod 600 "$DIR/credentials.env"
if [ -f "$DIR/server.json" ]; then
  chown root:xdrive "$DIR/server.json" 2>/dev/null || true
  chmod 640 "$DIR/server.json"
  command -v xray >/dev/null && xray run -test -config "$DIR/server.json"
fi
systemctl daemon-reload
systemctl restart xdrive-webdav.service
if [ -f "$DIR/server.json" ] && command -v xray >/dev/null; then
  systemctl restart xdrive-server.service
fi
systemctl is-active --quiet xdrive-webdav.service
echo "Rollback complete from $BACKUP"
