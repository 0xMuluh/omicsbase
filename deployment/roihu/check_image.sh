#!/usr/bin/env bash
# Check a Reports image before pushing it, on the machine that built it (Docker):
#
#   deployment/roihu/check_image.sh <reports image> <engine image it was built on>
#
# - the analysis Python /opt/venv is byte for byte the engine image's (file checksums and
#   pip freeze), and `pip check` passes in it and in the agent venv /opt/agent-venv;
# - R reports Bioconductor 3.24, Quarto is the Dockerfile's QUARTO_VERSION and the
#   report-writing skill is in place;
# - the Roihu entrypoint starts the agent server, automation and the gateway from the
#   agent venv, the agent server keeps /opt/venv first on PATH for the agent's shells,
#   and the session key is enforced.
# Prints one line per check and exits non-zero if any fails.
set -uo pipefail
image=${1:?reports image} engine=${2:?engine image}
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
in_image "$image" "test -f /opt/omicsbase/skills/scientific-report-writing/SKILL.md" \
  && ok "report-writing skill in /opt/omicsbase/skills" || bad "report-writing skill missing"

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
echo "$fails check(s) failed"
exit $((fails > 0))
