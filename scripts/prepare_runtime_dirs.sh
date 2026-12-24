#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

UID_VALUE="${UID_VALUE:-$(id -u)}"
GID_VALUE="${GID_VALUE:-$(id -g)}"

dirs=(
  "$ROOT/librechat/logs"
  "$ROOT/librechat/uploads"
  "$ROOT/librechat/images"
  "$ROOT/librechat/data-node"
  "$ROOT/librechat/meili_data_v1.35.1"
)

echo "Preparing runtime directories for ${UID_VALUE}:${GID_VALUE}"

sudo mkdir -p "${dirs[@]}"
sudo chown -R "${UID_VALUE}:${GID_VALUE}" "${dirs[@]}"
sudo chmod -R u+rwX "${dirs[@]}"

# The engine and LibreChat share the notes' files, through their group and no one else.
# File owners stay as they are; new files get the folder's group, those made by root too.
sudo mkdir -p "$ROOT/projects"
sudo chgrp -R "$GID_VALUE" "$ROOT/projects"
sudo chmod -R u+rwX,g+rwX,o= "$ROOT/projects"
sudo find "$ROOT/projects" -type d -exec chmod g+s {} +

echo "Runtime directories prepared."
