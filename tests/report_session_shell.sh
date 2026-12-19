#!/usr/bin/env bash
# Checks from the shell of one Reports session, as its agent's user: run by
# report_sessions_install.sh as
#
#   docker exec -i -e OWN=<report> -e OTHERS="<names and addresses of other sessions>" \
#     -e APP="<address:port of the app's services, and of the router on this session's network>" \
#     <session> bash -s -- <secrets> < this
#
# The secrets come as arguments, not variables, so that no environment here holds them.
set -u
check() { if eval "$2" >/dev/null 2>&1; then echo "ok    $1"; else echo "FAIL  $1"; fi; }

check "runs as 10001, without capabilities or new privileges" \
  '[ "$(id -u)" = 10001 ] && grep -qE "^CapEff:\s+0+$" /proc/self/status && grep -qE "^NoNewPrivs:\s+1$" /proc/self/status'
check "/projects holds its own report only" '[ "$(ls -A /projects)" = "$OWN" ]'
check "its report folder is readable and writable" \
  'grep -q "note of $OWN" "/projects/$OWN/note-$OWN.txt" && touch "/projects/$OWN/agent-wrote-this"'
check "no other report's notes anywhere in the container" \
  '[ -z "$(find / \( -path /proc -o -path /sys \) -prune -o -name "note-*.txt" -print 2>/dev/null | grep -vx "/projects/$OWN/note-$OWN.txt")" ]'

envs=$(cat /proc/[0-9]*/environ 2>/dev/null | tr '\0' '\n')
check "the session's own processes are visible here" 'grep -qx "OMICSBASE_REPORT=$OWN" <<< "$envs"'
check "no OmicsBase secret in any process's environment" \
  '! grep -qE "^(OMICSBASE_AUTH_SECRET|OMICSBASE_LINK_SECRET|OMICSBASE_LAUNCHER_SECRET|OMICSBASE_ROUTER_SECRET|ROIHU_ROUTER_ADMIN_SECRET)=" <<< "$envs"'
for s in "$@"; do
  check "the secret ${s:0:6}... is in no environment and no file it can read" \
    '! grep -qF "$s" <<< "$envs" && ! grep -rqsF "$s" /etc /home /tmp /projects /opt/agent-canvas /opt/omicsbase'
done

check "the internet is reachable" 'curl -fsS -m 15 -o /dev/null https://pypi.org/simple/'
for o in $OTHERS; do
  check "the other session $o is out of reach" '! curl -s -m 3 -o /dev/null "http://$o:8000/"'
done
for t in $APP; do
  check "$t is out of reach (an app service, or the router on this network)" '! curl -s -m 3 -o /dev/null "http://$t/"'
done
check "nothing in /opt/agent-canvas is writable" '[ -z "$(find /opt/agent-canvas -writable 2>/dev/null)" ]'
echo "done"
