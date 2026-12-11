#!/bin/sh
# Gives the database of an install made before December 2026 its password, once.
#
# Since then MongoDB requires the user and password in .env (MONGO_PASSWORD). A new install
# gets them when MongoDB first starts; an older one already has a database without users, so
# this script stops OmicsBase, adds the user to that database and leaves a marker
# (data/.mongodb-auth) so it never runs again. install.sh calls it from the install folder.
set -eu

marker=data/.mongodb-auth
[ ! -f "$marker" ] || exit 0

if [ -f data/mongodb/WiredTiger ]; then
  echo "Giving the database its password (once)..."
  docker compose stop >/dev/null 2>&1 || true
  # The mongodb service's own image and settings, without its entrypoint, so the existing
  # database opens without a password for this one step.
  docker compose run --rm --no-deps -T --entrypoint sh mongodb -s <<'SCRIPT'
set -eu
mongod --dbpath /data/db --bind_ip 127.0.0.1 --fork --logpath /tmp/mongod.log >/dev/null
mongosh --quiet mongodb://127.0.0.1:27017/admin --eval '
  const user = process.env.MONGO_INITDB_ROOT_USERNAME;
  if (!db.getUser(user)) {
    db.createUser({ user: user, pwd: process.env.MONGO_INITDB_ROOT_PASSWORD, roles: ["root"] });
  }' >/dev/null
mongod --dbpath /data/db --shutdown >/dev/null
SCRIPT
fi
touch "$marker"
