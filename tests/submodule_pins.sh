#!/bin/sh
# Each submodule's pinned commit is on the fork branch .gitmodules names, so that
# `git submodule update --remote` and a fresh checkout of that branch give what the images
# are built from. Asks GitHub; needs GH_TOKEN. Run from the repository root.
set -eu
status=0
for key in $(git config -f .gitmodules --name-only --get-regexp '^submodule\..*\.path$'); do
  name=${key#submodule.}
  name=${name%.path}
  path=$(git config -f .gitmodules "submodule.$name.path")
  branch=$(git config -f .gitmodules "submodule.$name.branch")
  repo=$(git config -f .gitmodules "submodule.$name.url" | sed -E 's#^https://github.com/##; s#\.git$##')
  pin=$(git ls-tree HEAD "$path" | awk '{print $3}')
  state=$(gh api "repos/$repo/compare/$branch...$pin" --jq .status)
  case $state in
    identical|behind) echo "$path: $pin is on $repo $branch" ;;
    *) echo "$path: $pin is not on $repo $branch ($state); merge it there before pinning it"; status=1 ;;
  esac
done
exit $status
