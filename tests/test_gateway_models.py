"""The install's model access lent to a report's agents (docker/openhands/gateway/models.py): the
gateway runs as a server between stand-ins for the install's model proxy and the agent server."""
import hmac
import http.client
import importlib
import json
import logging
import os
import re
import select
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
import uvicorn
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
REPORT = "0123456789abcdef01234567"
SESSION = {"X-Session-API-Key": "job-key"}
REPORTS_KEY = f"{'a' * 24}.{REPORT}.{'5' * 64}"  # for the install; agents get LENT, made from it
LENT = f"{'a' * 24}.{REPORT}.{hmac.new(REPORTS_KEY.encode(), b'agents', 'sha256').hexdigest()}"
OLDER = f"{'a' * 24}.{REPORT}.{'6' * 64}"  # made with an older launcher secret
FOREIGN = "sk-someones-own-key"
MASKED = "**********"
CLAUDE, CODEX, GEMINI = "claude-code", "codex", "gemini-cli"


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle_call(self):
        if self.headers.get("Transfer-Encoding") == "chunked":
            self.body = b""
            while size := int(self.rfile.readline(), 16):
                self.body += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
        else:
            self.body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.answer(self)

    do_GET = do_POST = do_PATCH = do_DELETE = handle_call

    def reply(self, status, body, **headers):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": len(body), **headers}.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.write(body)

    def piece(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))

    def start_pieces(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

    def log_message(self, *args):
        pass


class Install(Server):
    """The install's model proxy: it has the providers in `has`, those in `failing` give an error, and
    `respond` answers the calls that are not for a model list."""

    def __init__(self):
        self.has, self.failing, self.seen = {"anthropic", "openai", "gemini"}, set(), []
        self.respond = lambda call: call.reply(200, {"got": len(call.body)})
        super().__init__()

    def answer(self, call):
        self.seen.append(call)
        provider = call.path.split("/")[1]
        if provider not in self.has:
            call.reply(404, {"error": {"message": "The installation has no key for this provider."}})
        elif provider in self.failing:
            call.reply(503, {"error": {"message": "The Reports session could not be checked. Try again."}})
        elif call.command == "GET" and urlsplit(call.path).path.endswith("/models"):
            call.reply(200, {"data": []})
        else:
            self.respond(call)


class AgentServer(Server):
    """What the gateway uses of the agent server, as version 1.73.1 answers it."""

    def __init__(self):
        self.secrets, self.connections, self.subscription = [], [], False
        self.profiles, self.active, self.llm = {}, None, {"model": "gpt-5.6"}
        self.agents, self.conversations, self.asked = {}, [], []
        super().__init__()

    def save(self, name, active=False, **llm):
        self.profiles[name] = llm
        if active:
            self.active, self.llm = name, dict(llm)

    def answer(self, call):
        assert call.headers["X-Session-API-Key"] == "job-key"
        self.asked.append(f"{call.command} {call.path}")
        status, body = self.route(
            call.command, urlsplit(call.path).path, json.loads(call.body or "null"), call.headers.get("X-Expose-Secrets"))
        call.reply(status, body)

    def route(self, method, path, body, expose):
        name = path.split("/")[3] if path.count("/") > 2 else None
        if path == "/api/settings/secrets":
            return 200, {"secrets": [{"name": n} for n in self.secrets]}
        if path == "/api/settings" and method == "PATCH":
            assert body == {"agent_settings_diff": {"llm": None}}
            self.llm = {"model": "gpt-5.6"}
            return 200, {}
        if path == "/api/settings":
            llm, key = dict(self.llm), self.llm.get("api_key")
            if key and expose != "plaintext":
                llm["api_key"] = f"encrypted:{key}" if expose == "encrypted" else MASKED
            return 200, {"agent_settings": {"agent_kind": "openhands", "llm": llm},
                         "llm_api_key_is_set": bool(key), "active_profile": self.active}
        if path == "/api/llm/provider-connections":
            return 200, self.connections
        if path == "/api/llm/subscription/openai/status":
            return 200, {"connected": self.subscription}
        if path == "/api/profiles":
            return 200, {"active_profile": self.active, "profiles": [
                {"name": n, "model": p["model"], "base_url": p.get("base_url"), "api_key_set": bool(p.get("api_key"))}
                for n, p in self.profiles.items()]}
        if path.startswith("/api/profiles/"):
            if path.endswith("/activate"):
                self.active, self.llm = name, dict(self.profiles[name])
            elif method == "POST":
                self.profiles[name] = body["llm"]
            elif method == "GET":
                return 200, {"name": name, "config": self.profiles[name] if expose == "plaintext" else {}}
            elif any(name in (a["llm_profile_ref"], *(a["available_llm_profile_refs"] or [])) for a in self.agents.values()):
                return 409, {"detail": "referenced"}
            else:
                del self.profiles[name]
                self.active = None if self.active == name else self.active
            return 200, {}
        if path == "/api/agent-profiles":
            return 200, {"profiles": [{"id": f"id-{n}", "name": n, **a} for n, a in self.agents.items()]}
        if path.startswith("/api/agent-profiles/"):
            if method == "GET" and name in self.agents:
                return 200, {"profile": dict(self.agents[name])}
            if method == "GET":
                return 404, {}
            if not path.endswith("/activate"):
                self.agents[name] = {"llm_profile_ref": None, "available_llm_profile_refs": None, **body}
            return 200, {}
        if path == "/api/conversations":
            self.conversations.append(body)
            return 200, {"id": f"c{len(self.conversations)}"}
        raise AssertionError(f"unexpected {method} {path}")


def ticket():
    return {"ticket": jwt.encode({"sub": "u1", "project_id": REPORT}, "any-secret", algorithm="HS256")}


class Gateway:
    def __init__(self, url, agent):
        self.url, self.agent = url, agent
        self.client = httpx.Client(base_url=url, timeout=30, trust_env=False)

    def open(self):
        """What the app does when a report is opened."""
        answer = self.client.post("/api/omicsbase/session", json=ticket(), headers=SESSION)
        assert answer.status_code == 200

    def conversation(self, engine="openhands"):
        """The request a new conversation makes to the agent server."""
        answer = self.client.post(
            "/api/omicsbase/conversations", json={**ticket(), "agent_engine": engine}, headers=SESSION)
        assert answer.status_code == 200, answer.text
        return self.agent.conversations[-1]


@pytest.fixture
def install():
    return Install()


@pytest.fixture
def agent():
    return AgentServer()


@pytest.fixture
def start(install, agent, tmp_path, monkeypatch, caplog):
    """Start the gateway of a session, with the install's model access or without."""
    caplog.set_level(logging.INFO)
    for name in list(os.environ):
        if re.match("(ANTHROPIC|OPENAI|GEMINI|GOOGLE|LLM|CODEX|CLAUDE)_|OMICSBASE_|(HTTPS?|ALL|NO)_PROXY$", name, re.I):
            monkeypatch.delenv(name)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    (tmp_path / "home").mkdir()
    for name, value in {
        "HOME": tmp_path / "home", "PROJECTS_ROOT": tmp_path / "projects", "AGENT_SERVER_URL": agent.url,
        "OMICSBASE_GATEWAY_MODE": "roihu", "LOCAL_BACKEND_API_KEY": "job-key", "OMICSBASE_GATEWAY_PORT": port,
    }.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.syspath_prepend(str(ROOT / "docker" / "openhands"))
    running = []

    def stop():
        for server, thread in running:
            server.should_exit = server.force_exit = True
            thread.join(10)
        running.clear()

    def start(lends=True):
        stop()
        if lends:
            monkeypatch.setenv("OMICSBASE_SESSION_MODELS_URL", install.url)
            monkeypatch.setenv("OMICSBASE_SESSION_MODELS_KEY", REPORTS_KEY)
        else:
            monkeypatch.delenv("OMICSBASE_SESSION_MODELS_URL", raising=False)
        for name in [m for m in sys.modules if m == "gateway" or m.startswith("gateway.")]:
            del sys.modules[name]
        app = importlib.import_module("gateway.app").app
        monkeypatch.setattr(sys.modules["gateway.sessions"], "SESSION_REGISTRY_DIR", tmp_path / "sessions")
        server = uvicorn.Server(uvicorn.Config(app, port=port, lifespan="off", log_config=None, log_level="info"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        running.append((server, thread))
        while not server.started:
            assert thread.is_alive()
            time.sleep(0.01)
        return Gateway(f"http://127.0.0.1:{port}", agent)

    yield start
    stop()


@pytest.fixture
def gateway(start):
    return start()


# The route.

@pytest.mark.parametrize("path, key, sent, header", [
    ("/anthropic/v1/messages?beta=true", {"x-api-key": LENT}, "/anthropic/v1/messages?beta=true",
     ("x-api-key", REPORTS_KEY)),
    ("/anthropic/v1/messages", {"Authorization": f"Bearer {LENT}"}, "/anthropic/v1/messages",
     ("x-api-key", REPORTS_KEY)),
    ("/openai/v1/responses", {"Authorization": f"Bearer {LENT}"}, "/openai/v1/responses",
     ("authorization", f"Bearer {REPORTS_KEY}")),
    ("/gemini/v1beta/models/gemini-3.8-flash:streamGenerateContent?alt=sse", {"x-goog-api-key": LENT},
     "/gemini/v1beta/models/gemini-3.8-flash:streamGenerateContent?alt=sse", ("x-goog-api-key", REPORTS_KEY)),
    (f"/gemini/v1beta/models/gemini-3.8-flash:generateContent?key={LENT}&trace=1", {},
     "/gemini/v1beta/models/gemini-3.8-flash:generateContent", ("x-goog-api-key", REPORTS_KEY)),
])
def test_a_call_with_the_lent_key_reaches_the_install_with_what_it_needs(
        gateway, install, caplog, path, key, sent, header):
    install.respond = lambda call: call.reply(
        200, {"got": call.body.decode()}, request_id="r1", anthropic_ratelimit_tokens_remaining=5,
        Set_Cookie="a=b", X_Other="x")
    answer = gateway.client.post(f"/models{path}", content=b"question", headers={
        **key, "anthropic-version": "2023-06-01", "Content-Type": "application/json", "User-Agent": "agent/1",
        "Cookie": "session=1", "X-Other": "x", **SESSION})
    assert answer.status_code == 200 and answer.json() == {"got": "question"}
    assert answer.headers["request-id"] == "r1" and answer.headers["anthropic-ratelimit-tokens-remaining"] == "5"
    assert "set-cookie" not in answer.headers and "x-other" not in answer.headers
    [call] = install.seen
    assert call.path == sent
    assert {name.lower(): value for name, value in call.headers.items()} == {
        "host": install.url.removeprefix("http://"), "accept": "*/*", "accept-encoding": "identity",
        "connection": "keep-alive", "content-length": "8", "content-type": "application/json",
        "anthropic-version": "2023-06-01", "user-agent": "agent/1", header[0]: header[1]}
    assert LENT not in caplog.text and REPORTS_KEY not in caplog.text


@pytest.mark.parametrize("provider", ["anthropic", "openai", "gemini"])
def test_any_other_key_is_refused_in_the_container(gateway, install, caplog, provider):
    for query, headers in (
        ("", {"x-api-key": FOREIGN}),
        ("", {"Authorization": f"Bearer {FOREIGN}"}),
        ("", {"x-goog-api-key": FOREIGN}),
        (f"?key={FOREIGN}", {}),
        ("", {"x-api-key": LENT, "Authorization": f"Bearer {FOREIGN}"}),
        (f"?key={FOREIGN}", {"x-goog-api-key": LENT}),
        ("", {"x-api-key": LENT[:-1]}),
        ("", {"x-api-key": REPORTS_KEY}),
        ("", {}),
        ("", SESSION),
    ):
        answer = gateway.client.post(f"/models/{provider}/v1/messages{query}", headers=headers, content=b"x" * 5_000_000)
        assert answer.status_code == 401, (query, headers)
        message = answer.json()["error"]["message"]
        assert "new LLM profile" in message and "Start a new conversation" in message
    assert install.seen == []
    # httpx is this test's own client. LiteLLM masks a key in the access log; the gateway leaves out the whole query.
    logged = "\n".join(record.getMessage() for record in caplog.records if record.name != "httpx")
    assert f'"POST /models/{provider}/v1/messages HTTP/1.1" 401' in logged
    assert FOREIGN not in logged and "/v1/messages?" not in logged


def test_a_path_cannot_leave_the_three_providers(gateway, install):
    for target in (
        "/models/anthropic/../admin", "/models/anthropic/v1/../../admin", "/models/anthropic/v1/..",
        "/models/anthropic/./v1", "/models/anthropic/%2e%2e/admin", "/models/anthropic/..%2Fadmin",
        "/models/anthropic/%252e%252e/admin", "/models/anthropic/%2F%2Fevil.example/v1",
        "/models/anthropic//evil.example/v1", "/models/anthropic/http://evil.example/",
        "/models/http://evil.example/v1", "/models//evil.example/v1", "/models/anthropic@evil.example/v1",
        "/models/anthropic/v1%3Fkey=1", "/models/anthropic/v1%0d%0aX-Other:1", "/models/anthropic/v1\\..\\admin",
        "/models/other/v1/models", "/models/anthropic", "/models/anthropic/",
    ):
        connection = http.client.HTTPConnection(gateway.url.removeprefix("http://"), timeout=10)
        connection.request("GET", target, headers={"x-api-key": LENT, **SESSION})
        assert connection.getresponse().status in (400, 404), target  # 400: the server refuses the target itself
    assert install.seen == []


def test_a_request_of_40_mb_passes(gateway, install):
    size = 40 * 1024 * 1024
    parts = (b"x" * 65536 for _ in range(size // 65536))
    for content in (b"x" * size, parts):  # with its length, and in chunks
        answer = gateway.client.post("/models/anthropic/v1/messages", content=content, headers={"x-api-key": LENT})
        assert answer.status_code == 200 and answer.json() == {"got": size}


def test_an_answer_is_passed_on_as_it_arrives(gateway, install):
    first_read = threading.Event()

    def respond(call):
        call.start_pieces()
        call.piece(b"first")
        assert first_read.wait(10)
        call.piece(b"second")
        call.piece(b"")

    install.respond = respond
    with gateway.client.stream("POST", "/models/anthropic/v1/messages", headers={"x-api-key": LENT}) as answer:
        pieces = answer.iter_raw()
        assert answer.headers["content-type"] == "text/event-stream" and next(pieces) == b"first"
        first_read.set()
        assert b"".join(pieces) == b"second"


def test_an_answer_that_breaks_off_does_not_look_complete(gateway, install):
    def respond(call):
        call.start_pieces()
        call.piece(b"first")
        call.close_connection = True

    install.respond = respond
    with pytest.raises(httpx.RemoteProtocolError):
        gateway.client.post("/models/anthropic/v1/messages", headers={"x-api-key": LENT})


def test_a_providers_error_is_passed_on(gateway, install):
    install.respond = lambda call: call.reply(429, {"error": {"message": "slow down"}}, retry_after=7)
    answer = gateway.client.post("/models/openai/v1/responses", headers={"Authorization": f"Bearer {LENT}"})
    assert answer.status_code == 429 and answer.headers["retry-after"] == "7"
    assert answer.json() == {"error": {"message": "slow down"}}


@pytest.mark.parametrize("answering", [False, True])
def test_the_install_hears_when_the_agent_hangs_up(gateway, install, answering):
    asked, hung_up = threading.Event(), threading.Event()

    def respond(call):
        if answering:
            call.start_pieces()
            call.piece(b"first")
        asked.set()
        if select.select([call.connection], [], [], 10)[0] and call.connection.recv(1) == b"":
            hung_up.set()
        call.close_connection = True

    install.respond = respond
    connection = http.client.HTTPConnection(gateway.url.removeprefix("http://"), timeout=10)
    connection.request("POST", "/models/anthropic/v1/messages", body=b"question", headers={"x-api-key": LENT})
    assert asked.wait(10)
    connection.close()
    assert hung_up.wait(10)


@pytest.mark.parametrize("key", [LENT, FOREIGN])
def test_a_websocket_is_told_to_use_http(gateway, install, caplog, key):
    address = f"{gateway.url.replace('http', 'ws', 1)}/models/openai/v1/responses?key={key}"
    with pytest.raises(InvalidStatus) as refused:
        connect(address, additional_headers={"Authorization": f"Bearer {key}"}, proxy=None)
    assert refused.value.response.status_code == 426
    assert install.seen == [] and key not in caplog.text and "/v1/responses?" not in caplog.text


def test_the_install_is_reached_past_the_proxy_where_no_proxy_names_it(gateway, install, monkeypatch):
    ask = lambda: gateway.client.post("/models/anthropic/v1/messages", headers={"x-api-key": LENT}).status_code
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "localhost")
    assert ask() == 502
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    assert ask() == 200


def test_the_page_of_a_session_does_not_lead_to_the_route(gateway, monkeypatch):
    """The page server adds the session key to what a browser asks and sends it on by these paths."""
    monkeypatch.syspath_prepend(str(ROOT / "deployment" / "roihu"))
    routes = importlib.import_module("roihu_entrypoint").GATEWAY_ROUTES
    assert routes and not any(sys.modules["gateway.models"].MODELS_PATH.startswith(route) for route in routes)


def test_the_key_is_not_in_the_environment_of_what_the_gateway_starts(gateway):
    assert "OMICSBASE_SESSION_MODELS_KEY" not in os.environ


def test_without_models_to_lend_there_is_no_route(start, install):
    client = start(lends=False).client
    assert client.get("/models/anthropic/v1/models", headers={"x-api-key": LENT}).status_code == 401
    assert client.get("/models/anthropic/v1/models", headers={"x-api-key": LENT, **SESSION}).status_code == 404
    assert install.seen == []


# Claude Code, Codex and Gemini CLI.

PAIRS = {
    CLAUDE: ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "/models/anthropic"),
    CODEX: ("OPENAI_API_KEY", "OPENAI_BASE_URL", "/models/openai/v1"),
    GEMINI: ("GEMINI_API_KEY", "GEMINI_BASE_URL", "/models/gemini"),
}
SIGN_IN = {CLAUDE: ".claude/.credentials.json", CODEX: ".codex/auth.json", GEMINI: ".gemini/oauth_creds.json"}


def lent_pair(gateway, engine):
    key, address, path = PAIRS[engine]
    return {key: {"kind": "StaticSecret", "value": LENT}, address: {"kind": "StaticSecret", "value": gateway.url + path}}


def assert_nothing_lent(gateway, payload):
    assert LENT not in json.dumps(payload) and f"{gateway.url}/models" not in json.dumps(payload)


@pytest.mark.parametrize("engine", PAIRS)
def test_an_engine_gets_the_lent_key_and_its_address(gateway, agent, engine):
    assert gateway.conversation(engine)["secrets"] == lent_pair(gateway, engine)
    agent.secrets = ["GITHUB_TOKEN"]
    secrets = gateway.conversation(engine)["secrets"]
    assert secrets.pop("GITHUB_TOKEN")["kind"] == "LookupSecret" and secrets == lent_pair(gateway, engine)


@pytest.mark.parametrize("engine, names", [
    (CLAUDE, ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL"]),
    (CODEX, ["OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_AUTH_JSON", "OPENAI_BASE_URL", "CODEX_CONFIG"]),
    (GEMINI, ["GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_BASE_URL", "GOOGLE_APPLICATION_CREDENTIALS_JSON"]),
])
def test_a_key_token_or_address_of_ones_own_leaves_out_both(gateway, agent, engine, names):
    for name in names:
        agent.secrets = [name]
        payload = gateway.conversation(engine)
        assert list(payload["secrets"]) == [name] and payload["secrets"][name]["kind"] == "LookupSecret"
        assert_nothing_lent(gateway, payload)


@pytest.mark.parametrize("engine", PAIRS)
def test_a_sign_in_of_ones_own_leaves_out_both(gateway, tmp_path, engine):
    file = tmp_path / "home" / SIGN_IN[engine]
    file.parent.mkdir()
    file.write_text('{"tokens": {"refresh_token": "own"}}')
    assert "secrets" not in gateway.conversation(engine)
    file.unlink()
    file.mkdir()  # cannot be read as a file
    assert "secrets" not in gateway.conversation(engine)


def test_the_lent_key_that_codex_keeps_is_not_a_sign_in(gateway, tmp_path):
    file = tmp_path / "home" / SIGN_IN[CODEX]
    file.parent.mkdir()
    file.write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": LENT}))
    assert gateway.conversation(CODEX)["secrets"] == lent_pair(gateway, CODEX)


def test_an_engine_without_an_address_to_set_gets_nothing(gateway):
    for engine in ("pi", "antigravity", "opencode"):
        assert "secrets" not in gateway.conversation(engine), engine


def test_without_models_to_lend_a_conversation_has_no_secrets(start, agent):
    gateway = start(lends=False)
    gateway.open()
    for engine in ("openhands", *PAIRS, "pi", "antigravity", "opencode"):
        payload = gateway.conversation(engine)
        assert "secrets" not in payload, engine
        assert_nothing_lent(gateway, payload)
    assert agent.profiles == {}


def test_a_key_in_the_environment_still_fills_only_its_own_name(start, monkeypatch):
    gateway = start(lends=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "the-servers")
    assert gateway.conversation(CLAUDE)["secrets"] == {
        "ANTHROPIC_API_KEY": {"kind": "StaticSecret", "value": "the-servers"}}


# Default OpenHands.

def lent_llm(gateway, model="anthropic/claude-fable-5-1", path="/anthropic"):
    return {"model": model, "base_url": f"{gateway.url}/models{path}", "api_key": LENT}


def test_a_person_without_a_model_gets_the_lent_one(gateway, agent, install):
    gateway.open()
    assert agent.profiles == {"omicsbase-provided": lent_llm(gateway)} and agent.active == "omicsbase-provided"
    assert gateway.conversation()["agent_settings"]["llm"] == {**lent_llm(gateway), "api_key": f"encrypted:{LENT}"}
    gateway.open()
    assert sorted(call.path for call in install.seen) == [
        "/anthropic/v1/models", "/gemini/v1beta/models", "/openai/v1/models"]  # asked once
    agent.asked.clear()
    gateway.open()
    assert agent.asked == ["GET /api/profiles", "GET /api/profiles/omicsbase-provided"]


@pytest.mark.parametrize("has, model, path", [
    ({"openai", "gemini"}, "openai/gpt-6-astra", "/openai/v1"),
    ({"gemini"}, "gemini/gemini-3.8-flash", "/gemini/v1beta"),
])
def test_the_lent_model_is_of_a_provider_the_install_has(gateway, agent, install, has, model, path):
    install.has = has
    gateway.open()
    assert agent.profiles == {"omicsbase-provided": lent_llm(gateway, model, path)}


@pytest.mark.parametrize("own", ["profile", "settings", "connection", "subscription"])
def test_a_person_with_a_model_of_their_own_gets_no_profile(gateway, agent, own):
    if own == "profile":
        agent.save("mine", model="openai/gpt-4o", api_key=FOREIGN)
    elif own == "settings":
        agent.llm = {"model": "openai/gpt-4o", "api_key": FOREIGN}
    elif own == "connection":
        agent.connections = [{"id": "1", "api_key_set": True}]
    else:
        agent.subscription = True
    before = dict(agent.profiles), dict(agent.llm)
    gateway.open()
    assert (agent.profiles, agent.llm) == before and agent.active is None


def test_a_profile_of_ones_own_stays_active(gateway, agent):
    agent.save("mine", active=True, model="ollama/qwen", base_url="http://models.example.org")  # needs no key
    gateway.open()
    assert set(agent.profiles) == {"mine", "omicsbase-provided"} and agent.active == "mine"
    assert gateway.conversation()["agent_settings"]["llm"] == agent.profiles["mine"]
    agent.save("mine", active=True, model="openai/gpt-4o", api_key=FOREIGN)
    gateway.open()
    assert agent.active == "mine" and agent.llm["api_key"] == FOREIGN


@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("stale", [{"api_key": OLDER}, {"base_url": None}])
def test_a_lent_profile_that_is_out_of_date_is_refreshed(gateway, agent, active, stale):
    """Its model and options stay. The Reports page leaves out the address when it saves another model."""
    chosen = {**lent_llm(gateway, "openai/gpt-4o", "/openai/v1"), "reasoning_effort": "low"}
    agent.save("omicsbase-provided", active=active, **{**chosen, **stale})
    if not active:
        agent.save("mine", active=True, model="openai/gpt-4o", api_key=FOREIGN)
    gateway.open()
    assert agent.profiles["omicsbase-provided"] == chosen
    assert agent.llm == agent.profiles["omicsbase-provided" if active else "mine"]


@pytest.mark.parametrize("model", ["anthropic/claude-sonnet-5", "mistral/mistral-large"])
def test_a_lent_profile_of_a_provider_the_install_does_not_have_gets_another(gateway, agent, install, model):
    install.has = {"openai"}
    agent.save("omicsbase-provided", active=True, **lent_llm(gateway, model))
    gateway.open()
    lent = lent_llm(gateway, "openai/gpt-6-astra", "/openai/v1")
    assert agent.profiles == {"omicsbase-provided": lent} and agent.llm == lent


@pytest.mark.parametrize("failing", [{"anthropic"}, {"anthropic", "openai", "gemini"}])
def test_a_lent_profile_stays_when_its_provider_gives_no_answer(gateway, agent, install, failing):
    chosen = lent_llm(gateway, model="anthropic/claude-sonnet-5")
    agent.save("omicsbase-provided", active=True, **chosen)
    agents = {"default": {"llm_profile_ref": "omicsbase-provided", "available_llm_profile_refs": None}}
    agent.agents = {name: dict(profile) for name, profile in agents.items()}
    for install.failing in (failing, set()):
        gateway.open()
        assert agent.profiles == {"omicsbase-provided": chosen} and agent.active == "omicsbase-provided"
        assert agent.llm == chosen and agent.agents == agents


def test_a_provider_that_gave_no_answer_is_asked_for_again(gateway, agent, install):
    install.failing = {"anthropic", "openai", "gemini"}
    gateway.open()
    assert agent.profiles == {}
    install.failing = {"openai"}
    for _ in range(2):
        gateway.open()
        assert agent.profiles == {"omicsbase-provided": lent_llm(gateway)}
    asked = [call.path.split("/")[1] for call in install.seen]
    assert [asked.count(provider) for provider in ("anthropic", "openai", "gemini")] == [2, 3, 2]


def test_a_key_of_ones_own_in_the_lent_profile_stays(start, agent):
    gateway = start()
    typed = {**lent_llm(gateway), "api_key": FOREIGN}
    agent.save("omicsbase-provided", active=True, **typed)
    gateway.open()
    start(lends=False).open()
    assert agent.profiles == {"omicsbase-provided": typed} and agent.llm == typed


@pytest.mark.parametrize("model", ["anthropic/claude-sonnet-5", "claude-sonnet-5"])
def test_another_model_chosen_in_the_lent_profile_is_kept(gateway, agent, model):
    chosen = lent_llm(gateway, model)
    agent.save("omicsbase-provided", active=True, **chosen)
    gateway.open()
    assert agent.profiles == {"omicsbase-provided": chosen} and agent.llm == chosen


@pytest.mark.parametrize("own, address", [(False, True), (True, True), (False, False)])
def test_the_profile_goes_when_the_install_lends_no_more(start, agent, own, address):
    start().open()
    if not address:
        agent.save("omicsbase-provided", active=True, model="openai/gpt-4o", api_key=LENT)
    agent.agents = {
        "default": {"llm_profile_ref": "omicsbase-provided", "available_llm_profile_refs": None},
        "both": {"llm_profile_ref": "mine", "available_llm_profile_refs": ["mine", "omicsbase-provided"]},
        "claude-code": {"llm_profile_ref": None, "available_llm_profile_refs": None},
    }
    mine = {"model": "openai/gpt-4o", "api_key": FOREIGN}
    if own:
        agent.save("mine", active=True, **mine)
    start(lends=False).open()
    assert agent.profiles == ({"mine": mine} if own else {})
    assert agent.active == ("mine" if own else None) and agent.llm == (mine if own else {"model": "gpt-5.6"})
    assert agent.agents == {
        "default": {"llm_profile_ref": "mine" if own else "default", "available_llm_profile_refs": None},
        "both": {"llm_profile_ref": "mine", "available_llm_profile_refs": ["mine"]},
        "claude-code": {"llm_profile_ref": None, "available_llm_profile_refs": None},
    }


def test_an_install_that_does_not_answer_holds_a_session_up_only_shortly(gateway, agent, install):
    install.answer = lambda call: time.sleep(20)
    began = time.monotonic()
    gateway.open()
    assert time.monotonic() - began < 10 and agent.profiles == {}


def test_a_session_opens_when_the_install_cannot_be_reached(gateway, agent, install):
    install.shutdown()
    install.server_close()
    gateway.open()
    assert agent.profiles == {} and agent.active is None
    answer = gateway.client.post("/models/anthropic/v1/messages", headers={"x-api-key": LENT})
    assert answer.status_code == 502


# A model key of one's own (any install).

@pytest.mark.parametrize("lends", [True, False])
def test_a_saved_model_key_reaches_the_conversation(start, agent, lends):
    """The settings come with keys masked unless they are asked for encrypted, and a masked key is
    no key to the agent server."""
    agent.save("mine", active=True, model="openai/gpt-4o", api_key=FOREIGN)
    payload = start(lends).conversation()
    assert payload["agent_settings"]["llm"] == {"model": "openai/gpt-4o", "api_key": f"encrypted:{FOREIGN}"}
    assert payload["secrets_encrypted"] is True


def test_a_saved_key_does_not_go_to_an_address_the_server_sets(start, agent, monkeypatch):
    agent.save("mine", active=True, model="anthropic/claude-sonnet-5", api_key=FOREIGN)
    gateway = start(lends=False)
    server = {"model": "openai/qwen", "base_url": "http://models.example.org/v1"}
    monkeypatch.setenv("LLM_MODEL", server["model"])
    monkeypatch.setenv("LLM_BASE_URL", server["base_url"])
    assert gateway.conversation()["agent_settings"]["llm"] == server
    monkeypatch.setenv("LLM_API_KEY", "the-servers")
    assert gateway.conversation()["agent_settings"]["llm"] == {**server, "api_key": "the-servers"}
