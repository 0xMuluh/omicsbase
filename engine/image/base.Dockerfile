# syntax=docker/dockerfile:1
# omicsbase-base: R, Python, Quarto, the general R packages of r-package-list.R and the
# engine server, for any field. omicsbase-life builds on it (life.Dockerfile). Build with
# the engine folder as the context (scripts/build_engine.py does all three layers):
#
#   docker build -f engine/image/base.Dockerfile -t omicsbase-base:dev engine
#
# The knowledge index is not part of this image: its books are life-sciences books, and
# life.Dockerfile adds it.
ARG R_IMAGE=rocker/r-ver:4.6.2
FROM ${R_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Tools, the compilers and headers R packages build against, and the libraries the base R
# packages load at run time (their system requirements on Posit Package Manager).
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    wget \
    git \
    sqlite3 \
    poppler-utils \
    python3 \
    python3-venv \
    make \
    cmake \
    pkg-config \
    gfortran \
    liblapack-dev \
    libxml2-dev \
    libssl-dev \
    libcurl4-openssl-dev \
    libgit2-dev \
    zlib1g-dev \
    libicu-dev \
    libuv1-dev \
    libx11-dev \
    libnode-dev \
    libfontconfig1-dev \
    libfreetype6-dev \
    libpng-dev \
    libjpeg-dev \
    libtiff-dev \
    libwebp-dev \
    libharfbuzz-dev \
    libfribidi-dev \
    libcairo2-dev \
  && rm -rf /var/lib/apt/lists/*

COPY image/build-repos.R image/r-package-list.R image/r-packages.R /tmp/r/
RUN Rscript /tmp/r/r-packages.R base cran && rm -rf /tmp/r

# Quarto renders the notes' reports (the /api/projects/<id>/render endpoint). Its pandoc
# also serves rmarkdown and knitr, as the image has no other pandoc.
ARG QUARTO_VERSION=1.11.9
RUN curl -fsSL -o /tmp/quarto.deb \
    "https://github.com/quarto-dev/quarto-cli/releases/download/v${QUARTO_VERSION}/quarto-${QUARTO_VERSION}-linux-amd64.deb" \
  && dpkg -i /tmp/quarto.deb \
  && rm /tmp/quarto.deb \
  && ln -s /opt/quarto/bin/tools/x86_64/pandoc /usr/local/bin/pandoc \
  && pandoc --version >/dev/null

# The engine's Python packages, in their own environment, which reticulate also uses.
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv \
  && /opt/venv/bin/pip install -r /tmp/requirements.txt \
  && rm /tmp/requirements.txt
ENV PATH=/opt/venv/bin:$PATH \
    VIRTUAL_ENV=/opt/venv \
    RETICULATE_PYTHON=/opt/venv/bin/python

WORKDIR /app
# The knowledge index and the exported names of the packages come with the life and
# academic images, each for its own packages.
COPY --exclude=knowledge/knowledge.db --exclude=knowledge/package_exports.json . /app/engine

# Kubernetes platforms such as LUMI-K start the container as a random user in group 0:
# the folders the engine writes to belong to group 0 and are group-writable. Their
# deployments set HOME to /app/home.
RUN mkdir -p /app/projects /app/home \
  && chgrp 0 /app/projects /app/home \
  && chmod g=u /app/projects /app/home

ENV PYTHONPATH=/app \
    PROJECTS_DIR=/app/projects \
    RECIPES_DIR=/app/recipes
EXPOSE 8001

CMD ["python3", "-m", "engine.server"]
