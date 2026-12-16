#!/usr/bin/env bash
# Install test for Reports on a local or server install (docker/openhands/reports_launcher.py),
# run by reports-image.yml with the images it built:
#
#   tests/report_sessions_install.sh <Reports image> <Roihu image>
#
# local/docker-compose.yml's Reports services in a scratch folder: two users, three reports,
# each in a container of its own. From each agent's shell (report_session_shell.sh, run with
# docker exec as the agent's user in the session's container) the other user's folder, the
# other report's folder, OmicsBase's secrets, the other containers, the app's services and the
# router's ports on the session's own network must be out of reach, and a skill planted in one
# session must be missing from the others. Then the whole path through reports-gate with an
# open link, that nothing answers without one (a launch ticket included), the caps, a stop and
# restart, "Use my own computer" and the idle stop. Start times go to the job summary, and
# memory at rest too when MEASURE_MEMORY is set (reports-image.yml, run by hand).
set -uo pipefail
image=$1 machine_image=$2
repo=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
summary=${GITHUB_STEP_SUMMARY:-/dev/stdout}
docker tag "$image" ghcr.io/0xmuluh/omicsbase-reports:sessions-test

A=aaaaaaaaaaaaaaaaaaaaaaaa B=bbbbbbbbbbbbbbbbbbbbbbbb C=cccccccccccccccccccccccc
A1=a1a1a1a1a1a1a1a1a1a1a1a1 A2=a2a2a2a2a2a2a2a2a2a2a2a2 B1=b1b1b1b1b1b1b1b1b1b1b1b1 B2=b2b2b2b2b2b2b2b2b2b2b2b2
secret=$(openssl rand -hex 32) auth_secret=$(openssl rand -hex 32) launcher_secret=$(openssl rand -hex 32)

cp "$repo/local/docker-compose.yml" "$repo/local/reports-gate.Caddyfile" "$work/"
cd "$work" || exit 1
# As install.sh makes them; the app makes report folders group-writable.
mkdir -p data/projects/users data/reports-link data/report-sessions
chmod 2775 data/projects data/projects/users
for ur in $A/$A1 $A/$A2 $B/$B1 $B/$B2; do
  mkdir -p "data/projects/users/$ur" && chmod 2775 "data/projects/users/${ur%/*}" "data/projects/users/$ur"
  echo "note of ${ur#*/}" > "data/projects/users/$ur/note-${ur#*/}.txt"
done
cat > .env <<EOF
OMICSBASE_VERSION=sessions-test
OMICSBASE_AUTH_SECRET=$auth_secret
OMICSBASE_LINK_SECRET=$secret
OMICSBASE_LAUNCHER_SECRET=$launcher_secret
MONGO_PASSWORD=unused
MEILI_MASTER_KEY=unused
RAG_DB_PASSWORD=unused
UID=$(id -u)
GID=$(id -g)
OMICSBASE_REPORTS_MAX_SESSIONS=3
OMICSBASE_REPORTS_SESSION_MEMORY=3g
OMICSBASE_REPORTS_SESSIONS_PER_USER=2
EOF
compose() { docker compose -p sessions "$@"; }

failed=0
check() {
  if eval "$2" >/dev/null 2>&1; then echo "ok    $1"; else echo "FAIL  $1"; failed=$((failed + 1)); fi
}
die() { echo "FAIL  $1"; failed=$((failed + 1)); exit 1; }
finish() {
  if [ "$failed" -ne 0 ]; then
    compose logs --no-color reports-launcher reports-link reports-gate 2>&1 | tail -n 200
    for h in $(docker ps -aq --filter label=org.omicsbase.session); do docker logs --tail 50 "$h" 2>&1; done
    docker inspect obs-machine >/dev/null 2>&1 && docker logs --tail 50 obs-machine 2>&1
  fi
  docker ps -aq --filter label=org.omicsbase.session | xargs -r docker rm -f >/dev/null 2>&1
  docker rm -f obs-machine >/dev/null 2>&1
  compose down -v --remove-orphans >/dev/null 2>&1
  docker network ls -q --filter label=org.omicsbase.session | xargs -r docker network rm >/dev/null 2>&1
  echo "$failed check(s) failed"
  exit $(( failed > 0 ))
}
trap finish EXIT

up=$(compose up -d reports-gate reports-launcher 2>&1) || die "the Reports services did not start: $up"
# Requests as the app makes them, from the app's network: reports-link has curl.
call() { compose exec -T reports-link curl -sS -H "Authorization: Bearer $1" -H "Content-Type: application/json" "${@:2}"; }
admin() { call "$secret" "http://reports-link:18096$1" "${@:2}"; }
launcher() { call "$launcher_secret" "http://reports-launcher:18097$1" "${@:2}"; }
code() { "$@" -o /dev/null -w '%{http_code}'; }
for _ in $(seq 90); do
  [ "$(code launcher /sessions -X DELETE 2>/dev/null)" = 404 ] && break
  sleep 1
done

# A session from the launcher; prints "<route> <container> <seconds until its page answers>".
start() {
  local t0 out route host up=false
  t0=$(date +%s.%N)
  out=$(launcher /sessions -d "{\"user\":\"$1\",\"report\":\"$2\"}")
  route=$(jq -r .route <<< "$out" 2>/dev/null)
  [ -n "$route" ] && [ "$route" != null ] || { echo "start $1/$2: $out" >&2; return 1; }
  for _ in $(seq 180); do
    up=$(admin "/routes/$route?user=$1" | jq -r .connected)
    [ "$up" = true ] && break
    sleep 1
  done
  [ "$up" = true ] || { echo "start $1/$2: the session's page did not answer in 180 s" >&2; return 1; }
  host=$(admin "/routes?user=$1" | jq -r --arg r "$route" '.routes[] | select(.route == $r) | .meta.host')
  echo "$route $host $(awk "BEGIN { printf \"%.1f\", $(date +%s.%N) - $t0 }")"
}
read -r rA1 hA1 sA1 < <(start $A $A1) || die "A1 did not start"
read -r rA2 hA2 sA2 < <(start $A $A2) || die "A2 did not start"
read -r rB1 hB1 sB1 < <(start $B $B1) || die "B1 did not start"
echo "started: A1 $hA1 in ${sA1} s, A2 $hA2 in ${sA2} s, B1 $hB1 in ${sB1} s"

ip_of() { docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$1"; }
net_ip() { docker inspect -f "{{(index .NetworkSettings.Networks \"$2\").IPAddress}}" "$1"; }
# The app's services by address (inside a session, the name "reports" is the session itself),
# and the router where a session meets it: its own network, which the router joins.
app="$(net_ip sessions-reports-launcher-1 sessions_default):18097 $(net_ip sessions-reports-link-1 sessions_default):18095 $(net_ip sessions-reports-link-1 sessions_default):18096"
router_here() { local r; r=$(net_ip sessions-reports-link-1 "$1"); echo "$r:18095 $r:18096 $(for p in $(seq 18100 18105); do printf '%s:%s ' "$r" "$p"; done)"; }
from_shell() {  # name, container, own report, other containers
  local others="" o out
  for o in $4; do others+=" $o $(ip_of "$o")"; done
  out=$(docker exec -i -e OWN="$3" -e OTHERS="$others" -e APP="$app $(router_here "$2")" "$2" \
    bash -s -- "$auth_secret" "$secret" "$launcher_secret" < "$repo/tests/report_session_shell.sh" 2>&1)
  sed -E "s/^(ok   |FAIL) /\1 $1: /" <<< "$out" | grep -v '^done$'
  failed=$((failed + $(grep -c '^FAIL' <<< "$out")))
  grep -qx done <<< "$out" || { echo "FAIL  $1: the checks did not finish"; failed=$((failed + 1)); }
}
from_shell A1 "$hA1" $A1 "$hA2 $hB1"
from_shell A2 "$hA2" $A2 "$hA1 $hB1"
from_shell B1 "$hB1" $B1 "$hA1 $hA2"
for h in "$hA1" "$hA2" "$hB1"; do
  check "$h: memory, processor and process limits" \
    "[ \"\$(docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}} {{.HostConfig.PidsLimit}}' $h)\" = '3221225472 2000000000 4096' ]"
done

# A skill, a plugin, a hook and a shell start-up line planted in A1 are in no other session.
docker exec "$hA1" bash -c 'for d in ~/.agents/skills ~/.openhands/skills ~/.openhands/microagents ~/.agents/plugins ~/.openhands/plugins; do
    mkdir -p "$d/planted" && printf -- "---\nname: planted\ndescription: planted\n---\nplanted\n" > "$d/planted/SKILL.md"
  done
  echo "{}" > ~/.openhands/hooks.json && echo planted > /tmp/planted && echo "echo planted" >> ~/.bashrc'
docker exec "$hA2" bash -c 'echo kept > ~/kept'
planted() { docker exec "$1" bash -c 'ls -d ~/.agents/*/planted ~/.openhands/*/planted ~/.openhands/hooks.json /tmp/planted 2>/dev/null; grep -s planted ~/.bashrc'; }
check "A1: what was planted is in A1's own home" '[ -n "$(planted $hA1)" ]'
check "A2: nothing planted in A1 is here" '[ -z "$(planted $hA2)" ]'
check "B1: nothing planted in A1 is here" '[ -z "$(planted $hB1)" ]'

# The whole path, as a browser takes it: the open link through reports-gate, then the session.
cookie() { curl -sS -D - -o /dev/null "$1" | tr -d '\r' | sed -n 's/^[Ss]et-[Cc]ookie: roihu_route=\([^;]*\).*/\1/p'; }
url=$(admin "/routes/$rA1/link" -X POST -d "{\"user\":\"$A\"}" | jq -r .url)
tA1=$(cookie "$url")
check "gate: A1's open link gives a route cookie" '[ -n "$tA1" ]'
check "gate: A1's page answers through the gate" \
  '[ "$(code curl -sS -H "Cookie: roihu_route=$tA1" http://localhost:3001/)" = 200 ]'
check "gate: A1's agent answers through the gate" \
  'curl -fsS -H "Cookie: roihu_route=$tA1" http://localhost:3001/api/conversations/count | grep -qx "[0-9][0-9]*"'
check "gate: the open link works once" '[ "$(code curl -sS "$url")" = 403 ]'
# The idle stop asks each agent how many conversations run; the agent server knows the filter
# (an unknown status is refused, so the filter is not ignored).
check "gate: A1's agent counts its running conversations" \
  'curl -fsS -H "Cookie: roihu_route=$tA1" "http://localhost:3001/api/conversations/count?status=running" | grep -qx "[0-9][0-9]*"'
check "gate: A1's agent refuses a status it does not know" \
  '[ "$(code curl -sS -H "Cookie: roihu_route=$tA1" "http://localhost:3001/api/conversations/count?status=nonsense")" = 422 ]'

# Nothing on this machine answers without a route: no shared Reports container, so a launch
# ticket signed with OmicsBase's secret, as the app made them for it, gets nothing.
ticket=$(docker run --rm --entrypoint /opt/agent-venv/bin/python -e S="$auth_secret" ghcr.io/0xmuluh/omicsbase-reports:sessions-test \
  -c "import jwt, os, time
print(jwt.encode({'sub': '$A', 'purpose': 'launch', 'project_id': '$A1', 'aud': 'omicsbase-openhands', 'iss': 'librechat',
                  'exp': int(time.time()) + 300}, os.environ['S'], algorithm='HS256'))")
check "gate: a launch ticket was made for the next checks" '[ -n "$ticket" ]'
for path in / /api/conversations/count "/api/omicsbase/session"; do
  check "gate: without a route nothing answers $path, with or without a ticket" \
    '[ "$(code curl -sS "http://localhost:3001$path")" = 401 ] &&
     [ "$(code curl -sS -H "Authorization: Bearer $ticket" "http://localhost:3001$path?ticket=$ticket")" = 401 ] &&
     [ "$(code curl -sS -H "Cookie: roihu_route=forged" -H "Authorization: Bearer $ticket" "http://localhost:3001$path")" = 401 ]'
done
check "no Reports container with every user's folders or OmicsBase's secret" \
  '[ -z "$(compose ps -aq reports 2>/dev/null)" ] &&
   ! docker ps -q | xargs -r docker inspect -f "{{.Name}} {{range .Mounts}}{{.Source}} {{end}}" |
       grep -v "^/sessions-reports-launcher-1 " | grep -qE "$work/data/projects(/users)?/? " &&
   ! docker ps -q | xargs -r docker inspect -f "{{range .Config.Env}}{{println .}}{{end}}" | grep -qF "$auth_secret"'

# One session per report, two per user, the cap of 3, a fixed template, and stops by the
# owner only.
check "launcher: a second session of a report is refused" \
  '[ "$(code launcher /sessions -d "{\"user\":\"$A\",\"report\":\"$A1\"}")" = 409 ]'
check "launcher: a user with two sessions gets no third" \
  'launcher /sessions -d "{\"user\":\"$A\",\"report\":\"$B2\"}" | jq -e ".code == \"user_full\""'
check "launcher: a fourth session is refused at the cap of 3" \
  'launcher /sessions -d "{\"user\":\"$B\",\"report\":\"$B2\"}" | jq -e ".code == \"full\""'
check "launcher: a request naming a path is refused" \
  '[ "$(code launcher /sessions -d "{\"user\":\"$B\",\"report\":\"../$A/$A1\"}")" = 400 ]'
check "launcher: the router's secret does not start sessions" \
  '[ "$(code call "$secret" http://reports-launcher:18097/sessions -d "{\"user\":\"$C\",\"report\":\"$B2\"}")" = 401 ]'
check "launcher: another user cannot stop A2" '[ "$(code launcher "/sessions/$rA2?user=$B" -X DELETE)" = 404 ]'

# Memory at rest, a minute after the last check; only when asked (reports-image.yml by hand).
memory=
if [ -n "${MEASURE_MEMORY:-}" ]; then
  sleep 60
  memory=$(docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' "$hA1" "$hA2" "$hB1")
fi

# Stop A2 and start it again: its home and folder stay, still without anything from A1.
check "launcher: A2 stops, with its network" \
  '[ "$(code launcher "/sessions/$rA2?user=$A" -X DELETE)" = 204 ] && ! docker inspect "$hA2" && ! docker network inspect "$hA2"'
read -r rA2 hA2 sA2b < <(start $A $A2) || die "A2 did not start again"
check "A2 again: its home kept its files" '[ "$(docker exec "$hA2" cat /home/openhands/kept)" = kept ]'
check "A2 again: nothing planted in A1 is here" '[ -z "$(planted $hA2)" ]'
check "A2 again: its report folder kept the agent's file" 'docker exec "$hA2" test -e "/projects/$A2/agent-wrote-this"'

# "Use my own computer": a machine that waits for this install to dial in.
docker run -d --name obs-machine --network sessions_default "$machine_image" serve --address obs-machine >/dev/null
pairing=
for _ in $(seq 60); do
  pairing=$(docker logs obs-machine 2>&1 | grep -o '^omicsbase-machine:[A-Za-z0-9_-]*' | head -1)
  [ -n "$pairing" ] && break
  sleep 1
done
rC=$(admin /links -X POST -d "{\"user\":\"$C\",\"pairing\":\"$pairing\"}" | jq -r .route)
up=false
for _ in $(seq 180); do
  up=$(admin "/routes/$rC?user=$C" | jq -r .connected)
  [ "$up" = true ] && break
  sleep 1
done
check "own computer: the linked machine answers" '[ "$up" = true ]'
tC=$(cookie "$(admin "/routes/$rC/link" -X POST -d "{\"user\":\"$C\"}" | jq -r .url)")
check "own computer: its agent answers through the gate" \
  'curl -fsS -H "Cookie: roihu_route=$tC" http://localhost:3001/api/conversations/count | grep -qx "[0-9][0-9]*"'

# The linked machine's tunnel listens on the app's network only, not where sessions meet the
# router.
rA1ip=$(net_ip sessions-reports-link-1 "$hA1")
check "own computer: A1's session cannot reach any tunnel of the router" \
  "docker exec $hA1 bash -c 'for p in \$(seq 18100 18109); do ! curl -s -m 2 -o /dev/null http://$rA1ip:\$p/ || exit 1; done'"

# The idle stop: the launcher again, with one idle minute; nobody uses the sessions now.
echo OMICSBASE_REPORTS_IDLE_MINUTES=1 >> .env
compose up -d reports-launcher >/dev/null 2>&1
gone=false
for _ in $(seq 48); do
  if [ -z "$(docker ps -aq --filter label=org.omicsbase.session)" ] &&
     [ -z "$(docker network ls -q --filter label=org.omicsbase.session)" ]; then
    gone=true
    break
  fi
  sleep 5
done
check "launcher: idle sessions stop, with their networks and routes" \
  '[ "$gone" = true ] && [ "$(admin /containers | jq ".routes | length")" = 0 ]'
check "own computer: the linked machine stays" '[ "$(admin "/routes/$rC?user=$C" | jq -r .connected)" = true ]'

{
  echo "### Reports sessions, one container per report"
  echo
  echo "Start, from the request to the launcher until the session's page answers: A1 ${sA1} s, A2 ${sA2} s, B1 ${sB1} s, A2 again ${sA2b} s."
  if [ -n "$memory" ]; then
    echo
    echo "Memory at rest, a minute after the checks (\`docker stats\`):"
    echo
    echo '```'
    echo "$memory"
    echo '```'
  fi
} >> "$summary"
[ -z "$memory" ] || echo "$memory"
