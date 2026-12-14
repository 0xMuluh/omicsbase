"""The entrypoints patched from upstream's Agent Canvas script (docker/openhands/patch_entrypoint.py,
deployment/roihu/roihu_entrypoint.py)."""
import importlib
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME_STEP = '/opt/omicsbase/report_home.sh "$HOME" /home/openhands || log '

# The lines of upstream's entrypoint.sh that the patches anchor on, in upstream's order.
UPSTREAM = r'''#!/usr/bin/env bash
set -euo pipefail
log() { printf '[agent-canvas] %s\n' "$*"; }
STATIC_SERVER_BIND_HOST="::"
if [ -n "${NO_IPV6:-}" ]; then
  STATIC_SERVER_BIND_HOST="0.0.0.0"
fi
openhands-agent-server \
    --host 0.0.0.0 \
    --port 18000 &
WAIT_PID1=$!
if command -v uvicorn >/dev/null 2>&1; then
  uvicorn openhands.automation.app:app \
    --host 0.0.0.0 \
    --port "${AUTOMATION_PORT}" &
  WAIT_PID2=$!
fi
# ── 3. Wait for backends to be ready
wait "$WAIT_PID2"
node static-server.mjs \
  --port "$PORT" \
  --host "$STATIC_SERVER_BIND_HOST" \
  --route "/api/automation=http://127.0.0.1:${AUTOMATION_PORT}" \
  --route "/api=http://127.0.0.1:18000"
node static-server.mjs \
  --route "/api/automation=http://127.0.0.1:${AUTOMATION_PORT}" \
  --route "/api=http://127.0.0.1:18000"
'''


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "docker" / "openhands"))
    monkeypatch.syspath_prepend(str(ROOT / "deployment" / "roihu"))
    return importlib.import_module("patch_entrypoint"), importlib.import_module("roihu_entrypoint")


def test_the_local_entrypoint_brings_the_home_in_line_before_any_service_starts(modules):
    patch_entrypoint, _ = modules
    script = patch_entrypoint.patch(UPSTREAM)
    assert script.count(HOME_STEP) == 1
    assert script.index("umask 002") < script.index(HOME_STEP) < script.index("openhands-agent-server")
    assert script.index(HOME_STEP) < script.index("gateway.app:app")
    assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0


def test_the_roihu_entrypoint_leaves_the_step_to_reports_sbatch(modules):
    patch_entrypoint, roihu_entrypoint = modules
    script = patch_entrypoint.add_gateway(
        patch_entrypoint.use_agent_venv(roihu_entrypoint.adapt(UPSTREAM)),
        "${OMICSBASE_GATEWAY_PORT}",
        roihu_entrypoint.GATEWAY_ROUTES,
    )
    assert "report_home.sh" not in script
    assert "gateway.app:app" in script
