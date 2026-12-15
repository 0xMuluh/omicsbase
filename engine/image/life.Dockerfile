# syntax=docker/dockerfile:1
# omicsbase-life: omicsbase-base plus Bioconductor and the life-sciences packages of
# r-package-list.R, and the knowledge index. No layer of it holds a package of
# licence_restricted, their help pages or their exported names, and its licence guard
# (licence-guard.R) refuses to install or load them. Build with the engine folder as the
# context:
#
#   docker build -f engine/image/life.Dockerfile --build-arg BASE_IMAGE=omicsbase-base:dev \
#     -t omicsbase-life:dev engine
#
# The build needs engine/knowledge/knowledge.db, which is not in git: build it with
# scripts/setup_knowledge.py, or copy it from a published image with
# scripts/fetch_knowledge_db.py.
ARG BASE_IMAGE=omicsbase-base:dev

# The knowledge index without the help pages of the restricted packages, and the exported
# names of the packages without theirs. Built in its own stage, so the full files never
# enter a layer of this image.
FROM ${BASE_IMAGE} AS knowledge
COPY image/r-package-list.R /tmp/r-package-list.R
COPY knowledge/knowledge.db knowledge/package_exports.json /tmp/
RUN Rscript -e 'source("/tmp/r-package-list.R"); writeLines(licence_restricted, "/tmp/restricted")' \
  && cd /app && python3 -c 'import sys; from engine.knowledge.indexer import remove_package_docs, remove_package_exports; print(remove_package_docs("/tmp/knowledge.db", sys.argv[1:]), "help chunks and", remove_package_exports("/tmp/package_exports.json", sys.argv[1:]), "export lists removed")' \
       $(cat /tmp/restricted)

FROM ${BASE_IMAGE}
ENV BIOCONDUCTOR_VERSION=3.24 \
    LIBSBML_CFLAGS="-I/usr/include" \
    LIBSBML_LIBS="-lsbml"

# Bioconductor's system dependencies and its own setup (BiocManager, devtools and a
# single-threaded preprocessCore), as in bioconductor/bioconductor_docker:RELEASE_3_24.
COPY image/install_bioc_sysdeps.sh image/build-repos.R /tmp/bioc/
RUN bash /tmp/bioc/install_bioc_sysdeps.sh "$BIOCONDUCTOR_VERSION" && rm -rf /tmp/bioc

# Libraries the life-sciences R packages build against and load at run time, and the
# programs ips and phangorn call (MAFFT, IQ-TREE).
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgsl-dev \
    libglpk-dev \
    libgdal-dev \
    libgeos-dev \
    libproj-dev \
    libudunits2-dev \
    libnetcdf-dev \
    libhdf5-dev \
    libfftw3-dev \
    mafft \
    iqtree \
  && rm -rf /var/lib/apt/lists/*

# The licence guard, in R's system profile, which R runs even with --vanilla (notes start
# R that way). It goes in before the packages, so a package that needs a restricted one
# fails this build.
COPY image/build-repos.R image/r-package-list.R image/r-packages.R image/licence-guard.R /tmp/r/
RUN Rscript -e 'source("/tmp/r/r-package-list.R"); writeLines(licence_restricted, file.path(R.home("etc"), "omicsbase-restricted-packages"))' \
  && { echo; cat /tmp/r/licence-guard.R; } >> "$(R RHOME)/library/base/R/Rprofile"

# R packages, in one layer per source so a failed later stage reuses the earlier ones.
RUN Rscript /tmp/r/r-packages.R life cran
RUN Rscript /tmp/r/r-packages.R life bioc
# CI passes its GitHub token, so the GitHub API does not refuse a shared runner address.
RUN --mount=type=secret,id=github_pat \
    GITHUB_PAT="$(cat /run/secrets/github_pat 2>/dev/null)" \
    Rscript /tmp/r/r-packages.R life github && rm -rf /tmp/r

# MOFA2 runs mofapy2 through reticulate, from the engine's Python environment.
COPY image/requirements-life.txt /tmp/requirements-life.txt
RUN /opt/venv/bin/pip install -r /tmp/requirements-life.txt && rm /tmp/requirements-life.txt

# The book index for search_bioc_books, and the exported names that limit its function map
# when scripts/setup_knowledge.py adds books to it.
COPY --from=knowledge /tmp/knowledge.db /tmp/package_exports.json /app/engine/knowledge/
