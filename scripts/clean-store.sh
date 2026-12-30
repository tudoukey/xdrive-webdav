#!/usr/bin/env bash
# Remove stale XDRIVE store files older than TTL (default 1500s). Silent on success.
set -euo pipefail
ROOT="${WEBDAV_ROOT:-/opt/xdrive/store}"
TTL_MIN="${TTL_MIN:-25}"
find "$ROOT" -type f -mmin +"$TTL_MIN" -delete 2>/dev/null || true
