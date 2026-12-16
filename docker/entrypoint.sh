#!/bin/sh
# Start as root only long enough to make the mounted folders writable, then
# hand the process to the unprivileged user. Keeps bind mounts working on a
# fresh host without a manual chown.
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p /config
    if [ "$(stat -c %u /config)" != "$PUID" ]; then
        chown -R "$PUID:$PGID" /config 2>/dev/null || true
    fi
    exec gosu "$PUID:$PGID" "$@"
fi

exec "$@"
