#!/bin/sh
# Copy a released engine image to LUMI-K's registry. Run on the VM as root, after CI has
# pushed the release and you have signed in to the LUMI-K registry
# (docs/develop/production.qmd#engine):
#
#   sudo scripts/push_engine_lumik.sh 2026.12.20
#
# The image runs there unchanged: LUMI-K starts it as a random user in group 0, and the
# engine's folders are group-writable (engine/image/base.Dockerfile). Older releases lack
# that and fail the check below.
set -eu
VERSION=$1
ENGINE=ghcr.io/0xmuluh/omicsbase-engine:$VERSION
LUMIK=registry.apps.v1.lumi-k.eu/omicsbase-utu/omicsbase-engine:lumik-$VERSION
docker pull -q "$ENGINE"
docker tag "$ENGINE" "$LUMIK"
# As deployment/lumi-k/engine.yaml runs it, without its volume.
docker run --rm --user 1000770000:0 -e HOME=/app/home --entrypoint sh "$LUMIK" -c \
  'set -e; cd /app; python3 -c "import engine.server"; test -w /app/projects; test -w /app/home; Rscript -e "library(mia)" >/dev/null'
docker push -q "$LUMIK"
echo "$LUMIK"
