#!/bin/sh
# Keep a report home's add-on folders in line with the running image, at every start.
# reports.sbatch runs it inside the image with only the report home mounted; in the local
# install the patched entrypoint runs it for the gateway user's home, which is the image home
# (docker/openhands/patch_entrypoint.py). Both use /opt/omicsbase/report_home.sh:
#
#   report_home.sh <report home> <image home>
#
# The folders the last start copied, listed in <report home>/.agents/.omicsbase-image, are
# removed. Then, unless OMICSBASE_ADDONS_DISABLED=1, these are copied in and listed again:
# the image's ~/.agents/skills, the skill folders (with a SKILL.md) in OMICSBASE_SKILLS_DIR, and
# the plugin folders in OMICSBASE_PLUGINS_DIR (default /opt/omicsbase/plugins). Both variables
# take a colon-separated list of folders, read in order. The agent server loads skills and
# plugins from ~/.agents in every conversation (openhands-sdk 1.73.1, openhands/sdk/plugin/discovery.py:32-35
# and openhands/sdk/skills/skill.py:955-956). The first folder of a name wins: a later folder
# of a name copied earlier in this start is left out with a message. The agent can write the
# home, so the list is not trusted to say what came from the image: a folder of the home with
# the name of one copied here is replaced, so an edited copy whose list line was removed is
# put right at the next start. The replaced folder, which may be the user's own, is moved to
# .agents/.replaced/<skills|plugins>/<name>.replaced-<UTC time>, where the agent server does not
# load it, and the other folders of the home stay. Only list lines of the
# form skills/<name> or plugins/<name> are used, only folders with such names are copied, a
# folder that is or holds a symbolic link is left out, and a symbolic link in place of
# .agents, .agents/skills or .agents/plugins stops the step.
set -u
agents=$1/.agents
image_home=$2
list=$agents/.omicsbase-image
name='[A-Za-z0-9_][A-Za-z0-9._-]*'

for d in "$agents" "$agents/skills" "$agents/plugins"; do
  if [ -L "$d" ]; then
    echo "$d is a symbolic link; the report home's add-on folders are left as they are." >&2
    exit 1
  fi
done
if [ -f "$list" ]; then
  grep -xE "(skills|plugins)/$name" "$list" | while read -r d; do
    rm -rf "$agents/$d"
  done
fi
rm -f "$list"
[ "${OMICSBASE_ADDONS_DISABLED:-}" = 1 ] && exit 0

# The kind/name pairs copied, or already in place, in this start, one per line.
added=
add() {
  target=$agents/$2/${1##*/}
  if ! printf '%s\n' "${1##*/}" | grep -qxE "$name"; then
    echo "Add-on folder $1 is left out: its name may hold only letters, digits, '.', '_' and '-'." >&2
    return
  fi
  if printf '%s' "$added" | grep -qxF "$2/${1##*/}"; then
    echo "Add-on folder $1 is left out: an earlier folder gave $2/${1##*/}." >&2
    return
  fi
  # The image home's own skills, when the report home is the image home.
  if [ "$1" = "$target" ]; then
    added="$added$2/${1##*/}
"
    return
  fi
  if [ -L "$1" ] || [ -n "$(find "$1" -type l -print 2>/dev/null | head -n 1)" ]; then
    echo "Add-on folder $1 is left out: it is or holds a symbolic link." >&2
    return
  fi
  if [ -e "$target" ] || [ -L "$target" ]; then
    # It may be the user's own folder, so it is kept, out of the folders the agent loads.
    aside=$agents/.replaced/$2/${1##*/}.replaced-$(date -u +%Y%m%dT%H%M%SZ)
    [ -e "$aside" ] && aside=$aside-$$
    if mkdir -p "$agents/.replaced/$2" && mv "$target" "$aside"; then
      echo "Add-on folder $1 replaces $2/${1##*/} of the report home, which is kept as .agents/${aside#"$agents"/}." >&2
    else
      echo "Add-on folder $1 is left out: $2/${1##*/} of the report home could not be moved aside." >&2
      return
    fi
  fi
  added="$added$2/${1##*/}
"
  mkdir -p "$agents/$2" && cp -a "$1" "$agents/$2/" && echo "$2/${1##*/}" >> "$list" \
    || { echo "Add-on folder $1 could not be copied into the report home; it is left out." >&2
         rm -rf "$target"; }
}
for s in "$image_home"/.agents/skills/*; do
  if [ -e "$s" ]; then add "$s" skills; fi
done
IFS=:
for dir in ${OMICSBASE_SKILLS_DIR:-}; do
  for s in "$dir"/*; do
    if [ -f "$s/SKILL.md" ]; then add "$s" skills; fi
  done
done
for dir in ${OMICSBASE_PLUGINS_DIR:-/opt/omicsbase/plugins}; do
  for p in "$dir"/*; do
    if [ -f "$p/.claude-plugin/plugin.json" ] || [ -f "$p/.plugin/plugin.json" ]; then add "$p" plugins; fi
  done
done
