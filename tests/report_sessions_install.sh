#!/usr/bin/env bash
# Install test for Reports on a local or server install (docker/openhands/reports_launcher.py),
# run by reports-image.yml with the images it built:
#
#   tests/report_sessions_install.sh <Reports image> <Roihu image>
#
# local/docker-compose.yml's Reports services in a scratch folder: two users, four reports,
# each in a container of its own. From each agent's shell (report_session_shell.sh, run with
# docker exec as the agent's user in the session's container) the other user's folder, the
# other report's folder, OmicsBase's secrets, the other containers, the app's services and the
# router's ports on the session's own network must be out of reach, and a skill planted in one
# session must be missing from the others. Then the whole path through reports-gate with an
# open link, three reports of one user open in three tabs of one browser (one cookie jar, each
# tab reaching its own container), that nothing answers without a route (a launch ticket
# included) or to another site's page, that a page the agent wrote opens sandboxed, the caps,
# a stop that leaves the other tabs working and a restart, "Use my own computer", a stopped
# launcher, the idle stop, with an add-on in the router that writes down what it is told from
# there on, and a sealed session with an install's model proxy. Start times go to the job summary,
# and memory at rest too when MEASURE_MEMORY is set (reports-image.yml, run by hand).
set -uo pipefail
image=$1 machine_image=$2
repo=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
summary=${GITHUB_STEP_SUMMARY:-/dev/stdout}
docker tag "$image" ghcr.io/0xmuluh/omicsbase-reports:sessions-test

A=aaaaaaaaaaaaaaaaaaaaaaaa B=bbbbbbbbbbbbbbbbbbbbbbbb C=cccccccccccccccccccccccc
A1=a1a1a1a1a1a1a1a1a1a1a1a1 A2=a2a2a2a2a2a2a2a2a2a2a2a2 A3=a3a3a3a3a3a3a3a3a3a3a3a3 B1=b1b1b1b1b1b1b1b1b1b1b1b1 B2=b2b2b2b2b2b2b2b2b2b2b2b2
secret=$(openssl rand -hex 32) auth_secret=$(openssl rand -hex 32) launcher_secret=$(openssl rand -hex 32)

cp "$repo/local/docker-compose.yml" "$repo/local/reports-gate.Caddyfile" "$work/"
cd "$work" || exit 1
# As install.sh makes them; the app makes report folders group-writable.
mkdir -p data/projects/users data/reports-link data/report-sessions
chmod 700 data
chmod 2770 data/projects data/projects/users
for ur in $A/$A1 $A/$A2 $A/$A3 $B/$B1 $B/$B2; do
  mkdir -p "data/projects/users/$ur" && chmod 2775 "data/projects/users/${ur%/*}" "data/projects/users/$ur"
  echo "note of ${ur#*/}" > "data/projects/users/$ur/note-${ur#*/}.txt"
done
cat > .env <<EOF
OMICSBASE_VERSION=sessions-test
OMICSBASE_AUTH_SECRET=$auth_secret
OMICSBASE_ENGINE_SECRET=unused
OMICSBASE_LINK_SECRET=$secret
OMICSBASE_LAUNCHER_SECRET=$launcher_secret
MONGO_PASSWORD=unused
MEILI_MASTER_KEY=unused
RAG_DB_PASSWORD=unused
UID=$(id -u)
GID=$(id -g)
OMICSBASE_REPORTS_MAX_SESSIONS=4
OMICSBASE_REPORTS_SESSION_MEMORY=3g
OMICSBASE_REPORTS_SESSIONS_PER_USER=3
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
launcher_ready() {
  for _ in $(seq 90); do
    [ "$(code launcher /sessions -X DELETE 2>/dev/null)" = 404 ] && break
    sleep 1
  done
}
launcher_ready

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
read -r rA3 hA3 sA3 < <(start $A $A3) || die "A3 did not start"
read -r rB1 hB1 sB1 < <(start $B $B1) || die "B1 did not start"
echo "started: A1 $hA1 in ${sA1} s, A2 $hA2 in ${sA2} s, A3 $hA3 in ${sA3} s, B1 $hB1 in ${sB1} s"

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
# Without the router's address on a session's network, the refusals below would test nothing.
for h in "$hA1" "$hA2" "$hB1"; do
  check "$h: the router has an address on this session's network" "[ -n \"\$(net_ip sessions-reports-link-1 $h)\" ]"
done
from_shell A1 "$hA1" $A1 "$hA2 $hA3 $hB1"
from_shell A2 "$hA2" $A2 "$hA1 $hB1"
from_shell B1 "$hB1" $B1 "$hA1 $hA2"
for h in "$hA1" "$hA2" "$hA3" "$hB1"; do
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
cookie() { curl -sS -D - -o /dev/null "$1" | tr -d '\r' | sed -n 's/^[Ss]et-[Cc]ookie: __Host-roihu_route_[a-f0-9]*=\([^;]*\).*/\1/p'; }
url=$(admin "/routes/$rA1/link" -X POST -d "{\"user\":\"$A\"}" | jq -r .url)
tA1=$(cookie "$url")
check "gate: A1's open link gives a cookie for A1's route" '[ -n "$tA1" ]'
check "gate: A1's page answers through the gate" \
  '[ "$(code curl -sS -H "Cookie: __Host-roihu_route_$rA1=$tA1" http://localhost:3001/)" = 200 ]'
check "gate: A1's agent answers through the gate" \
  'curl -fsS -H "Cookie: __Host-roihu_route_$rA1=$tA1" http://localhost:3001/api/conversations/count | grep -qx "[0-9][0-9]*"'
check "gate: the open link works once" '[ "$(code curl -sS "$url")" = 403 ]'
# The idle stop asks each agent how many conversations run; the agent server knows the filter
# (an unknown status is refused, so the filter is not ignored).
check "gate: A1's agent counts its running conversations" \
  'curl -fsS -H "Cookie: __Host-roihu_route_$rA1=$tA1" "http://localhost:3001/api/conversations/count?status=running" | grep -qx "[0-9][0-9]*"'
check "gate: A1's agent refuses a status it does not know" \
  '[ "$(code curl -sS -H "Cookie: __Host-roihu_route_$rA1=$tA1" "http://localhost:3001/api/conversations/count?status=nonsense")" = 422 ]'
check "gate: the app's pre-flight checks are answered for the app only" \
  'curl -sS -o /dev/null -D - -X OPTIONS -H "Origin: http://localhost:3080" -H "Access-Control-Request-Method: POST" \
     http://localhost:3001/api/omicsbase/session | tr -d "\r" | grep -qx "Access-Control-Allow-Origin: http://localhost:3080"'

# Launch tickets, signed with OmicsBase's secret as the app makes them, for A1 and A2.
tickets=$(docker run --rm --entrypoint /opt/agent-venv/bin/python -e S="$auth_secret" ghcr.io/0xmuluh/omicsbase-reports:sessions-test \
  -c "import jwt, os, time
for report in ('$A1', '$A2'):
    print(jwt.encode({'sub': '$A', 'purpose': 'launch', 'project_id': report, 'aud': 'omicsbase-openhands', 'iss': 'librechat',
                      'exp': int(time.time()) + 300}, os.environ['S'], algorithm='HS256'))")
ticket=$(sed -n 1p <<< "$tickets") ticketA2=$(sed -n 2p <<< "$tickets")
check "gate: launch tickets were made for the next checks" '[ -n "$ticket" ] && [ -n "$ticketA2" ]'

# Three reports of one user open in three tabs of one browser: one cookie jar. Each tab's
# requests reach its own report's container: the Reports page's own calls (at /r/<route>,
# its backend's address) and the app's and the report viewer's (by report id, launch ticket or
# the page they come from). Each report's note is in its own container only, so the note
# answers only where the request landed.
jar=$work/jar
open_tab() { code curl -sS -b "$jar" -c "$jar" "$(admin "/routes/$1/link" -X POST -d "{\"user\":\"$A\"}" | jq -r .url)"; }
in_jar() { curl -sS -b "$jar" "${@:2}" "http://localhost:3001$1"; }
note() { echo "note of $1"; }
tab() { in_jar "/r/$1/api/omicsbase/report/default/file/note-$2.txt" -f; }  # route, report
check "tabs: A1 opens" '[ "$(open_tab $rA1)" = 200 ]'
check "tabs: A1's tab reaches A1" '[ "$(tab $rA1 $A1)" = "$(note $A1)" ]'
check "tabs: A2 opens in a second tab" '[ "$(open_tab $rA2)" = 200 ]'
sleep 1  # cookies carry the second they were made: A3's is the newest
check "tabs: A3 opens in a third tab" '[ "$(open_tab $rA3)" = 200 ]'
check "tabs: the browser holds a cookie per route" \
  '[ "$(grep -cE "__Host-roihu_route_($rA1|$rA2|$rA3)\s" "$jar")" = 3 ]'
for t in "A1 $rA1 $A1" "A2 $rA2 $A2" "A3 $rA3 $A3"; do
  read -r name route report <<< "$t"
  check "tabs: $name's tab still reaches $name, with the others open" '[ "$(tab $route $report)" = "$(note $report)" ]'
done
check "tabs: A1's tab does not land in A2's container" \
  '[ "$(code in_jar "/r/$rA1/api/omicsbase/report/default/file/note-$A2.txt")" = 404 ]'
check "tabs: the app's call for a report reaches that report" \
  '[ "$(in_jar "/api/omicsbase/report/$A2/file/note-$A2.txt" -f)" = "$(note $A2)" ] &&
   [ "$(in_jar "/api/omicsbase/report/$A1/file/note-$A1.txt" -f)" = "$(note $A1)" ]'
check "tabs: the app's call with a launch ticket reaches the ticket's report" \
  '[ "$(in_jar "/api/omicsbase/report/default/file/note-$A2.txt" -f -H "Authorization: Bearer $ticketA2")" = "$(note $A2)" ] &&
   [ "$(in_jar "/api/omicsbase/report/default/file/note-$A1.txt" -f -H "Authorization: Bearer $ticket")" = "$(note $A1)" ]'
check "tabs: what a report page loads reaches that page's report" \
  '[ "$(in_jar "/api/omicsbase/report/default/file/note-$A1.txt" -f -H "Referer: http://localhost:3001/api/omicsbase/report/$A1/")" = "$(note $A1)" ]'
check "tabs: each tab's page loads, reloaded too" \
  '[ "$(code in_jar /r/$rA1/)" = 200 ] && [ "$(code in_jar /)" = 200 ]'
# Requests from elsewhere, and pages the agent wrote: what a browser sends, through the gate.
site=/api/omicsbase/report/$A1/site
docker exec "$hA1" bash -c "mkdir -p /projects/$A1/_site && cd /projects/$A1/_site && echo '<html><head></head><img src=x>' > index.html &&
  echo 'body {}' > site.css && printf '%%PDF-1.4' > paper.pdf"
answer() { in_jar "$1" -o /dev/null -D - "${@:2}" | tr -d '\r'; }
check "gate: only the app and the Reports page may call a session" \
  '[ "$(code in_jar "$site/site.css" -H "Origin: http://localhost:3080")" = 200 ] &&
   [ "$(code in_jar "$site/site.css" -H "Origin: http://localhost:3001")" = 200 ] &&
   [ "$(code in_jar "$site/site.css" -H "Origin: http://localhost:5173")" = 403 ] &&
   [ "$(code in_jar "$site/site.css" -H "Origin: null")" = 403 ]'
page=$(answer "$site/index.html" -H "Sec-Fetch-Dest: iframe" | sed -n 's/^[Ll]ocation: //p')
check "gate: a report opens at an address of its own" '[[ "$page" == /roihu/files/*"$site/index.html" ]]'
check "gate: its styles load from there without a cookie" \
  '[ "$(curl -fsS -H "Origin: null" "http://localhost:3001${page%index.html}site.css")" = "body {}" ]'
check "gate: it runs sandboxed" \
  'curl -fsS -o /dev/null -D - "http://localhost:3001$page" | grep -qi "^content-security-policy: sandbox allow-scripts" &&
   ! curl -fsS -o /dev/null -D - "http://localhost:3001$page" | grep -qi "allow-same-origin"'
check "gate: a PDF does not, as browsers would not show it" \
  '[ "$(curl -fsS -o /dev/null -D - "http://localhost:3001${page%index.html}paper.pdf" | tr -d "\r" | grep -ci "^content-type: application/pdf\|^content-security-policy")" = 1 ]'
check "gate: that address opens nothing else of the session" \
  '[ "$(code curl -sS "http://localhost:3001${page%"$site"/*}/api/conversations/count")" = 401 ]'
check "gate: the report viewer is not sandboxed" \
  '[ "$(code in_jar "/api/omicsbase/report/$A1")" = 200 ] &&
   ! answer "/api/omicsbase/report/$A1" | grep -qi "^content-security-policy"'
tokA1=$(awk -v n="__Host-roihu_route_$rA1" '$6 == n { print $7 }' "$jar")
check "tabs: another user's route is refused" '[ "$(code in_jar "/r/$rB1/api/conversations/count")" = 401 ]'
check "tabs: a made-up route is refused" '[ "$(code in_jar /r/0123456789abcdef/api/conversations/count)" = 401 ]'
check "tabs: no cookie, a forged one, or A1's under B1's name opens nothing" \
  '[ "$(code curl -sS "http://localhost:3001/r/$rA1/api/conversations/count")" = 401 ] &&
   [ "$(code curl -sS -H "Cookie: __Host-roihu_route_$rB1=forged" "http://localhost:3001/r/$rB1/api/conversations/count")" = 401 ] &&
   [ -n "$tokA1" ] && [ "$(code curl -sS -H "Cookie: __Host-roihu_route_$rB1=$tokA1" "http://localhost:3001/r/$rB1/api/conversations/count")" = 401 ]'

check "tabs: a request that names no route goes to the newest, A3" \
  '[ "$(in_jar /api/omicsbase/report/default/file/note-$A3.txt -f)" = "$(note $A3)" ]'
check "tabs: the route in the path wins over the page it comes from" \
  '[ "$(in_jar "/r/$rA1/api/omicsbase/report/default/file/note-$A1.txt" -f -H "Referer: http://localhost:3001/r/$rA2/")" = "$(note $A1)" ]'

# The router restarted with sessions open (as after a reboot): it is still connected to each
# session's network, and must come back on the app's network only.
compose restart reports-link >/dev/null 2>&1
back=false
for _ in $(seq 90); do
  [ "$(tab $rA1 $A1 2>/dev/null)" = "$(note $A1)" ] && back=true && break
  sleep 1
done
check "router restart: the gate reaches it again, and each tab its own report" \
  '[ "$back" = true ] && [ "$(tab $rA3 $A3)" = "$(note $A3)" ] && [ "$(tab $rA2 $A2)" = "$(note $A2)" ]'
check "router restart: it listens at its address on the app's network" \
  'compose logs --no-color reports-link 2>&1 | grep "listening on" | tail -1 | grep -qF "listening on $(net_ip sessions-reports-link-1 sessions_default),"'
# The router's address on A1's network must be known, or the refusals below test nothing.
check "router restart: A1's session still cannot reach the router's ports on its own network" \
  '[ -n "$(net_ip sessions-reports-link-1 "$hA1")" ] &&
   docker exec "$hA1" bash -c "for t in $(router_here "$hA1"); do ! curl -s -m 2 -o /dev/null http://\$t/ || exit 1; done"'

# Nothing on this machine answers without a route: no shared Reports container, so a launch
# ticket gets nothing.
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

# One session per report, three per user, the cap of 4, a fixed template, and stops by the
# owner only.
check "launcher: a second session of a report is refused" \
  '[ "$(code launcher /sessions -d "{\"user\":\"$A\",\"report\":\"$A1\"}")" = 409 ]'
check "launcher: a user with three sessions gets no fourth" \
  'launcher /sessions -d "{\"user\":\"$A\",\"report\":\"$B2\"}" | jq -e ".code == \"user_full\""'
check "launcher: a fifth session is refused at the cap of 4" \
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
  memory=$(docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' "$hA1" "$hA2" "$hA3" "$hB1")
fi

# Stop A2 and start it again: its home and folder stay, still without anything from A1.
check "launcher: A2 stops, with its network" \
  '[ "$(code launcher "/sessions/$rA2?user=$A" -X DELETE)" = 204 ] && ! docker inspect "$hA2" && ! docker network inspect "$hA2"'
# The other tabs keep their sessions; A2's tab gets nothing. The app then calls the close page,
# which drops the ended route's cookie only.
check "tabs: with A2 stopped, A1's and A3's tabs still reach their own" \
  '[ "$(tab $rA1 $A1)" = "$(note $A1)" ] && [ "$(tab $rA3 $A3)" = "$(note $A3)" ] && [ "$(code in_jar /)" = 200 ]'
check "tabs: A2's tab reaches nothing" '[ "$(code in_jar "/r/$rA2/api/conversations/count")" = 401 ]'
check "tabs: the close page drops A2's cookie and keeps A1's and A3's" \
  '[ "$(code curl -sS -b "$jar" -c "$jar" http://localhost:3001/roihu/close)" = 200 ] &&
   ! grep -q "__Host-roihu_route_$rA2" "$jar" && [ "$(grep -cE "__Host-roihu_route_($rA1|$rA3)\s" "$jar")" = 2 ] &&
   [ "$(tab $rA1 $A1)" = "$(note $A1)" ]'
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
  'curl -fsS -H "Cookie: __Host-roihu_route_$rC=$tC" http://localhost:3001/api/conversations/count | grep -qx "[0-9][0-9]*"'
check "own computer: its agent answers at its route's address, as the Reports page calls it" \
  'curl -fsS -H "Cookie: __Host-roihu_route_$rC=$tC" "http://localhost:3001/r/$rC/api/conversations/count" | grep -qx "[0-9][0-9]*"'

# The linked machine's tunnel listens on the app's network only, not where sessions meet the
# router.
rA1ip=$(net_ip sessions-reports-link-1 "$hA1")
check "own computer: A1's session cannot reach any tunnel of the router" \
  "docker exec $hA1 bash -c 'for p in \$(seq 18100 18109); do ! curl -s -m 2 -o /dev/null http://$rA1ip:\$p/ || exit 1; done'"

# When the launcher stops (an update, docker compose down) it ends every session first.
no_sessions() {
  [ -z "$(docker ps -aq --filter label=org.omicsbase.session)" ] &&
    [ -z "$(docker network ls -q --filter label=org.omicsbase.session)" ]
}
compose stop reports-launcher >/dev/null 2>&1
check "launcher: when it stops, every session ends with its network" no_sessions

# An add-on for the router (the docstring of roihu_router.py), installed as a package is: it
# writes down each event, and whether a session that is about to end still answers it.
mkdir -p addon/probe-1.dist-info
printf 'Metadata-Version: 2.1\nName: probe\nVersion: 1\n' > addon/probe-1.dist-info/METADATA
printf '[omicsbase.reports-link]\nprobe = probe\n' > addon/probe-1.dist-info/entry_points.txt
cat > addon/probe.py <<'EOF'
import json


def register(ctx):
    def write(event, fields):
        if event == "session.ending":
            fields["answers"] = ctx.session_get(fields["route"], "/api/conversations/count", 1000)[0]
        with open(ctx.state_dir / "events.jsonl", "a") as f:
            f.write(json.dumps({"event": event, **fields}) + "\n")
    ctx.add_event_sink(write)
EOF
cat > docker-compose.override.yml <<EOF
services:
  reports-link:
    environment:
      PYTHONPATH: /addon
    volumes:
      - ./addon:/addon:ro
EOF
told() { jq -c "select(.route == \"$1\" and (.event == \"request\") == $2) | $3" data/reports-link/events.jsonl | tr -d '\n'; }

# The idle stop: the launcher again, with one idle minute, a session whose container ends by
# itself, and one nobody uses after its first page.
echo OMICSBASE_REPORTS_IDLE_MINUTES=1 >> .env
compose up -d reports-link reports-launcher >/dev/null 2>&1
launcher_ready
read -r rA2 hA2 _ < <(start $A $A2) || die "A2 did not start a third time"
docker kill "$hA2" >/dev/null
read -r rA1 hA1 _ < <(start $A $A1) || die "A1 did not start again"
tA1=$(cookie "$(admin "/routes/$rA1/link" -X POST -d "{\"user\":\"$A\"}" | jq -r .url)")
check "add-on: with it in the router, A1's agent answers through the gate" \
  'curl -fsS -H "Cookie: __Host-roihu_route_$rA1=$tA1" "http://localhost:3001/r/$rA1/api/conversations/count?token=in-the-query" | grep -qx "[0-9][0-9]*"'
gone=false
for _ in $(seq 48); do
  no_sessions && gone=true && break
  sleep 5
done
check "launcher: idle sessions stop, with their networks and routes" \
  '[ "$gone" = true ] && [ "$(admin /containers | jq ".routes | length")" = 0 ]'
ends='[.event, .reason, .answers]'
check "add-on: it hears of an idle stop while the session still answers, and then of its end" \
  '[ "$(told $rA1 false "$ends")" = "[\"session.created\",null,null][\"session.ending\",\"idle\",200][\"session.ended\",\"idle\",null]" ]'
check "add-on: it hears of a container that ended by itself" \
  '[ "$(told $rA2 false "$ends")" = "[\"session.created\",null,null][\"session.ended\",\"ended\",null]" ]'
check "add-on: it hears of the browser's request, without the query or a token" \
  '[ "$(told $rA1 true "[.method, .path, .file, .user, .report]")" = "[\"GET\",\"/api/conversations/count\",null,\"$A\",\"$A1\"]" ] &&
   [ -n "$tA1" ] && ! grep -qF -e in-the-query -e "$tA1" data/reports-link/events.jsonl'
check "own computer: the linked machine stays" '[ "$(admin "/routes/$rC?user=$C" | jq -r .connected)" = true ]'

# Sealed sessions: no way out but the named service, here a stand-in for an install's model
# proxy that answers one file.
cat >> docker-compose.override.yml <<EOF
  models:
    image: ghcr.io/0xmuluh/omicsbase-reports:sessions-test
    entrypoint: [sh, -c, "mkdir -p /tmp/w/anthropic/v1 && echo lent > /tmp/w/anthropic/v1/models && cd /tmp/w && exec python3 -m http.server 8900"]
  reports-launcher:
    environment:
      OMICSBASE_REPORTS_IDLE_MINUTES: "30"
      OMICSBASE_SESSION_INTERNAL: "1"
      OMICSBASE_SESSION_SERVICES: models
      OMICSBASE_SESSION_MODELS_URL: http://models:8900
EOF
compose up -d models reports-launcher >/dev/null 2>&1
launcher_ready
read -r rA1 hA1 _ < <(start $A $A1) || die "the sealed A1 did not start"
inside() { docker exec "$hA1" bash -c "$1"; }
check "sealed: the session's network is internal, without IPv6 and without an address on the server" \
  '[ "$(docker network inspect -f "{{.Internal}} {{.EnableIPv6}} {{index .Options \"com.docker.network.bridge.gateway_mode_ipv4\"}}" "$hA1")" = "true false isolated" ] &&
   [ -z "$(ip -4 -o addr show "br-$(docker network inspect -f "{{.Id}}" "$hA1" | cut -c1-12)")" ]'
check "sealed: the session has no route out" 'inside "! grep -qP \"^\S+\t00000000\t\" /proc/net/route"'
check "sealed: the internet is out of reach, by name and by address" \
  'inside "! curl -s -m 5 -o /dev/null https://pypi.org/simple/ && ! curl -s -m 5 -o /dev/null http://1.1.1.1/"'
check "sealed: the app's services are out of reach" \
  'inside "for t in $(net_ip sessions-reports-launcher-1 sessions_default):18097 $(net_ip sessions-reports-link-1 sessions_default):18095; do ! curl -s -m 3 -o /dev/null http://\$t/ || exit 1; done"'
check "sealed: the named service answers" 'inside "curl -fsS -m 5 http://models:8900/anthropic/v1/models" | grep -qx lent'
mac() { openssl dgst -sha256 -hmac "$1" -r | cut -d' ' -f1; }
own_key="$A.$A1.$(printf 'reports-models:%s.%s' $A $A1 | mac "$launcher_secret")"
key="$A.$A1.$(printf agents | mac "$own_key")"
models='http://127.0.0.1:${OMICSBASE_GATEWAY_PORT}/models/anthropic/v1/models'
check "models: the key agents get reaches the install's model proxy" \
  'inside "curl -fsS -m 10 -H \"x-api-key: $key\" $models" | grep -qx lent'
refused() { [ "$(inside "curl -sS -m 10 -o /dev/null -w \"%{http_code}\" -H \"x-api-key: $1\" $models")" = 401 ]; }
check "models: any other key is refused in the session, the report's own for the install too" \
  'refused sk-someone && refused "$own_key"'
check "models: the agent server does not have the report's key for the install" \
  'inside "for p in /proc/[0-9]*; do grep -qaz \"^1800[0]\$\" \$p/cmdline || continue; found=1; ! grep -qa SESSION_MODELS_KEY \$p/environ || exit 1; done; [ -n \"\$found\" ]"'
# Docker does not start a container again while a network it was on is gone.
docker kill sessions-models-1 >/dev/null
launcher "/sessions/$rA1?user=$A" -X DELETE >/dev/null
check "sealed: a service that was down while the session ended starts again" \
  '! docker network inspect "$hA1" && docker start sessions-models-1'
check "add-on: it hears of a stop by the user" \
  '[ "$(told $rA1 false "$ends")" = "[\"session.created\",null,null][\"session.ending\",\"stopped\",200][\"session.ended\",\"stopped\",null]" ]'
read -r rA1 hA1 _ < <(start $A $A1) || die "the sealed A1 did not start again"
compose down >/dev/null 2>&1
check "sealed: docker compose down ends the session and leaves no network" no_sessions

{
  echo "### Reports sessions, one container per report"
  echo
  echo "Start, from the request to the launcher until the session's page answers: A1 ${sA1} s, A2 ${sA2} s, A3 ${sA3} s, B1 ${sB1} s, A2 again ${sA2b} s."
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
