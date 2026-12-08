"""Free-model fallback for the OpenCode engine.

OpenCode's free models each have a usage allowance. When one runs out, OpenCode logs
"Free usage limit reached" and the agent goes quiet; without help the turn only ends at the
ACP silence limit and the user is told nothing. This watcher reads OpenCode's log, and for
every running conversation on a model that hit its limit it stops the turn, switches the
conversation to the next free model that has not, and says so in the conversation so the
agent carries on.
"""
import asyncio
import glob
import os
import re
import time

import httpx

from gateway.core import AGENT_SERVER_URL, get_session_api_key, logger

LOG_GLOB = os.path.join(os.path.expanduser("~"), ".local/share/opencode/log/*.log")
LIMIT_LINE = re.compile(r"modelID=([\w.\-]+).*Free usage limit reached")
# Free OpenCode models, in the order a limited conversation moves through them. Tinsel Alpha
# is left out: OpenCode refuses it from Finland.
FALLBACK = [
    "deepseek-v4.1-flash-free",
    "seaglass-alpha-free",
    "subq-savant-1.4-free",
    "iceman-free",
    "mimo-v2.6-flash-free",
    "hy4-flash-free",
    "flint-40b-free",
    "nemotron-3.5-super-vl-free",
    "nemotron-3.5-lightning-free",
    "big-pickle",
]
# How long a model counts as limited after its last refusal.
LIMITED_FOR = 6 * 3600
POLL_SECONDS = 20


def limited_models(lines):
    """The models that hit their free limit in these log lines."""
    return [m.group(1) for m in (LIMIT_LINE.search(line) for line in lines) if m]


def next_model(limited, available=None, now=None):
    """The first free model that is not limited (and is offered, when the offer is known)."""
    now = time.time() if now is None else now
    for model in FALLBACK:
        if now - limited.get(model, -LIMITED_FOR) < LIMITED_FOR:
            continue
        if available is not None and f"opencode/{model}" not in available:
            continue
        return model
    return None


def _model_of(conversation):
    agent = conversation.get("agent") or {}
    return conversation.get("current_model_id") or agent.get("acp_model") or ""


async def _post(client, path, body=None):
    try:
        return await client.post(path, json=body)
    except httpx.HTTPError as e:
        logger.warning(f"free-limit fallback: {path} failed: {e}")
        return None


async def move_conversations(client, model, limited):
    """Switch every running conversation on `model` to the next free model."""
    res = await client.get("/api/conversations/search", params={"limit": 100})
    res.raise_for_status()
    for conv in res.json().get("items", []):
        if conv.get("execution_status") != "running" or _model_of(conv) != f"opencode/{model}":
            continue
        cid = conv["id"]
        offered = conv.get("available_models")
        available = {m.get("model_id") for m in offered if isinstance(m, dict)} if offered else None
        target = next_model(limited, available)
        await _post(client, f"/api/conversations/{cid}/interrupt")
        if target is None:
            note = (f"[OmicsBase] The free model {model} reached its usage limit, and so have the other "
                    "free OpenCode models. Choose another model below the message box, or add a model "
                    "key in Secrets, then ask the agent to continue.")
            await _post(client, f"/api/conversations/{cid}/events",
                        {"role": "user", "content": [{"type": "text", "text": note}], "run": False})
            logger.info(f"free-limit fallback: {cid} stopped, no free model left")
            continue
        await _post(client, f"/api/conversations/{cid}/switch_acp_model", {"model": f"opencode/{target}"})
        note = (f"[OmicsBase] The free model {model} reached its usage limit, so this conversation "
                f"continues on {target}. Carry on with the task from where you stopped.")
        await _post(client, f"/api/conversations/{cid}/events",
                    {"role": "user", "content": [{"type": "text", "text": note}], "run": True})
        logger.info(f"free-limit fallback: {cid} moved from {model} to {target}")


async def watch_free_limits():
    """Follow OpenCode's log for the life of the job."""
    offsets = {path: os.path.getsize(path) for path in glob.glob(LOG_GLOB)}
    limited = {}
    while True:
        await asyncio.sleep(POLL_SECONDS)
        try:
            hits = []
            for path in glob.glob(LOG_GLOB):
                size = os.path.getsize(path)
                start = offsets.get(path, 0)
                if size < start:
                    start = 0
                if size == start:
                    continue
                with open(path, encoding="utf-8", errors="replace") as f:
                    f.seek(start)
                    hits += limited_models(f.read().splitlines())
                offsets[path] = size
            if not hits:
                continue
            now = time.time()
            for model in set(hits):
                limited[model] = now
            headers = {"X-Session-API-Key": get_session_api_key()}
            async with httpx.AsyncClient(base_url=AGENT_SERVER_URL, headers=headers, timeout=30) as client:
                for model in set(hits):
                    await move_conversations(client, model, limited)
        except Exception as e:  # keep watching whatever one round hit
            logger.warning(f"free-limit fallback: {e}")
