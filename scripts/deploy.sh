#!/usr/bin/env bash
# One-click deploy: WebDAV + XDRIVE server on a VPS. Run as root.
# Generates credentials locally (0600), installs systemd units, and keeps
# only the latest successful backup after health checks pass.
set -euo pipefail
if [ "$(id -u)" -ne 0 ]; then
  echo "Run this deployment script as root." >&2
  exit 1
fi

DIR=/opt/xdrive
BACKUP_ROOT=/root/backups
BACKUP=$BACKUP_ROOT/xdrive-latest
EXPECTED_XRAY_VERSION=${XRAY_EXPECTED_VERSION:-26.12.31}
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
REPO_DIR=$(cd "$SCRIPT_DIR/.." && pwd)

if ! getent group xdrive >/dev/null 2>&1; then
  groupadd --system xdrive
fi
if ! id -u xdrive >/dev/null 2>&1; then
  useradd --system --gid xdrive --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin xdrive
else
  usermod --gid xdrive xdrive
fi

install -d -o root -g xdrive -m 0750 "$DIR"
install -d -o xdrive -g xdrive -m 0750 "$DIR/store" "$DIR/store/xdrive-store"
chown -R xdrive:xdrive "$DIR/store"

# Stage the backup first. The previous successful backup is replaced only
# after installation and health checks succeed.
mkdir -p "$BACKUP_ROOT"
BACKUP_TMP=$(mktemp -d "$BACKUP_ROOT/.xdrive-backup.XXXXXX")
cleanup_backup_tmp() {
  if [ -n "${BACKUP_TMP:-}" ] && [ -d "$BACKUP_TMP" ]; then
    rm -rf "$BACKUP_TMP"
  fi
}
trap cleanup_backup_tmp EXIT
for f in server.json webdav.py clean-store.sh credentials.env; do
  if [ -f "$DIR/$f" ]; then
    cp -a "$DIR/$f" "$BACKUP_TMP/"
  fi
done
for f in xdrive-webdav.service xdrive-server.service xdrive-clean.service xdrive-clean.timer; do
  if [ -f "/etc/systemd/system/$f" ]; then
    cp -a "/etc/systemd/system/$f" "$BACKUP_TMP/"
  fi
done
(cd "$BACKUP_TMP" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum > SHA256SUMS)
chmod 700 "$BACKUP_TMP"

if [ ! -f "$DIR/credentials.env" ]; then
  umask 077
  cat > "$DIR/credentials.env" <<EOF2
WEBDAV_ROOT=$DIR/store
WEBDAV_USER=xdrive
WEBDAV_PASS=$(head -c 24 /dev/urandom | base64 | tr -d '/+=')
WEBDAV_PORT=18081
WEBDAV_MAX_CONCURRENT=32
WEBDAV_QUEUE_TIMEOUT=5
WEBDAV_AUTH_FAIL_LIMIT=30
EOF2
fi
chown root:root "$DIR/credentials.env"
chmod 600 "$DIR/credentials.env"

install -o root -g xdrive -m 0750 "$SCRIPT_DIR/webdav.py" "$DIR/webdav.py"
install -o root -g xdrive -m 0750 "$SCRIPT_DIR/clean-store.sh" "$DIR/clean-store.sh"
install -o root -g root -m 0644 "$REPO_DIR/systemd/xdrive-webdav.service" /etc/systemd/system/xdrive-webdav.service
install -o root -g root -m 0644 "$REPO_DIR/systemd/xdrive-server.service" /etc/systemd/system/xdrive-server.service
install -o root -g root -m 0644 "$REPO_DIR/systemd/xdrive-clean.service" /etc/systemd/system/xdrive-clean.service
install -o root -g root -m 0644 "$REPO_DIR/systemd/xdrive-clean.timer" /etc/systemd/system/xdrive-clean.timer

XRAY_BIN=$(command -v xray || true)
if [ -z "$XRAY_BIN" ]; then
  echo "WARN: xray not found in PATH; install Xray-core $EXPECTED_XRAY_VERSION (same version both ends) before enabling xdrive-server" >&2
else
  XRAY_VERSION=$("$XRAY_BIN" version | awk 'NR==1 {print $2}')
  if [ "$XRAY_VERSION" != "$EXPECTED_XRAY_VERSION" ]; then
    echo "WARN: xray version is $XRAY_VERSION, expected $EXPECTED_XRAY_VERSION; client and server must match" >&2
  fi
  if [ -f "$DIR/server.json" ]; then
    "$XRAY_BIN" run -test -config "$DIR/server.json"
    chown root:xdrive "$DIR/server.json"
    chmod 640 "$DIR/server.json"
  fi
fi

systemctl daemon-reload
systemctl enable xdrive-webdav.service xdrive-clean.timer
# Restart is required so an already-running root-owned instance adopts User=xdrive.
systemctl restart xdrive-webdav.service
systemctl start xdrive-clean.timer

# Unauthenticated OPTIONS must now fail closed with 401.
python3 - <<'PY'
import time
import urllib.error
import urllib.request

last = None
for _ in range(30):
    try:
        req = urllib.request.Request("http://127.0.0.1:18081/dav/", method="OPTIONS")
        with urllib.request.urlopen(req, timeout=2) as resp:
            last = resp.status
    except urllib.error.HTTPError as exc:
        last = exc.code
        if exc.code == 401:
            break
    except OSError as exc:
        last = str(exc)
    time.sleep(0.5)
else:
    raise SystemExit(f"WebDAV health check failed: {last}")
print("WebDAV health check passed: unauthenticated OPTIONS -> 401")
PY

if [ -n "$XRAY_BIN" ] && [ -f "$DIR/server.json" ]; then
  systemctl enable xdrive-server.service
  systemctl restart xdrive-server.service
  systemctl is-active --quiet xdrive-server.service
fi

# Promote the staged backup only now; remove older/failed backup staging dirs.
rm -rf "$BACKUP"
mv "$BACKUP_TMP" "$BACKUP"
BACKUP_TMP=
trap - EXIT
find "$BACKUP_ROOT" -maxdepth 1 -type d -name '.xdrive-backup.*' -exec rm -rf {} +

echo "WebDAV up on 127.0.0.1:18081 (User=xdrive)"
if [ ! -f "$DIR/server.json" ]; then
  echo "Next: fill config/server.json (xray vlessenc + uuid), copy to $DIR/server.json, then rerun this script or:"
  echo "  systemctl enable --now xdrive-server.service"
fi
echo "Then point your domain/CDN at this host; see caddy/ snippet."
