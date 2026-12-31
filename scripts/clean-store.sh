#!/usr/bin/env bash
# Remove stale XDRIVE store files. Refuses unsafe roots and never follows symlinks.
set -euo pipefail
ROOT="${WEBDAV_ROOT:-/opt/xdrive/store}"
TTL_MIN="${TTL_MIN:-25}"
TMP_TTL_MIN="${TMP_TTL_MIN:-60}"

case "$ROOT" in
  /|/opt|/etc|/usr|/var|/root|/home|"")
    echo "Refusing to clean unsafe WEBDAV_ROOT: $ROOT" >&2
    exit 1
    ;;
esac
case "$TTL_MIN" in *[!0-9]*|"") echo "TTL_MIN must be a non-negative integer" >&2; exit 1;; esac
case "$TMP_TTL_MIN" in *[!0-9]*|"") echo "TMP_TTL_MIN must be a non-negative integer" >&2; exit 1;; esac
[ -d "$ROOT" ] || exit 0
ROOT_REAL=$(cd "$ROOT" && pwd -P)
case "$ROOT_REAL" in
  */store|*/xdrive-store) ;;
  *) echo "Refusing to clean unexpected store path: $ROOT_REAL" >&2; exit 1 ;;
esac

# Normal XDRIVE segment/commit files.
find "$ROOT_REAL" -type f ! -name '.part-*' ! -name '.*.part-*' -mmin +"$TTL_MIN" -delete 2>/dev/null || true
# Abandoned upload temp files get a longer grace period.
find "$ROOT_REAL" -type f \( -name '.part-*' -o -name '.*.part-*' \) -mmin +"$TMP_TTL_MIN" -delete 2>/dev/null || true
# Prune empty session directories, but never the store root itself.
find "$ROOT_REAL" -mindepth 1 -type d -empty -delete 2>/dev/null || true
