#!/bin/sh
# Started as root: hand /config to PUID:PGID, then drop to that user.
# Started with "user:" in compose: just run.
set -e
if [ "$(id -u)" = 0 ]; then
  PUID="${PUID:-1000}" PGID="${PGID:-1000}"
  mkdir -p "$CONFIG_DIR"
  chown -R "$PUID:$PGID" "$CONFIG_DIR"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
