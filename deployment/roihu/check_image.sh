#!/usr/bin/env bash
# Check a Reports image before pushing it, on the machine that built it (Docker):
#
#   deployment/roihu/check_image.sh <reports image> [<engine image it was built on> [<skills>]]
#
# The engine image defaults to ENGINE_IMAGE in .github/workflows/reports-image.yml; skills is a
# comma list of folders in /opt/omicsbase/skills, by default scientific-report-writing.
#
# - the analysis Python /opt/venv is byte for byte the engine image's (file checksums and
#   pip freeze), and `pip check` passes in it and in the agent venv /opt/agent-venv;
# - R reports Bioconductor 3.24, Quarto is the Dockerfile's QUARTO_VERSION and every
#   expected skill has its SKILL.md;
# - the Roihu entrypoint starts the agent server, automation and the gateway from the
#   agent venv, the agent server keeps /opt/venv first on PATH for the agent's shells,
#   and the session key is enforced;
# - the local install's entrypoint gives no sudo, runs with umask 0002 and serves the page
#   while nothing in /opt/agent-canvas is writable by the agent's user.
# Prints one line per check and exits non-zero if any fails.
set -uo pipefail
image=${1:?reports image}
engine=${2:-$(sed -n 's/^  ENGINE_IMAGE: //p' .github/workflows/reports-image.yml)}
skills=${3:-scientific-report-writing}
fails=0
ok() { echo "ok    $1"; }
bad() { echo "FAIL  $1"; fails=$((fails + 1)); }
in_image() { local img=$1; shift; docker run --rm --user 0 --entrypoint bash "$img" -c "$*"; }

venv_sum='cd /opt/venv && { find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum; find . -type l -printf "%p -> %l\n" | LC_ALL=C sort; } | sha256sum'
a=$(in_image "$engine" "$venv_sum") b=$(in_image "$image" "$venv_sum")
[ -n "$a" ] && [ "$a" = "$b" ] && ok "/opt/venv files identical to the engine's" || bad "/opt/venv files differ from the engine's"
if diff <(in_image "$engine" /opt/venv/bin/pip freeze) <(in_image "$image" /opt/venv/bin/pip freeze); then
  ok "/opt/venv pip freeze identical to the engine's"
else
  bad "/opt/venv pip freeze differs from the engine's (diff above)"
fi
for v in /opt/venv /opt/agent-venv; do
  out=$(in_image "$image" "$v/bin/pip check" 2>&1) && ok "pip check $v" || { echo "$out"; bad "pip check $v"; }
done

want=$(sed -n 's/^ARG QUARTO_VERSION=//p' docker/openhands/Dockerfile)
quarto=$(in_image "$image" "quarto --version" 2>&1)
[ "$quarto" = "$want" ] && ok "Quarto $quarto" || bad "Quarto is $quarto, not $want"
for skill in ${skills//,/ }; do
  in_image "$image" "test -f /opt/omicsbase/skills/$skill/SKILL.md" \
    && ok "$skill skill in /opt/omicsbase/skills" || bad "$skill skill missing"
done

bioc=$(docker run --rm --entrypoint Rscript "$image" -e 'cat(R.version.string, "| Bioconductor", as.character(BiocManager::version()))' 2>&1)
case "$bioc" in *"Bioconductor 3.24") ok "$bioc" ;; *) echo "$bioc"; bad "R does not report Bioconductor 3.24" ;; esac

key=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
name=reports-check-$$
trap 'docker rm -f "$name" >/dev/null 2>&1' EXIT
docker run -d --name "$name" --entrypoint tini \
  -e PORT=8000 -e AGENT_SERVER_PORT=18000 -e AUTOMATION_PORT=18001 \
  -e OMICSBASE_GATEWAY_PORT=18002 -e VSCODE_PORT=18002 -e OH_ENABLE_VSCODE=false \
  -e AGENT_CANVAS_BASE_PATH=/ -e OH_SESSION_API_KEYS_0="$key" \
  -e AGENT_CANVAS_DISABLE_TELEMETRY=1 -e VITE_DO_NOT_TRACK=1 -e DO_NOT_TRACK=1 \
  "$image" -- /opt/agent-canvas/entrypoint.roihu.sh >/dev/null
code() { docker exec "$name" curl -s -o /dev/null -w '%{http_code}' "$@"; }
for _ in $(seq 90); do
  [ "$(code http://127.0.0.1:18002/api/omicsbase/health)" = 200 ] \
    && [ "$(code -H "X-Session-API-Key: $key" http://127.0.0.1:8000/api/settings)" = 200 ] \
    && [ "$(code -H "X-Session-API-Key: $key" http://127.0.0.1:8000/api/automation/v1)" = 200 ] && break
  sleep 2
done
[ "$(code http://127.0.0.1:18002/api/omicsbase/health)" = 200 ] && ok "gateway answers" || bad "gateway does not answer"
[ "$(code -H "X-Session-API-Key: $key" http://127.0.0.1:8000/api/settings)" = 200 ] && ok "agent server answers with the key" || bad "agent server does not answer with the key"
[ "$(code http://127.0.0.1:8000/api/settings)" = 401 ] && ok "agent server refuses requests without the key" || bad "agent server answers without the key"
# The automation list, as the Reports page asks for it.
auto=$(code -H "X-Session-API-Key: $key" http://127.0.0.1:8000/api/automation/v1)
[ "$auto" = 200 ] && ok "automation answers" || bad "automation does not answer (HTTP $auto)"
procs=$(docker exec "$name" ps -eo args | grep -E 'openhands\.agent_server|openhands\.automation\.app|gateway\.app' | grep -v grep)
echo "$procs"
for p in 'openhands\.agent_server' 'openhands\.automation\.app' 'gateway\.app'; do grep -q "$p" <<<"$procs" || procs+=$'\n'"missing: $p"; done
! grep -v -q '^/opt/agent-venv/bin/python ' <<<"$procs" && ok "agent server, automation and gateway run from /opt/agent-venv" || bad "not all three services run from /opt/agent-venv"
path=$(docker exec "$name" bash -c 'tr "\0" "\n" < /proc/$(pgrep -f -o openhands.agent_server)/environ | grep ^PATH=')
case "$path" in PATH=/opt/venv/bin:*) ok "agent shells get $path" ;; *) bad "agent server PATH does not start with /opt/venv/bin: $path" ;; esac
[ "$fails" = 0 ] || docker logs --tail 40 "$name"

# The shared Reports container of a local install (its default entrypoint): no sudo for the
# agent's user, and files group-writable, never world-writable.
docker run --rm --entrypoint bash "$image" -c 'sudo -n true' >/dev/null 2>&1 \
  && bad "the openhands user can sudo" || ok "the openhands user cannot sudo"
local_name=reports-local-check-$$
trap 'docker rm -f "$name" "$local_name" >/dev/null 2>&1' EXIT
docker run -d --name "$local_name" --entrypoint tini -e OMICSBASE_GATEWAY_MODE= \
  -e AGENT_CANVAS_BASE_PATH=/ -e AGENT_CANVAS_ALLOW_LAN_SESSION_KEY=true -e OMICSBASE_AUTH_SECRET=check \
  -e VSCODE_PORT=18002 -e OH_ENABLE_VSCODE=false "$image" -- /opt/agent-canvas/entrypoint.sh >/dev/null
for _ in $(seq 90); do
  [ "$(docker exec "$local_name" curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18002/api/omicsbase/health)" = 200 ] && break
  sleep 2
done
mask=$(docker exec "$local_name" bash -c 'grep ^Umask: /proc/$(pgrep -f -o gateway.app)/status' 2>/dev/null)
case "$mask" in *0002) ok "local gateway runs with umask 0002" ;; *) docker logs --tail 40 "$local_name"; bad "local gateway umask is not 0002: ${mask:-not running}" ;; esac
# The entrypoint, page server, frontend and gateway serve every user of a shared container, so
# the agent's user may not change them; the page still comes up without writing there.
for _ in $(seq 30); do
  page=$(docker exec "$local_name" curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/)
  [ "$page" = 200 ] && break
  sleep 2
done
[ "$page" = 200 ] && ok "local Reports page answers" || { docker logs --tail 40 "$local_name"; bad "local Reports page answers HTTP $page"; }
writable=$(docker exec "$local_name" find /opt/agent-canvas -writable -print 2>/dev/null | head -5)
[ -z "$writable" ] && ok "nothing in /opt/agent-canvas is writable by the agent's user" \
  || bad "the agent's user can write in /opt/agent-canvas: $writable"
echo "$fails check(s) failed"
exit $((fails > 0))
