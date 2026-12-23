#!/bin/sh
# Run the app as PUID:PGID, so files it creates belong to a real user on the host.
set -eu

if [ "$(id -u)" -ne 0 ]; then
  exec "$@" # started with "user:" in compose; nothing to change
fi

for value in "$PUID" "$PGID"; do
  case "$value" in
    '' | *[!0-9]*) echo "PUID and PGID must be numbers, got '$PUID' and '$PGID'" >&2; exit 1 ;;
  esac
done

for dir in /config /data; do
  mkdir -p "$dir"
  if [ "$(stat -c %u:%g "$dir")" != "$PUID:$PGID" ]; then
    # Only ever these two folders. ROM folders are never touched.
    chown -R "$PUID:$PGID" "$dir" || echo "Could not change the owner of $dir" >&2
  fi
done

export HOME=/tmp
exec gosu "$PUID:$PGID" "$@"
