#!/bin/sh
# Prepare the ./data bind mount, then drop root and run `citadel <command>`.
set -eu
PUID="${PUID:-10001}"
PGID="${PGID:-10001}"
DATA="${CITADEL_DATA:-/data}"

if [ "$(id -u)" = 0 ]; then
  for d in "$DATA" "$DATA/db" "$DATA/keys" "$DATA/os" "$DATA/apps" "$DATA/builds" "$DATA/uploads"; do
    mkdir -p "$d"
  done
  # Fix ownership only where it differs (cheap on restarts, works after a PUID change).
  find "$DATA" \( ! -user "$PUID" -o ! -group "$PGID" \) -exec chown "$PUID:$PGID" {} +
  chmod 700 "$DATA/keys"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --no-new-privs citadel "$@"
fi
exec citadel "$@"
