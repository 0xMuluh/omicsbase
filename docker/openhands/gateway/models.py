"""The install's own model access, lent to a report's agents (OMICSBASE_SESSION_MODELS_URL in
reports_launcher.py).

Agents are given the address of this gateway, never the install's. A person can add a key to a
running conversation, sign in later or edit a profile, and their key would then go to the address
the agent already has. Here only the lent key passes: any other is refused inside the container.
The lent key is made from the report's key for the install, which would work from another report's
container too: an agent can print the key it was given, on a page it publishes for instance.
"""
import asyncio
import hmac
import os
import re
from pathlib import Path

import anyio
import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from openhands.sdk.settings.acp_providers import ACPProviderInfo
from starlette.requests import ClientDisconnect, HTTPConnection

from gateway.core import AGENT_SERVER_URL, MODELS_KEY, MODELS_URL, get_session_api_key, logger

# Under none of the paths the page server sends to the gateway (GATEWAY_ROUTES in
# roihu_entrypoint.py): only programs in the container reach it, on 127.0.0.1.
MODELS_PATH = "/models"
MODELS_ADDRESS = f"http://127.0.0.1:{os.environ.get('OMICSBASE_GATEWAY_PORT', '18002')}{MODELS_PATH}"

# Matched against the decoded path, from which the install's address is then made. No part of it
# starts with a dot.
CALL = re.compile(MODELS_PATH + r"/(anthropic|openai|gemini)((?:/[\w:-][\w.:-]*)+)", re.ASCII)
# <user>.<report>.<mac>, as the report's own key (_models_env in reports_launcher.py). A key made
# with an older launcher secret has this form too.
LENT_KEY = re.compile(r"[0-9a-f]{24}\.[0-9a-f]{24}\.[0-9a-f]{64}")
AGENTS_KEY = f"{MODELS_KEY.rpartition('.')[0]}.{hmac.new(MODELS_KEY.encode(), b'agents', 'sha256').hexdigest()}"
KEY_HEADERS = {"anthropic": "x-api-key", "openai": "authorization", "gemini": "x-goog-api-key"}
SENT_HEADERS = ("content-type", "content-encoding", "content-length", "user-agent",
                "anthropic-version", "anthropic-beta", "openai-beta", "session_id")
SENT_QUERY = ("alt", "beta", "limit", "after_id", "before_id", "pageSize", "pageToken")
RETURNED_HEADERS = re.compile(
    r"content-type|request-id|x-request-id|retry-after(-ms)?|x-should-retry|(anthropic|x)-ratelimit-.+")


def _refusal(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": {"message": message}}, status_code=status)


def _has_lent_key(caller: HTTPConnection) -> bool:
    """Whether the request carries the lent key, and no other."""
    given = {
        caller.headers.get("x-api-key"),
        caller.headers.get("x-goog-api-key"),
        caller.query_params.get("key"),
        re.sub("^bearer ", "", caller.headers.get("authorization", ""), flags=re.IGNORECASE),
    } - {None, ""}
    return bool(given) and all(hmac.compare_digest(key.encode(), AGENTS_KEY.encode()) for key in given)


class LentModels:
    """Answers MODELS_PATH, around the whole app: the session key is not asked for, and an answer
    that breaks off reaches the agent as broken off, which a middleware of the app would hide."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or not scope["path"].startswith(f"{MODELS_PATH}/"):
            await self.app(scope, receive, send)
            return
        caller = HTTPConnection(scope)
        lent = _has_lent_key(caller)
        query = [(name, value) for name, value in caller.query_params.multi_items() if name in SENT_QUERY]
        scope["query_string"] = b""  # the access log shows it, and it can hold a key
        call = CALL.fullmatch(scope["path"])
        if scope["type"] == "websocket":
            refusal = _refusal(426, "Use HTTP.")
        elif not lent:
            refusal = _refusal(401, "The installation's model access takes no other key. Save a key of your own "
                                    "under Settings, Secrets, or for Default OpenHands in a new LLM profile. "
                                    "Start a new conversation to use it, or to use a sign-in of your own.")
        elif not call:
            refusal = _refusal(404, "There is no such call.")
        else:
            await _forward(Request(scope, receive), *call.groups(), query, send)
            return
        await refusal(scope, receive, send)


async def _forward(request: Request, provider: str, path: str, query: list, send) -> None:
    headers = {name: request.headers[name] for name in SENT_HEADERS if name in request.headers}
    headers[KEY_HEADERS[provider]] = f"Bearer {MODELS_KEY}" if provider == "openai" else MODELS_KEY
    headers["accept-encoding"] = "identity"
    has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
    received = asyncio.Event()

    async def body():
        async for part in request.stream():
            yield part
        received.set()

    async def until_the_agent_hangs_up():
        if has_body:
            await received.wait()
        while (await request.receive())["type"] != "http.disconnect":
            pass
        tasks.cancel_scope.cancel()

    async def answer():
        started = False
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=10.0)) as client, client.stream(
                request.method, f"{MODELS_URL}/{provider}{path}", params=query, headers=headers,
                content=body() if has_body else None,
            ) as reply:
                returned = [(n, v) for n, v in reply.headers.raw if RETURNED_HEADERS.fullmatch(n.decode().lower())]
                await send({"type": "http.response.start", "status": reply.status_code, "headers": returned})
                started = True
                async for part in reply.aiter_raw():
                    await send({"type": "http.response.body", "body": part, "more_body": True})
                await send({"type": "http.response.body", "body": b""})
        except ClientDisconnect:
            pass
        except httpx.TransportError as e:
            if started:
                raise  # the server then cuts the agent's connection
            logger.warning(f"The install's model proxy could not be reached: {type(e).__name__}")
            refusal = _refusal(502, "The installation's model access cannot be reached.")
            await refusal(request.scope, request.receive, send)

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(until_the_agent_hangs_up)
        await answer()
        tasks.cancel_scope.cancel()


# The engines that can use the lent key, since they take the address of a provider's API: that
# address here, the saved names that mean a person has access of their own, and the file the engine
# writes when they sign in. Antigravity, Pi and OpenCode take no address.
LENT_ENGINES = {
    "claude-code": (
        "/anthropic",
        {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL",
         "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CONFIG_DIR"},
        ".claude/.credentials.json",
    ),
    "codex": (
        "/openai/v1",
        {"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_AUTH_JSON", "OPENAI_BASE_URL", "CODEX_CONFIG",
         "MODEL_PROVIDER", "CODEX_HOME"},
        ".codex/auth.json",
    ),
    "gemini-cli": (
        "/gemini",
        {"GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_BASE_URL", "GOOGLE_GEMINI_BASE_URL",
         "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_APPLICATION_CREDENTIALS_JSON",
         "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_CLOUD_PROJECT"},
        ".gemini/oauth_creds.json",
    ),
}


def _signed_in(file: str) -> bool:
    """Whether the person signed the engine in; a file that cannot be read counts as a sign-in.
    Codex writes the key it was given into the same file, so one with a lent key does not."""
    try:
        text = (Path.home() / file).read_text(errors="replace")
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return not LENT_KEY.search(text)


def lent_secrets(provider: ACPProviderInfo, saved: dict) -> dict:
    """The lent key and its address, always together, for an engine the person has no access of
    their own for; else nothing."""
    if not MODELS_KEY or provider.key not in LENT_ENGINES:
        return {}
    path, own_names, sign_in = LENT_ENGINES[provider.key]
    if own_names & saved.keys() or _signed_in(sign_in):
        return {}
    return {
        provider.api_key_env_var: {"kind": "StaticSecret", "value": AGENTS_KEY},
        provider.base_url_env_var: {"kind": "StaticSecret", "value": MODELS_ADDRESS + path},
    }


# Default OpenHands takes its model from an LLM profile. The lent one has this name, and the first
# of these models whose provider the install has: the model, its API's address here, and the list
# of models there. The models are those of ensure_llm_settings (sessions.py).
LENT_PROFILE = "omicsbase-provided"
LENT_MODELS = {
    "anthropic": ("anthropic/claude-fable-5-1", "/anthropic", "/v1/models"),
    "openai": ("openai/gpt-6-astra", "/openai/v1", "/models"),
    "gemini": ("gemini/gemini-3.8-flash", "/gemini/v1beta", "/models"),
}
_lends: dict[str, bool] = {}  # by provider, once the install has said whether it has a key for it
PLAINTEXT = {"X-Expose-Secrets": "plaintext"}


async def _ask_which_are_lent() -> None:
    """Ask for each provider's models: 404 means that the install has no key for it. Any other
    failure says nothing, and the provider is asked for again next time."""
    async with httpx.AsyncClient(timeout=5.0, headers={"x-api-key": AGENTS_KEY}) as client:
        async def ask(provider, path, models):
            answer = await client.get(f"{MODELS_ADDRESS}{path}{models}")
            if answer.status_code in (200, 404):
                _lends[provider] = answer.status_code == 200

        await asyncio.gather(
            *(ask(name, *paths) for name, (_, *paths) in LENT_MODELS.items() if name not in _lends),
            return_exceptions=True)


def _lent_llm(provider: str) -> dict:
    model, path, _ = LENT_MODELS[provider]
    return {"model": model, "base_url": MODELS_ADDRESS + path, "api_key": AGENTS_KEY}


def _is_lent(llm: dict) -> bool:
    return bool(LENT_KEY.fullmatch(llm.get("api_key") or ""))


def _provider(llm: dict) -> str:
    """Whose API a lent profile calls: the model's name says it, or else the address."""
    model, address = llm["model"], llm.get("base_url") or ""
    return (model if "/" in model else address.removeprefix(f"{MODELS_ADDRESS}/")).partition("/")[0]


async def _settings_llm(call) -> dict:
    return (await call("GET", "/api/settings", headers=PLAINTEXT))["agent_settings"].get("llm") or {}


async def ensure_lent_profile() -> None:
    """Keep the lent LLM profile in step with what the install lends: saved for a person with no
    model of their own, with the current key and address, and gone when nothing is lent. The model
    chosen in it stays while the install has its provider. A profile of the person's that is active
    stays active, and a lent profile into which they put a key of their own is theirs."""
    async with httpx.AsyncClient(
        base_url=AGENT_SERVER_URL, timeout=10.0, headers={"X-Session-API-Key": get_session_api_key()}
    ) as client:
        async def call(method, path, **kw):
            resp = await client.request(method, path, **kw)
            resp.raise_for_status()
            return resp.json()

        try:
            listed = await call("GET", "/api/profiles")
            profiles, active = listed["profiles"], listed["active_profile"]
            saved = None
            if any(p["name"] == LENT_PROFILE for p in profiles):
                saved = (await call("GET", f"/api/profiles/{LENT_PROFILE}", headers=PLAINTEXT))["config"]
                if not _is_lent(saved):
                    return
            if not MODELS_KEY:
                if saved:
                    await _remove_lent_profile(call, active)
                return

            own = not (saved and active) and (
                any(p["api_key_set"] and p["name"] != LENT_PROFILE for p in profiles)
                or (llm := await _settings_llm(call)).get("api_key") and not _is_lent(llm)
                or any(c["api_key_set"] for c in await call("GET", "/api/llm/provider-connections"))
                or (await call("GET", "/api/llm/subscription/openai/status"))["connected"]
            )
            if own and not saved:
                return
            await _ask_which_are_lent()
            provider = _provider(saved) if saved else None
            if _lends.get(provider, provider in LENT_MODELS):
                lent = {**saved, **_lent_llm(provider), "model": saved["model"]}
            else:
                lent = next((_lent_llm(name) for name in LENT_MODELS if _lends.get(name)), saved)
            if lent != saved:
                await call("POST", f"/api/profiles/{LENT_PROFILE}", json={"llm": lent, "include_secrets": True})
            # Activating it copies it into the settings, where conversations take their model from.
            if lent and ((active is None and not own) or (active == LENT_PROFILE and lent != saved)):
                await call("POST", f"/api/profiles/{LENT_PROFILE}/activate")
        except Exception as e:
            logger.warning(f"The lent model profile could not be brought up to date: {e!r}")


async def _remove_lent_profile(call, active: str | None) -> None:
    """Delete the lent profile. The agent server refuses that while an agent profile names it, so
    those get the person's active profile, or the name OpenHands gives a new account's."""
    other = active if active and active != LENT_PROFILE else "default"
    for listed in (await call("GET", "/api/agent-profiles"))["profiles"]:
        choices = listed["available_llm_profile_refs"]
        if listed["llm_profile_ref"] != LENT_PROFILE and not (isinstance(choices, list) and LENT_PROFILE in choices):
            continue
        path = f"/api/agent-profiles/{listed['name']}"
        profile = (await call("GET", path))["profile"]
        if profile["llm_profile_ref"] == LENT_PROFILE:
            profile["llm_profile_ref"] = other
        if isinstance(choices, list):
            profile["available_llm_profile_refs"] = [name for name in choices if name != LENT_PROFILE] or None
        await call("POST", path, json=profile)
    if _is_lent(await _settings_llm(call)):
        await call("PATCH", "/api/settings", json={"agent_settings_diff": {"llm": None}})
    await call("DELETE", f"/api/profiles/{LENT_PROFILE}")
