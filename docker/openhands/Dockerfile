ARG BASE_IMAGE=omicsbase-engine:dev
FROM ${BASE_IMAGE}

USER root

# Quarto for reports, newer than the engine image's 1.6 (notes move with the next engine release).
ARG QUARTO_VERSION=1.11.9
RUN curl -fsSL -o /tmp/quarto.deb \
    "https://github.com/quarto-dev/quarto-cli/releases/download/v${QUARTO_VERSION}/quarto-${QUARTO_VERSION}-linux-amd64.deb" \
  && dpkg -i /tmp/quarto.deb \
  && rm /tmp/quarto.deb

# 1. Install Node 24 (required by Agent Canvas static server), tini, and tmux
RUN curl -fsSL https://deb.nodesource.com/setup_24.x | bash - \
    && apt-get install -y --no-install-recommends \
        nodejs \
        tini \
        tmux \
    && rm -rf /var/lib/apt/lists/*

# 2. Install OpenHands Agent Server, Automation, Tools, and Gateway dependencies into
# their own venv. The engine's /opt/venv is the analysis Python (reticulate, the agent's
# shells) and stays exactly as the engine image ships it, so Reports analyses match the
# notes engine and an agent-server upgrade never moves analysis packages. The agent
# server, automation and gateway start with /opt/agent-venv/bin/python
# (patch_entrypoint.py); PATH keeps /opt/venv first for everything else.
RUN /usr/bin/python3 -m venv /opt/agent-venv \
    && /opt/agent-venv/bin/pip install --no-cache-dir \
    openhands-agent-server==1.73.1 \
    openhands-tools==1.73.1 \
    openhands-automation==2.1.0 \
    fastapi uvicorn httpx pyjwt PyYAML \
    && printf '#!/usr/bin/env bash\nexec /opt/agent-venv/bin/python -m openhands.agent_server "$@"\n' > /usr/local/bin/openhands-agent-server \
    && chmod +x /usr/local/bin/openhands-agent-server

# 3. Pull in Agent Canvas assets and static server scripts from the upstream image; step 4
# replaces the frontend with the build from the submodule.
COPY --from=ghcr.io/openhands/agent-canvas:1.57.0 /opt/agent-canvas /opt/agent-canvas
# feature-policy.mjs reads ../config/features.json relative to itself.
COPY --from=ghcr.io/openhands/agent-canvas:1.57.0 /opt/config /opt/config

# 4. Copy our customized frontend build, gateway, and entrypoint
COPY frontend/ /opt/agent-canvas/frontend/
COPY gateway/ /opt/agent-canvas/gateway/
# Skills the system prompt points the agent to (report writing).
COPY skills/ /opt/omicsbase/skills/
# Brings ~/.agents in line with the image's skills and plugin folders and OMICSBASE_ADDONS_DISABLED
# (deployment/roihu/report_home.sh): the entrypoint runs it at every start here, reports.sbatch
# for each report home on Roihu.
COPY report_home.sh /opt/omicsbase/report_home.sh
# Patch upstream's own entrypoint rather than carrying a copy of it. entrypoint.session.sh is
# the entrypoint of a server install's per-report session containers (reports_launcher.py):
# Roihu's (deployment/roihu/roihu_entrypoint.py), with the page server on the session's network.
COPY patch_entrypoint.py roihu_entrypoint.py /tmp/entrypoint/
RUN python3 /tmp/entrypoint/roihu_entrypoint.py /opt/agent-canvas/entrypoint.sh /opt/agent-canvas/entrypoint.session.sh session \
    && python3 /tmp/entrypoint/patch_entrypoint.py /opt/agent-canvas/entrypoint.sh \
    && chmod +x /opt/agent-canvas/entrypoint.sh /opt/agent-canvas/entrypoint.session.sh /opt/omicsbase/report_home.sh \
    && rm -r /tmp/entrypoint

# 5. The openhands user (UID 10001), without sudo: the agent's shell runs as this user.
# /opt/agent-canvas (entrypoint, page server, frontend, gateway) stays root's and read-only for
# that user: nothing writes there at run time, and in a Reports container that several users
# share, the agent could otherwise change the code and pages served to all of them.
RUN id -u openhands >/dev/null 2>&1 || useradd -u 10001 -m -s /bin/bash openhands \
    && mkdir -p /projects /home/openhands/.openhands \
    && chown -R openhands:openhands /projects /home/openhands \
    && chown -R root:root /opt/agent-canvas && chmod -R go-w,a+rX /opt/agent-canvas

# 6. "Use my own computer" in a local install: the reports-link service runs the router
# (deployment/roihu/roihu_router.py) and dials out to users' machines with chisel 1.12.0
# (checksums of the release archive, from its checksums file, and of the binary).
# The reports-launcher service starts one container of this image per open report
# (reports_launcher.py); the router forwards each session's route to it.
COPY roihu_router.py reports_launcher.py /opt/omicsbase/
RUN curl -fsSL -o /tmp/chisel.gz \
        https://github.com/jpillora/chisel/releases/download/v1.12.0/chisel_1.12.0_linux_amd64.gz \
    && echo "f3f180f1d93aa72cce4e6386f98cc06569a0146fbd65eb4423cf83e6434bcfe6  /tmp/chisel.gz" | sha256sum -c - \
    && gunzip -c /tmp/chisel.gz > /usr/local/bin/chisel \
    && echo "811362311f13ac4bdc42fe4e7650aca618a68e3a40f930de88536d18b14d2b52  /usr/local/bin/chisel" | sha256sum -c - \
    && chmod 755 /usr/local/bin/chisel /opt/omicsbase && chmod 644 /opt/omicsbase/roihu_router.py /opt/omicsbase/reports_launcher.py \
    && rm /tmp/chisel.gz

# 7. Antigravity CLI (agy) for the Antigravity agent and its Google sign-in (Google AI
# Pro/Ultra and free accounts): Google's Linux build, pinned to the address and SHA-512 of
# its release manifest (antigravity.google/cli/install.sh reads the same manifest).
ARG AGY_VERSION=1.6.1-5833254750781440
ARG AGY_SHA512=30b9f46b8d3574f6b264ea4599d98ef026e32b46e0bcb1605221d8e2796968adf7ab5e5fafefde73719bca5fc3cc481fdc2716061d0463c76961533e3ebcf2c0
RUN curl -fsSL -o /tmp/agy.tar.gz \
        "https://storage.googleapis.com/antigravity-public/antigravity-cli/${AGY_VERSION}/linux-x64/cli_linux_x64.tar.gz" \
    && echo "${AGY_SHA512}  /tmp/agy.tar.gz" | sha512sum -c - \
    && tar -xzf /tmp/agy.tar.gz -C /tmp antigravity \
    && install -m 755 /tmp/antigravity /usr/local/bin/agy \
    && rm /tmp/agy.tar.gz /tmp/antigravity

# No usage analytics from the Reports page or the agent server.
ENV AGENT_CANVAS_DISABLE_TELEMETRY=1 \
    VITE_DO_NOT_TRACK=1 \
    DO_NOT_TRACK=1

# Gemini CLI works in the report folder without asking whether to trust it (what its
# --skip-trust flag sets). The agent server passes its environment to the agents it starts.
ENV GEMINI_CLI_TRUST_WORKSPACE=true

# The image is read-only: agy must not try to update itself.
ENV AGY_CLI_DISABLE_AUTO_UPDATE=true

USER openhands
WORKDIR /opt/agent-canvas
EXPOSE 8000

ENTRYPOINT ["tini", "--", "/opt/agent-canvas/entrypoint.sh"]
