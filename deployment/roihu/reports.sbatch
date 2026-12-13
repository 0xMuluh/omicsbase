#!/bin/bash
# One user's Reports agent as a Slurm job on Roihu, running as that user.
#
# OmicsBase submits this script through FirecREST with the user's token; account, partition,
# cores, memory and time come with the submission, and these environment variables:
#   REPORTS_IMAGE      Apptainer image built from deployment/roihu/Dockerfile
#   REPORTS_STATE      the user's own folder: OpenHands settings, conversations, project files
#   REPORTS_REPORT     the one report this session serves; only its folder is mounted, with a
#                      home folder of its own (empty for a session from before per-report
#                      sessions, which serves every report)
#   SESSION_KEY        the agent's session key; Caddy adds it to the user's requests
#   RELAY_URL, RELAY_FINGERPRINT, RELAY_REMOTE, RELAY_AUTH
#                      outbound HTTPS tunnel to the OmicsBase relay (roihu-relay service), so
#                      the job is reachable through openhands.omicsbase.utu.fi
set -euo pipefail
umask 077

image=$REPORTS_IMAGE
state=$REPORTS_STATE
if [ ! -f "$image" ]; then
  echo "Reports image $image is missing; the preparation job did not finish." >&2
  exit 1
fi
mkdir -p "$state/home" "$state/projects"
# OMICSBASE_ADDONS_DISABLED=1 in the submission turns off the image's add-ons in the job too.
export APPTAINERENV_OMICSBASE_ADDONS_DISABLED=${OMICSBASE_ADDONS_DISABLED:-}

# One report per session: its own folder only, and a home of its own so that sessions running
# at the same time never share OpenHands settings, history or databases. A new report home
# starts with the shared home's settings, saved secrets and tool configuration only: earlier
# conversations, agent histories and working folders belong to other reports. Unless add-ons
# are off, it also gets what the image keeps in the home it hides: the skills in
# ~/.agents/skills, and the plugin folders (OMICSBASE_PLUGINS_DIR), which the agent server
# loads from ~/.agents/plugins.
report=${REPORTS_REPORT:-}
home=$state/home
mounts=(--bind "$state/projects:/projects")
if [ -n "$report" ]; then
  if ! [[ $report =~ ^[a-f0-9]{24}$ ]]; then
    echo "Invalid report id $report." >&2
    exit 1
  fi
  mkdir -p "$state/projects/$report" "$state/sessions"
  home=$state/sessions/$report/home
  if [ ! -d "$home" ]; then
    mkdir -p "$home.new"
    for keep in .openhands/settings.json .openhands/secrets.json \
      .openhands/agent-canvas/secret-key.txt .openhands/profiles .openhands/agent-profiles \
      .openhands/meta-profiles .openhands/provider-connections .config privatemodules; do
      if [ -e "$state/home/$keep" ]; then
        mkdir -p "$home.new/$(dirname "$keep")"
        cp -a "$state/home/$keep" "$home.new/$keep"
      fi
    done
    # Each copied folder is listed in ~/.agents/.omicsbase-image; a folder that cannot be
    # copied is logged and left out, and the report starts without it.
    if [ "${OMICSBASE_ADDONS_DISABLED:-}" != 1 ]; then
      apptainer exec --cleanenv --no-mount home,cwd --bind "$home.new:/mnt" "$image" sh -c '
        add() {
          mkdir -p "/mnt/.agents/$2" && cp -a "$1" "/mnt/.agents/$2/" \
            && echo "$2/${1##*/}" >> /mnt/.agents/.omicsbase-image \
            || { echo "Add-on folder $1 could not be copied into the report home; it is left out." >&2
                 rm -rf "/mnt/.agents/$2/${1##*/}"; }
        }
        [ -x /home/openhands ] || echo "The image home /home/openhands cannot be read; the report home gets none of its skills." >&2
        for s in /home/openhands/.agents/skills/*; do [ -e "$s" ] && add "$s" skills; done
        for p in "${OMICSBASE_PLUGINS_DIR:-/opt/omicsbase/plugins}"/*; do
          if [ -f "$p/.claude-plugin/plugin.json" ] || [ -f "$p/.plugin/plugin.json" ]; then add "$p" plugins; fi
        done' || echo "The image's add-on folders could not be copied into $home; the report starts without them." >&2
    fi
    mv "$home.new" "$home"
  fi
  mounts=(--bind "$state/projects/$report:/projects/$report")
  export APPTAINERENV_OMICSBASE_REPORT=$report
fi
# The agent server loads ~/.agents/plugins and ~/.agents/skills in every conversation
# (openhands-sdk 1.68.0, openhands/sdk/plugin/discovery.py:32-35 and
# openhands/sdk/skills/skill.py:955-956). With add-ons off, the folders a job copied there from
# the image (those listed in ~/.agents/.omicsbase-image) wait in ~/.agents/.omicsbase-image-off
# until add-ons are on again; the user's own folders stay where they are.
if [ -f "$home/.agents/.omicsbase-image" ]; then
  from=$home/.agents
  to=$home/.agents/.omicsbase-image-off
  if [ "${OMICSBASE_ADDONS_DISABLED:-}" != 1 ]; then
    from=$to
    to=$home/.agents
  fi
  while read -r d; do
    if [ -e "$from/$d" ] && [ ! -e "$to/$d" ]; then
      mkdir -p "$(dirname "$to/$d")" && mv "$from/$d" "$to/$d" \
        || echo "Add-on folder $d could not be moved to $to." >&2
    fi
  done < "$home/.agents/.omicsbase-image"
fi

freeport() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'; }
export APPTAINERENV_PORT=$(freeport)
export APPTAINERENV_AGENT_SERVER_PORT=$(freeport)
export APPTAINERENV_AUTOMATION_PORT=$(freeport)
# The OmicsBase gateway; it also stands in for VS Code with OmicsBase's own editor.
export APPTAINERENV_OMICSBASE_GATEWAY_PORT=$(freeport)
export APPTAINERENV_VSCODE_PORT=$APPTAINERENV_OMICSBASE_GATEWAY_PORT
export APPTAINERENV_OH_ENABLE_VSCODE=false
export APPTAINERENV_AGENT_CANVAS_BASE_PATH=/
# Since OpenHands 1.49 the loopback listener refuses requests whose Host, or a POST's Origin, is
# neither loopback nor listed here (a DNS-rebinding guard). Browsers reach the job through
# openhands.omicsbase.utu.fi, called from omicsbase.utu.fi.
export APPTAINERENV_OH_ALLOWED_HOSTS=${REPORTS_ALLOWED_HOSTS:-openhands.omicsbase.utu.fi,omicsbase.utu.fi}
export APPTAINERENV_XDG_CONFIG_HOME=/home/openhands/.config
# No product analytics to OpenHands from users' sessions (page, automation, agent server).
export APPTAINERENV_AGENT_CANVAS_DISABLE_TELEMETRY=1
export APPTAINERENV_VITE_DO_NOT_TRACK=1
export APPTAINERENV_DO_NOT_TRACK=1
# Upstream's entrypoint passes only OH_SESSION_API_KEYS_0 to the agent server.
export APPTAINERENV_OH_SESSION_API_KEYS_0=$SESSION_KEY

# On CSC machines the agent loads CSC's bio-apps tools with `module load` inside the image,
# from the host's Lmod, software (/appl) and reference databases (/dataset).
csc=()
if [ -d /usr/share/lmod ] && [ -d /appl/modulefiles ]; then
  csc=(--bind /appl --bind /dataset --bind /usr/share/lmod --bind /usr/bin/lua:/usr/bin/lua)
  for d in /usr/lib64/lua /usr/share/lua; do [ -d "$d" ] && csc+=(--bind "$d"); done
  # Lua for Lmod, libcrypt for Perl tools, liblustreapi and what it links to for HDF5. Only
  # those the image lacks: a host copy on LD_LIBRARY_PATH would shadow the image's own.
  have=$(apptainer exec "$image" ldconfig -p | awk '{print $1}')
  for f in /usr/lib64/liblua-5.4.so /usr/lib64/libcrypt.so.2 /usr/lib64/liblustreapi.so.1 \
      $(ldd /usr/lib64/liblustreapi.so.1 | awk '$3 ~ /^\// {print $3}' | grep -v -E '/(libc|libm|libpthread|libdl|librt|ld-linux)[.-]'); do
    grep -qxF "${f##*/}" <<< "$have" || csc+=(--bind "$(readlink -f "$f"):/opt/hostlibs/${f##*/}")
  done
  # Lmod's settings from CSC's login profile, read in a subshell: the profile uses unset
  # variables and sets its own umask.
  eval "$(set +eu; export CSC_ENV_INIT_NON_INTERACTIVE=yes; source /etc/profile > /dev/null 2>&1
    for v in MODULEPATH LMOD_CMD LMOD_DIR LMOD_PKG LMOD_SYSTEM_DEFAULT_MODULES; do
      printf 'export APPTAINERENV_%s=%q\n' "$v" "${!v}"; done)"
  # BASH_ENV gives non-interactive shells the image's `module` function too.
  export APPTAINERENV_LD_LIBRARY_PATH=/opt/hostlibs APPTAINERENV_OMICSBASE_CSC_MODULES=1 \
    APPTAINERENV_BASH_ENV=/etc/profile.d/omicsbase-csc-modules.sh
fi

echo "Reports agent on $(hostname):$APPTAINERENV_PORT"

# chisel reads the relay credential from AUTH, so it never appears in the process list.
APPTAINERENV_AUTH=$RELAY_AUTH apptainer exec --cleanenv "$image" chisel client \
  --fingerprint "$RELAY_FINGERPRINT" "$RELAY_URL" \
  "$RELAY_REMOTE:127.0.0.1:$APPTAINERENV_PORT" > "$state/relay.log" 2>&1 &
unset RELAY_AUTH SESSION_KEY

# The job runs in the user's Reports folder; without --no-mount cwd Apptainer mounts it and
# the agent reads every report.
exec apptainer exec --cleanenv --writable-tmpfs --no-mount cwd --pwd /home/openhands \
  --home "$home:/home/openhands" \
  "${mounts[@]}" "${csc[@]}" \
  "$image" /opt/agent-canvas/entrypoint.roihu.sh
