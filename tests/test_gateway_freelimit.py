"""The OpenCode free-model fallback in the OmicsBase gateway."""
import asyncio
import importlib
import json
import sys
from pathlib import Path

import httpx

GATEWAY_PARENT = Path(__file__).resolve().parents[1] / "docker" / "openhands"


def load(monkeypatch):
    monkeypatch.syspath_prepend(str(GATEWAY_PARENT))
    for name in [m for m in sys.modules if m == "gateway" or m.startswith("gateway.")]:
        del sys.modules[name]
    return importlib.import_module("gateway.freelimit")


LOG = [
    'timestamp=2026-12-06T23:10:38Z level=ERROR message="stream error" providerID=opencode '
    'modelID=hy4-flash-free session.id=ses_1 error.error="AI_APICallError: Free usage limit reached.',
    "timestamp=2026-12-06T23:11:05Z level=INFO message=evaluated permission=bash",
    'timestamp=2026-12-06T23:39:30Z level=ERROR message="stream error" providerID=opencode '
    'modelID=deepseek-v4.1-flash-free session.id=ses_2 error.error="AI_APICallError: Free usage limit reached.',
]


def test_reads_the_limited_models_from_opencodes_log(monkeypatch):
    fl = load(monkeypatch)
    assert fl.limited_models(LOG) == ["hy4-flash-free", "deepseek-v4.1-flash-free"]


def test_next_model_skips_limited_and_unoffered_models_for_six_hours(monkeypatch):
    fl = load(monkeypatch)
    limited = {"deepseek-v4.1-flash-free": 1000.0}
    assert fl.next_model(limited, now=1001.0) == "seaglass-alpha-free"
    offered = {"opencode/deepseek-v4.1-flash-free", "opencode/iceman-free"}
    assert fl.next_model(limited, offered, now=1001.0) == "iceman-free"
    assert fl.next_model(limited, now=1000.0 + 6 * 3600 + 1) == "deepseek-v4.1-flash-free"
    assert "tinsel-alpha-free" not in fl.FALLBACK
    assert fl.next_model({m: 1000.0 for m in fl.FALLBACK}, now=1001.0) is None


def test_moves_a_running_conversation_and_tells_it_why(monkeypatch):
    fl = load(monkeypatch)
    calls = []
    conversations = [
        {"id": "c1", "execution_status": "running", "current_model_id": "opencode/hy4-flash-free",
         "available_models": [{"model_id": "opencode/hy4-flash-free"}, {"model_id": "opencode/deepseek-v4.1-flash-free"}]},
        {"id": "c2", "execution_status": "finished", "current_model_id": "opencode/hy4-flash-free"},
        {"id": "c3", "execution_status": "running", "current_model_id": "opencode/seaglass-alpha-free"},
    ]

    def handler(request):
        calls.append((request.method, request.url.path, json.loads(request.content or b"null")))
        if request.url.path == "/api/conversations/search":
            return httpx.Response(200, json={"items": conversations})
        return httpx.Response(200, json={"success": True})

    async def run():
        async with httpx.AsyncClient(base_url="http://agent", transport=httpx.MockTransport(handler)) as client:
            await fl.move_conversations(client, "hy4-flash-free", {"hy4-flash-free": 0.0})

    asyncio.run(run())
    posts = [(path, body) for method, path, body in calls if method == "POST"]
    assert [path for path, _ in posts] == [
        "/api/conversations/c1/interrupt",
        "/api/conversations/c1/switch_acp_model",
        "/api/conversations/c1/events",
    ]
    assert posts[1][1] == {"model": "opencode/deepseek-v4.1-flash-free"}
    note = posts[2][1]
    assert note["run"] is True and "continues on deepseek-v4.1-flash-free" in note["content"][0]["text"]
