#!/usr/bin/env bash
# Put the notes database of one backup into a MongoDB container and compare the document
# counts (docs/develop/production.qmd#restore). It refuses a database that already has
# collections, so it never overwrites notes.
#
#   scripts/restore_notes.sh <folder with the unpacked copy> <container>
set -euo pipefail
[ $# -eq 2 ] || { sed -n '2,6s/^# \{0,1\}//p' "$0"; exit 2; }
copy=$1 container=$2

(cd "$copy" && sha256sum --check --quiet SHA256SUMS)

mongo() { docker exec "$container" mongosh LibreChat --quiet --eval "$1"; }
[ "$(mongo 'print(db.getCollectionNames().length)')" = 0 ] ||
  { echo "LibreChat in $container is not empty; nothing restored" >&2; exit 1; }

docker exec -i "$container" mongorestore --archive --gzip --nsInclude 'LibreChat.*' \
  --stopOnError < "$copy/mongo.archive.gz" 2> "$copy/restore.log" || {
  tail -n 5 "$copy/restore.log" >&2
  echo "The restore stopped half way. Start again with an empty database; all messages are in $copy/restore.log" >&2
  exit 1
}

if diff "$copy/counts.tsv" <(mongo 'db.getCollectionInfos({type: "collection"}).forEach(c =>
    print(c.name + "\t" + db.getCollection(c.name).countDocuments({})))' | LC_ALL=C sort); then
  echo "Restored: all $(wc -l < "$copy/counts.tsv") collections have the counts of the backup"
else
  echo "The counts differ (< backup, > restored)" >&2
  exit 1
fi
