#!/usr/bin/env bash
# Daily backup of the notes database and the small user files next to it. Run on the VM
# (docs/develop/production.qmd#backup):
#
#   scripts/backup_notes.sh           make one copy, remove copies that are too old
#   scripts/backup_notes.sh --check   say how old the newest copy is
#
# Each copy is one file, omicsbase-notes-<UTC time>.tar.gpg, encrypted to a public key.
# Only the holder of the private key, which is never on the VM, can open it.
#
# Exit codes: 0 done; 1 failed, no new copy (with --check: too old); 2 wrong setup;
# 3 another run is busy; 4 the copy is here but did not reach the outside place;
# 5 too little free disk. What the tools said about the last failure is in last-failure.log.
set -euo pipefail
umask 077
export LC_ALL=C PATH=$PATH:/usr/local/bin:/snap/bin   # cron has a short PATH

DIR=${BACKUP_DIR:-$HOME/notes-backup}
# Settings, all optional. $DIR/settings can change any of them.
KEY=$DIR/backup-key.asc      # the public key
COPY_TO=                     # rclone:<remote>:<path> or rsync:<user>@<host>:<path>/
DAILY=14
WEEKLY=8
MAX_AGE_HOURS=36
MIN_FREE_MB=5120             # stop when the disk would have less than this left
MONGO=chat-mongodb
VECTORS=vectordb
ROOT=/srv/omicsbase
FILES="omicsbase/librechat/uploads omicsbase/librechat/images published"
# shellcheck disable=SC1091
[ ! -r "$DIR/settings" ] || . "$DIR/settings"

name="omicsbase-notes-$(date -u +%Y%m%dT%H%M%SZ).tar.gpg"
work=
step=start

log() {
  local line
  line="$(date -u +%FT%TZ) $*"
  echo "$line"
  { echo "$line" >> "$DIR/backup.log"; } 2>/dev/null || true
  logger -t notes-backup -- "$*" 2>/dev/null || true
}

stop() { # <exit code> <message>
  trap - EXIT
  if [ -n "$work" ]; then
    # What the tools said would go with the work folder; cron keeps no output.
    tail -n 20 "$work"/*.log 2>/dev/null | tee "$DIR/last-failure.log" >&2 || true
    rm -rf -- "$work"
  fi
  log "$2"
  exit "$1"
}

# Only the files this script made: its own folder, its own name pattern. Newest first.
copies() {
  find "$DIR" -maxdepth 1 -type f -regextype posix-extended \
    -regex '.*/omicsbase-notes-[0-9]{4}(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])T[0-9]{6}Z\.tar\.gpg' -printf '%f\n' | sort -r
}

check() {
  local newest stamp made age
  newest=$(copies | sed -n 1p)
  [ -n "$newest" ] || { echo "OLD: no copy in $DIR"; exit 1; }
  stamp=${newest#omicsbase-notes-}
  stamp="${stamp:0:8} ${stamp:9:2}:${stamp:11:2}:${stamp:13:2} UTC"
  made=$(date -d "$stamp" +%s) || { echo "OLD: cannot read the time in $newest"; exit 1; }
  age=$((($(date +%s) - made) / 3600))
  [ "$age" -lt "$MAX_AGE_HOURS" ] || { echo "OLD: $newest is $age hours old"; exit 1; }
  if [ -n "$COPY_TO" ] && [ -z "$(find "$DIR/.copied" -mmin "-$((MAX_AGE_HOURS * 60))" 2>/dev/null)" ]; then
    echo "OLD: nothing reached the outside place in the last $MAX_AGE_HOURS hours"
    exit 1
  fi
  echo "OK: $newest is $age hours old"
}

# Keep the newest copy of each of the last $DAILY days and $WEEKLY weeks that have one, and
# every copy of today and yesterday: a run by hand after an accident must not remove the
# good copy of the same morning.
prune() {
  local f day week keep recent days=' ' weeks=' ' nd=0 nw=0
  recent=$(date -u -d yesterday +%Y%m%d)
  while read -r f; do
    day=${f#omicsbase-notes-}
    day=${day:0:8}
    week=$(date -d "$day" +%G%V 2>/dev/null) || continue
    keep=
    [[ $day < $recent ]] || keep=1
    if [[ $days != *" $day "* ]] && [ "$nd" -lt "$DAILY" ]; then keep=1 days+="$day " nd=$((nd + 1)); fi
    if [[ $weeks != *" $week "* ]] && [ "$nw" -lt "$WEEKLY" ]; then keep=1 weeks+="$week " nw=$((nw + 1)); fi
    [ -n "$keep" ] || rm -f -- "$DIR/$f"
  done < <(copies)
}

copy_outside() {
  case $COPY_TO in
    rclone:*) rclone copy --ignore-existing --include '/omicsbase-notes-*.tar.gpg' "$DIR" "${COPY_TO#rclone:}" ;;
    rsync:*) rsync -a --timeout=600 --ignore-existing --include='/omicsbase-notes-*.tar.gpg' --exclude='*' "$DIR/" "${COPY_TO#rsync:}" ;;
    *) echo "COPY_TO must start with rclone: or rsync:" >&2; return 1 ;;
  esac
}

case ${1:-} in
  --check) check; exit ;;
  '') ;;
  *) sed -n '2,13s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac

mkdir -p "$DIR"
exec 9> "$DIR/.lock"
flock -n 9 || stop 3 "SKIPPED: another run is busy"
trap 'stop 1 "FAILED at: $step"' EXIT
trap 'exit 1' INT TERM HUP
renice -n 19 $$ > /dev/null
ionice -c 3 -p $$
rm -rf -- "$DIR"/.notes-backup-work.??????   # left by a run that was killed; the lock says none is alive

for c in docker gpg gzip tar flock; do
  command -v "$c" > /dev/null || stop 2 "SETUP: $c is missing"
done
[ -r "$KEY" ] || stop 2 "SETUP: no public key at $KEY"
free=$(df -Pm "$DIR" | awk 'NR == 2 {print $4}')
[ "$free" -ge "$MIN_FREE_MB" ] || stop 5 "FAILED: only $free MB free, $MIN_FREE_MB needed"

work=$(mktemp -d "$DIR/.notes-backup-work.XXXXXX")

mkdir "$work/gnupg"
kinds=$(gpg --homedir "$work/gnupg" --batch --with-colons --show-keys "$KEY" 2> "$work/key.log" | cut -d: -f1) ||
  stop 2 "SETUP: gpg cannot read $KEY"
[[ $kinds != *sec* ]] || stop 2 "SETUP: $KEY is a private key; put only the public key here"
[[ $kinds == *pub* ]] || stop 2 "SETUP: no public key in $KEY"

step="database dump"
docker exec "$MONGO" mongosh LibreChat --quiet --eval \
  'db.getCollectionInfos({type: "collection"}).forEach(c => print(c.name))' \
  2> "$work/names.log" | sort > "$work/names"
collections=$(wc -l < "$work/names")
[ "$collections" -gt 0 ]
docker exec "$MONGO" nice -n 19 ionice -c 3 mongodump --db LibreChat --archive --gzip \
  --numParallelCollections 1 > "$work/mongo.archive.gz" 2> "$work/dump.log"
gzip -t "$work/mongo.archive.gz"
# mongodump says how many documents it wrote for each collection; every collection must be there.
step="database dump, collections missing"
sed -nE 's/.*done dumping `?LibreChat\.([^`]+)`? \(([0-9]+) documents?\)$/\1\t\2/p' "$work/dump.log" | sort > "$work/counts.tsv"
cut -f1 "$work/counts.tsv" | sort | comm -23 "$work/names" - > "$work/missing.log"
[ ! -s "$work/missing.log" ]
documents=$(awk -F '\t' '{n += $2} END {print n + 0}' "$work/counts.tsv")
[ "$documents" -gt 0 ]

step="file search dump"
# shellcheck disable=SC2016
docker exec "$VECTORS" sh -c 'nice -n 19 pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' \
  > "$work/vectors.pgdump" 2> "$work/vectors.log"
# Read it to the end: a dump that was cut short still has a good table of contents.
docker exec -i "$VECTORS" pg_restore -f /dev/null < "$work/vectors.pgdump" 2>> "$work/vectors.log"

step="user files"
# tar gives 1 when a file changed while it was read, which is fine on a live server.
# shellcheck disable=SC2086
tar -C "$ROOT" -czf "$work/files.tar.gz" -- $FILES 2> "$work/tar.log" || [ $? -eq 1 ]
gzip -t "$work/files.tar.gz"

step="encryption"
parts=(mongo.archive.gz counts.tsv vectors.pgdump files.tar.gz)
(cd "$work" && sha256sum "${parts[@]}" > SHA256SUMS)
tar -C "$work" -cf - "${parts[@]}" SHA256SUMS | gpg --homedir "$work/gnupg" --batch --quiet \
  --compress-algo none --recipient-file "$KEY" --encrypt --output "$work/$name" 2> "$work/gpg.log"
plain=$(cd "$work" && cat "${parts[@]}" | wc -c)
[ "$(stat -c %s "$work/$name")" -gt "$plain" ]
sync "$work/$name"
mv -n -- "$work/$name" "$DIR/$name"
[ -s "$DIR/$name" ]
rm -rf -- "$work"
work=

outside="not set"
if [ -n "$COPY_TO" ]; then
  if said=$(copy_outside 2>&1); then
    outside=done
    touch "$DIR/.copied"
  else
    outside=FAILED
    echo "$said" | tee "$DIR/last-failure.log" >&2
  fi
fi

step="removing old copies"
prune

trap - EXIT
log "$([ "$outside" = FAILED ] && echo 'COPY FAILED' || echo OK): $name," \
  "$(($(stat -c %s "$DIR/$name") / 1000000)) MB, $documents documents in $collections collections," \
  "$SECONDS s, $(copies | wc -l) copies here, outside: $outside"
[ "$outside" != FAILED ] || exit 4
