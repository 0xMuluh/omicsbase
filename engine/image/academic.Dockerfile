# syntax=docker/dockerfile:1
# omicsbase-engine: omicsbase-life plus the academic packages of r-package-list.R, whose
# licences do not allow commercial use, and their help pages in the knowledge index. With
# the layers below it, this is the image the UTU service and local installs run. Build
# with the engine folder as the context:
#
#   docker build -f engine/image/academic.Dockerfile --build-arg LIFE_IMAGE=omicsbase-life:dev \
#     -t omicsbase-engine:dev engine
ARG LIFE_IMAGE=omicsbase-life:dev
FROM ${LIFE_IMAGE}

# Without the list of restricted packages the licence guard does nothing.
COPY image/build-repos.R image/r-package-list.R image/r-packages.R /tmp/r/
RUN rm "$(R RHOME)/etc/omicsbase-restricted-packages" \
  && Rscript /tmp/r/r-packages.R academic bioc
# CI passes its GitHub token, so the GitHub API does not refuse a shared runner address.
RUN --mount=type=secret,id=github_pat \
    GITHUB_PAT="$(cat /run/secrets/github_pat 2>/dev/null)" \
    Rscript /tmp/r/r-packages.R academic github && rm -rf /tmp/r

# The full knowledge index and exported names, with the packages life.Dockerfile left out.
COPY knowledge/knowledge.db knowledge/package_exports.json /app/engine/knowledge/
