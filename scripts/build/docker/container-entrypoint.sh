#!/bin/sh
# mobe worker container entrypoint (docs/design/design-transfer-container.md §2).
#
set -eu

HOME_DIR="${HOME:-/home/mobe}"

uid="${MOBE_CONTAINER_UID:-}"
gid="${MOBE_CONTAINER_GID:-}"
if [ -n "$uid" ] && [ -n "$gid" ]; then
  chown -R "$uid:$gid" "$HOME_DIR" 2>/dev/null || true
  exec setpriv --reuid="$uid" --regid="$gid" --clear-groups "$@"
fi
exec "$@"
