#!/bin/sh
# Start as root only long enough to make the mounted folders writable, then
# hand the process to the unprivileged user. Keeps bind mounts working on a
# fresh host without a manual chown.
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
    for dir in /data /config; do
        mkdir -p "$dir"
        if [ "$(stat -c %u "$dir")" != "$PUID" ]; then
            chown -R "$PUID:$PGID" "$dir" 2>/dev/null || true
        fi
    done
    exec gosu "$PUID:$PGID" "$@"
fi

exec "$@"
