#!/bin/sh
# The local install's database: an install from before December 2026 gets its password once,
# a new one has it from the start, connections without it are refused, and the engine (notes'
# R code) and Reports are not on its network. Uses only the mongo image. Run from the repo root.
set -eu

ROOT=$(pwd)
WORK=$(mktemp -d)
PASSWORD=$(openssl rand -hex 16)
cleanup() { cd "$WORK/old" 2>/dev/null && docker compose down -v >/dev/null 2>&1 || true
            cd "$WORK/new" 2>/dev/null && docker compose down -v >/dev/null 2>&1 || true
            docker rm -f omicsbase-test-old-mongo >/dev/null 2>&1 || true; }
trap cleanup EXIT

setup() {
  mkdir -p "$WORK/$1/data/mongodb" && cd "$WORK/$1"
  cp "$ROOT/local/docker-compose.yml" "$ROOT/local/enable-mongo-auth.sh" .
  cat > .env <<ENV
UID=$(id -u)
GID=$(id -g)
MONGO_PASSWORD=$PASSWORD
OMICSBASE_AUTH_SECRET=x
OMICSBASE_ENGINE_SECRET=x
OMICSBASE_LINK_SECRET=x
OMICSBASE_LAUNCHER_SECRET=x
MEILI_MASTER_KEY=x
RAG_DB_PASSWORD=x
ENV
}
count() {  # count(uri): documents in LibreChat.notes, read from inside the data network
  docker compose run --rm --no-deps -T --entrypoint mongosh mongodb --quiet "$1" \
    --eval 'db.getSiblingDB("LibreChat").notes.countDocuments()'
}
with_password="mongodb://omicsbase:$PASSWORD@mongodb:27017/LibreChat?authSource=admin"
# Until the database answers over the data network with the password. A new database first
# runs a temporary local-only server to create the user, so a local check is not enough.
wait_up() { for _ in $(seq 30); do count "$with_password" >/dev/null 2>&1 && return; sleep 2; done; }

# An older install: a database made without a password, holding one note.
setup old
docker run -d --name omicsbase-test-old-mongo --user "$(id -u):$(id -g)" \
  -v "$PWD/data/mongodb:/data/db" mongo:8.0.20 mongod --noauth --bind_ip_all >/dev/null
for _ in $(seq 30); do docker exec omicsbase-test-old-mongo mongosh --quiet --eval 1 >/dev/null 2>&1 && break; sleep 2; done
docker exec omicsbase-test-old-mongo mongosh --quiet \
  --eval 'db.getSiblingDB("LibreChat").notes.insertOne({title: "kept"}, {writeConcern: {w: 1, j: true}})' >/dev/null
docker stop omicsbase-test-old-mongo >/dev/null  # a clean shutdown, as Compose stops it
docker rm omicsbase-test-old-mongo >/dev/null

sh enable-mongo-auth.sh
test -f data/.mongodb-auth
docker compose up -d mongodb >/dev/null && wait_up
n=$(count "$with_password")
[ "$n" = 1 ] || { echo "FAIL: the older install's note is not readable with the password (count: $n)"; exit 1; }
if count "mongodb://mongodb:27017/LibreChat" >/dev/null 2>&1; then
  echo "FAIL: the database answers without the password"; exit 1
fi
sh enable-mongo-auth.sh  # runs once: a second call changes nothing
echo "ok: an older install gets its password and keeps its data"

# Only the app's services join the data network, which has no way out, and the database
# is on no other network. The engine (notes' R code) and Reports stay off it.
[ "$(docker network inspect -f '{{.Internal}}' omicsbase_data)" = true ] || { echo "FAIL: the data network is not internal"; exit 1; }
[ "$(docker inspect -f '{{range $n, $_ := .NetworkSettings.Networks}}{{$n}} {{end}}' "$(docker compose ps -q mongodb)")" = "omicsbase_data " ] \
  || { echo "FAIL: the database is on a network other than data"; exit 1; }
on_data=$(docker compose --profile files --profile admin config --format json | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
print(" ".join(sorted(n for n, s in services.items() if "data" in (s.get("networks") or {}))))')
[ "$on_data" = "api examples meilisearch mongodb rag_api vectordb" ] || { echo "FAIL: on the data network: $on_data"; exit 1; }
echo "ok: only the app's services reach the database"
docker compose down -v >/dev/null 2>&1

# A new install: no database yet, the password from the first start.
setup new
sh enable-mongo-auth.sh
test -f data/.mongodb-auth
docker compose up -d mongodb >/dev/null && wait_up
[ "$(count "$with_password")" = 0 ] || { echo "FAIL: a new install does not accept the password"; exit 1; }
echo "ok: a new install has its password from the start"
