#!/bin/sh
# Gives the notes engine's files of an install made before December 2026 to your user, once.
# The engine ran as root then; it now runs as you, like the other services. Only files owned
# by root change hands: those Reports wrote keep their owner. Run from the install folder;
# install.sh runs it after downloading the images.
set -eu
marker=data/.engine-files-owned
[ ! -f "$marker" ] || exit 0
if [ -n "$(find data/projects data/engine-cache -user 0 -print 2>/dev/null | head -n 1)" ]; then
  echo "Giving the notes engine's files to your user (once)..."
  docker compose stop engine >/dev/null 2>&1 || true
  docker compose run --rm --no-deps -T --user 0 --cap-add CHOWN --cap-add DAC_OVERRIDE --entrypoint find engine \
    /app/projects /app/cache -user 0 -exec chown -h "$(id -u):$(id -g)" {} +
fi
touch "$marker"
