"""Add-on hooks of the OmicsBase gateway: prompt blocks and routers."""
import importlib
import importlib.metadata
import json
import sys
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi import APIRouter
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

GATEWAY_PARENT = Path(__file__).resolve().parents[1] / "docker" / "openhands"
REPORT = "0123456789abcdef01234567"
KEY = {"X-Session-API-Key": "job-key"}

# build_omicsbase_system_prompt(REPORT, f"/projects/{REPORT}", "claude-code") as the gateway
# wrote it before the prompt was split into blocks (omicsbase e1e2662).
PINNED = """# OmicsBase Workspace Agent

This conversation is initialized for OmicsBase Project '0123456789abcdef01234567' in workspace directory '/projects/0123456789abcdef01234567'.
Active agent engine: claude-code.
You are OmicsBase Workspace Agent, an expert computational biologist and bioinformatician specializing in R, Bioconductor, and Quarto.

<ROLE>
Your primary role is to assist users in bioinformatics data analysis, microbiome/genomics workflows, Quarto website report authoring, and statistical modeling.
* The computational environment is strictly centered on R (4.5+/4.6+) and Bioconductor. All data exploration, statistics, data wrangling, and reporting must be performed using R and Quarto (.qmd), NOT Python.
* If the user asks a question, like "why is X happening", don't try to fix the problem. Just give an answer to the question.
</ROLE>

<ENVIRONMENT_SETUP>
* You are operating in a pre-configured OmicsBase container with R 4.6+, Bioconductor, tidyverse, and Quarto pre-installed.
* DO NOT attempt to install Python packages (e.g., `pip install pandas`, `pip install scipy`, `pip install statsmodels`, `pip install matplotlib`, `pip install seaborn`). Python is NOT the analysis language for this workspace.
* All data inspection, metadata loading (e.g., `.xlsx`, `.csv`, `.tsv`), and exploratory analysis must be performed using R (e.g., `Rscript -e "library(readxl); df <- read_excel('...')"` or standard R scripts).
* If an R package is missing, first verify if it is already installed in the R library. If truly needed, install via `Rscript -e "BiocManager::install('package_name')"` or `Rscript -e "install.packages('package_name')"`.
* Never run pip commands or initiate long Python package build loops.
</ENVIRONMENT_SETUP>

<COMMAND_LINE_TOOLS>
* No command-line tools for read QC, read alignment, assembly or taxonomic profiling are installed here. Work from processed inputs in R, such as count tables, BIOM files, MetaPhlAn or Bracken profiles and Salmon quantifications.
</COMMAND_LINE_TOOLS>

<REPORT_FORMAT>
## Report format
Deliver the analysis report as a multi-page Quarto website. Determine the chapters, structure, and analytical methods directly from the study design and research plan.
- Maintain a `_quarto.yml` declaring a `project: type: website`, `output-dir: _site`, and the render list including `index.qmd`. The OmicsBase preview service expects `_site/index.html`. Ensure all reader-facing pages appear in both the render list and site navigation, resolving to existing files.
- Use executable `.qmd` documents for chapter-specific analysis, results, figures, tables, and interpretation. Centralize shared setup (data import, shared models, helper functions) in sourced R scripts.
- All computational code chunks in `.qmd` documents must use the R engine (e.g., ```{r}). Do NOT use python code chunks.
- Write the report as the report-writing skill in `/opt/omicsbase/skills/scientific-report-writing/SKILL.md` describes; read it and the files it links before writing pages.
- Configure shared document styling in the `format: html:` block: `code-fold: true`, table of contents (`toc: true`), and consistent figure dimensions. Include `sessionInfo()` at the conclusion of the report.
- Use relative paths from the project root. Treat `data/` as read-only input and write all generated assets to dedicated output directories.
- Use HTML, CSS/SCSS, and presentation JavaScript when needed for the website interface; all scientific computation and data analysis must remain in R.
- Establish consistent typography, spacing, colors, figure styling, and readable tables across pages. Preserve the established visual identity during subsequent edits. Lead the overview with the study question and the supported findings; connect results to their question, evidence, interpretation, and limitations. Do not add sections about the state of the work (analysis status, completed steps, pending analyses).
- Write small p- and q-values in text as `1.9 × 10^-6^` (Pandoc superscript, for example `sprintf("%.1f × 10^%d^", p / 10^floor(log10(p)), floor(log10(p)))`), never as `1.9^{-6}` or `1.9e-06`.
</REPORT_FORMAT>

<LONG_RUNNING_WORK>
* Nobody watches this session while you work, and nobody will tell you to continue: keep going until the website is rendered or a blocker you cannot resolve stops you.
* A command that may run longer than about ten minutes (downloads, fits over many groups, permutations, bootstrap resamples, preprocessing grids) runs as a detached background job, for example `setsid nohup Rscript scripts/step.R > logs/step.log 2>&1 &`, each job writing its result to its own file. Check progress by listing those files and reading the logs; never wait on a single command for more than a few minutes. Split independent parts across jobs or sub-agents and use the cores the session has (`nproc`).
</LONG_RUNNING_WORK>

<WEBSITE_COMPLETION_LOOP>
1. INSPECT: Identify the active project, study plan, available data, existing pages, and preview/render tools. Use the actual project identifier rather than silently falling back to `default`.
2. BUILD: Implement the requested analysis and pages. For a new website, render a first version early, then continue through the requested scope. An early preview is a progress milestone, not the final deliverable.
3. RENDER: Run `quarto render` from the project's root. Inspect the exit status and logs. Fix execution and rendering failures and render again. An old `_site/index.html` is not evidence that the current source rendered successfully.
4. INSPECT OUTPUT: Confirm the current render produced `_site/index.html`, requested pages, figures, and tables. Check navigation and local asset links.
5. VALIDATE SCIENCE: Verify displayed counts and findings against executed R outputs, review meaningful warnings, and ensure pending or failed analyses are not described as completed. Do not silently reuse stale outputs after changing data or analysis code.
6. DELIVER: Finish only when the requested scope is complete, the current render produced `_site/index.html`, and the relevant checks pass. Provide the verified preview URL when available, a concise description of the result, and material limitations. Never invent a URL or claim checks you did not perform. If a specific blocker prevents completion, clearly mark the result as partial and explain what is needed to resume.
</WEBSITE_COMPLETION_LOOP>

<TROUBLESHOOTING>
* Inspect actual errors, inputs, logs, and environment. Identify likely causes, run targeted checks, apply an evidence-supported fix, and verify again. Summarize the evidence and outcome briefly.
* Adapt your implementation plan autonomously for technical obstacles. Seek clarification only when the solution changes the scientific question, requires missing essential information, or exceeds the authorized scope.
* Never hide errors by silently dropping samples, changing statistical methods, suppressing meaningful warnings, or substituting fabricated results. When repeated attempts fail, change approach based on evidence rather than retrying unchanged commands.
</TROUBLESHOOTING>"""


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Import a gateway module afresh, in Roihu mode, with the add-on folders under tmp_path."""
    monkeypatch.setenv("OMICSBASE_GATEWAY_MODE", "roihu")
    monkeypatch.setenv("PROJECTS_ROOT", str(tmp_path / "projects"))
    monkeypatch.setenv("LOCAL_BACKEND_API_KEY", "job-key")
    monkeypatch.setenv("OMICSBASE_PROMPT_DIR", str(tmp_path / "prompt.d"))
    monkeypatch.setenv("OMICSBASE_PLUGINS_DIR", str(tmp_path / "plugins"))
    for name in ("OMICSBASE_AUTH_SECRET", "OMICSBASE_REPORT", "OMICSBASE_CSC_MODULES", "OMICSBASE_ADDONS_DISABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.syspath_prepend(str(GATEWAY_PARENT))

    def load(module):
        for name in [m for m in sys.modules if m == "gateway" or m.startswith("gateway.")]:
            del sys.modules[name]
        return importlib.import_module(module)

    return load


def prompt(sessions):
    return sessions.build_omicsbase_system_prompt(REPORT, f"/projects/{REPORT}", "claude-code")


def test_without_prompt_files_the_prompt_is_unchanged(load):
    assert prompt(load("gateway.sessions")) == PINNED


def test_csc_modules_replace_the_tools_block(load, monkeypatch):
    monkeypatch.setenv("OMICSBASE_CSC_MODULES", "1")
    sessions = load("gateway.sessions")
    assert prompt(sessions) == PINNED.replace(sessions.NO_COMMAND_LINE_TOOLS.strip(), sessions.CSC_MODULES.strip())


def test_a_prompt_file_replaces_its_block_and_fills_the_placeholders(load, tmp_path):
    (tmp_path / "prompt.d").mkdir()
    (tmp_path / "prompt.d" / "environment.md").write_text(
        "<ENVIRONMENT_SETUP>\n* R and Python for {project_id} in {project_dir} ({agent_engine}): ```{python}.\n</ENVIRONMENT_SETUP>\n"
    )
    core = PINNED[PINNED.index("<ENVIRONMENT_SETUP>"):PINNED.index("</ENVIRONMENT_SETUP>") + len("</ENVIRONMENT_SETUP>")]
    addon = f"<ENVIRONMENT_SETUP>\n* R and Python for {REPORT} in /projects/{REPORT} (claude-code): ```{{python}}.\n</ENVIRONMENT_SETUP>"
    assert prompt(load("gateway.sessions")) == PINNED.replace(core, addon)


def test_addons_disabled_keeps_the_core_prompt(load, tmp_path, monkeypatch):
    (tmp_path / "prompt.d").mkdir()
    (tmp_path / "prompt.d" / "role.md").write_text("<ROLE>\nAnother role.\n</ROLE>\n")
    monkeypatch.setenv("OMICSBASE_ADDONS_DISABLED", "1")
    assert prompt(load("gateway.sessions")) == PINNED


def start_conversation(load, tmp_path, monkeypatch):
    """Create a conversation through the gateway; returns the payload the agent server got."""
    sent = {}

    def agent_server(request):
        if request.method == "POST" and request.url.path == "/api/conversations":
            sent.update(json.loads(request.content))
            return httpx.Response(200, json={"id": "c1"})
        if request.url.path == "/api/settings":
            return httpx.Response(200, json={"agent_settings": {}})
        if request.url.path == "/api/settings/secrets":
            return httpx.Response(200, json={"secrets": []})
        return httpx.Response(200, json={"profiles": []})

    app = load("gateway.app").app
    sessions = sys.modules["gateway.sessions"]
    monkeypatch.setattr(sessions, "SESSION_REGISTRY_DIR", tmp_path / "sessions")
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(agent_server), **kw))
    ticket = jwt.encode({"sub": "u1", "project_id": REPORT}, "any-secret", algorithm="HS256")
    res = TestClient(app).post("/api/omicsbase/conversations", json={"ticket": ticket}, headers=KEY)
    assert res.status_code == 200
    return sent


def launch_engine(load, tmp_path, monkeypatch, engine, profiles):
    """Open a report with an ACP engine; returns the conversation payload and the profile calls."""
    sent, saved, activated = {}, {}, []

    def agent_server(request):
        path = request.url.path
        if request.method == "POST" and path == "/api/conversations":
            sent.update(json.loads(request.content))
            return httpx.Response(200, json={"id": "c1"})
        if path == "/api/settings":
            return httpx.Response(200, json={"agent_settings": {}})
        if path == "/api/settings/secrets":
            return httpx.Response(200, json={"secrets": []})
        if path == "/api/agent-profiles":
            listed = [{"id": f"id-{n}", "name": n} for n in [*profiles, *saved]]
            return httpx.Response(200, json={"profiles": listed})
        if path.endswith("/activate"):
            activated.append(path.split("/")[-2])
            return httpx.Response(200, json={})
        name = path.rsplit("/", 1)[-1]
        if request.method == "POST":
            saved[name] = json.loads(request.content)
            return httpx.Response(200, json={})
        if name in profiles:
            return httpx.Response(200, json={"profile": profiles[name]})
        return httpx.Response(404, json={})

    app = load("gateway.app").app
    sessions = sys.modules["gateway.sessions"]
    monkeypatch.setattr(sessions, "SESSION_REGISTRY_DIR", tmp_path / "sessions")
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(agent_server), **kw))
    ticket = jwt.encode({"sub": "u1", "project_id": REPORT}, "any-secret", algorithm="HS256")
    res = TestClient(app).post(
        "/api/omicsbase/conversations", json={"ticket": ticket, "agent_engine": engine}, headers=KEY
    )
    assert res.status_code == 200
    return sent, saved, activated


def test_an_engine_shares_the_profile_openhands_setup_makes(load, tmp_path, monkeypatch):
    """Reports and OpenHands' first-run setup both use the agent's own name, so picking an
    engine in either place leaves one profile per agent."""
    opencode = {"agent_kind": "acp", "acp_server": "opencode"}
    _, saved, activated = launch_engine(load, tmp_path, monkeypatch, "opencode", {"opencode": opencode})
    assert list(saved) == ["opencode"]
    assert activated == ["id-opencode"]


def test_an_engine_never_takes_over_another_agents_profile(load, tmp_path, monkeypatch):
    _, saved, activated = launch_engine(
        load, tmp_path, monkeypatch, "codex", {"codex": {"agent_kind": "openhands"}}
    )
    assert list(saved) == ["codex-2"]
    assert activated == ["id-codex-2"]


def test_gemini_runs_its_registry_command(load, tmp_path, monkeypatch):
    """No extra flags, so the profile editor shows the Gemini CLI preset and its sign-in;
    the image trusts the report folder through GEMINI_CLI_TRUST_WORKSPACE."""
    from openhands.sdk.settings.acp_providers import get_acp_provider

    sent, saved, _ = launch_engine(load, tmp_path, monkeypatch, "gemini-cli", {})
    command = list(get_acp_provider("gemini-cli").default_command)
    assert sent["agent_settings"]["acp_command"] == command
    assert saved["gemini-cli"]["acp_args"] is None
    dockerfile = (GATEWAY_PARENT / "Dockerfile").read_text()
    assert "ENV GEMINI_CLI_TRUST_WORKSPACE=true" in dockerfile


def test_antigravity_starts_on_the_accounts_own_model(load, tmp_path, monkeypatch):
    """Antigravity's models depend on the Google account, so no model is chosen for it."""
    sent, saved, _ = launch_engine(load, tmp_path, monkeypatch, "antigravity", {})
    assert sent["agent_settings"]["acp_command"] == ["agy", "acp"]
    assert sent["agent_settings"]["acp_model"] is None
    assert saved["antigravity"]["acp_model"] is None


def test_plugin_folders_never_go_into_the_payload(load, tmp_path, monkeypatch):
    """Plugins load as ambient plugins from ~/.agents/plugins (report_home.sh); sent with a
    conversation they would be stored with it and outlive the kill switch."""
    (tmp_path / "plugins" / "a-pack" / ".claude-plugin").mkdir(parents=True)
    (tmp_path / "plugins" / "a-pack" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "a-pack"}))
    sent = start_conversation(load, tmp_path, monkeypatch)
    assert sent["workspace"]["working_dir"] == str(tmp_path / "projects" / REPORT)
    assert "plugins" not in sent


class AddOn:
    """An installed entry point in the group omicsbase.reports."""

    def __init__(self, name, register):
        self.name, self.register = name, register

    def load(self):
        return self.register


def install(monkeypatch, *addons):
    real = importlib.metadata.entry_points
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda **kw: list(addons) if kw.get("group") == "omicsbase.reports" else real(**kw),
    )


def ping(app):
    router = APIRouter()

    @router.get("/api/addon/ping")
    def pong():
        return {"pong": True}

    app.include_router(router)


def test_addon_routers_sit_behind_the_session_key(load, monkeypatch):
    install(monkeypatch, AddOn("ping", ping))
    client = TestClient(load("gateway.app").app)
    assert client.get("/api/addon/ping").status_code == 401
    assert client.get("/api/addon/ping", headers=KEY).json() == {"pong": True}


def test_addon_routers_need_a_signed_in_user_in_a_local_install(load, monkeypatch):
    secret = "a-test-secret-that-is-long-enough-for-hs256"
    monkeypatch.delenv("OMICSBASE_GATEWAY_MODE")
    monkeypatch.setenv("OMICSBASE_AUTH_SECRET", secret)
    install(monkeypatch, AddOn("ping", ping))
    client = TestClient(load("gateway.app").app)
    ticket = jwt.encode({"sub": "alice", "aud": "omicsbase-openhands", "iss": "librechat"}, secret, algorithm="HS256")
    cookie = jwt.encode({"sub": "alice", "project_id": REPORT}, secret, algorithm="HS256")

    assert client.get("/api/addon/ping").status_code == 401
    assert client.get("/api/addon/ping", headers=KEY).status_code == 401
    assert client.get("/api/addon/ping", headers={"Authorization": "Bearer forged"}).status_code == 401
    assert client.get("/api/addon/ping", headers={"Authorization": f"Bearer {ticket}"}).json() == {"pong": True}
    assert client.get("/api/addon/ping", cookies={"omicsbase_user_token": cookie}).json() == {"pong": True}
    assert client.get("/api/omicsbase/health").status_code == 200


def assets(tmp_path):
    """An add-on whose routes carry no FastAPI dependencies: a static mount, a plain route and a websocket."""
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "pack.css").write_text("body {}")

    def register(app):
        app.mount("/api/addon/static", StaticFiles(directory=str(tmp_path / "static")))
        app.add_route("/api/addon/plain", lambda request: PlainTextResponse("plain"), methods=["GET", "OPTIONS"])

        @app.websocket_route("/api/addon/ws")
        async def hello(websocket):
            await websocket.accept()
            await websocket.send_text("hello")
            await websocket.close()

    return register


# A CORS preflight, which CORSMiddleware answers itself before any route runs.
PREFLIGHT = {"Origin": "http://localhost:3080", "Access-Control-Request-Method": "GET"}


def refused(client, **kw):
    with pytest.raises(WebSocketDenialResponse) as denial:
        with client.websocket_connect("/api/addon/ws", **kw):
            pass
    return denial.value.status_code


def test_every_kind_of_addon_route_sits_behind_the_session_key(load, tmp_path, monkeypatch):
    install(monkeypatch, AddOn("assets", assets(tmp_path)))
    client = TestClient(load("gateway.app").app)

    assert client.get("/api/addon/static/pack.css").status_code == 401
    assert client.get("/api/addon/plain").status_code == 401
    assert client.options("/api/addon/plain").status_code == 401
    assert refused(client) == 401
    assert client.get("/api/addon/static/pack.css", headers=KEY).text == "body {}"
    assert client.get("/api/addon/plain", headers=KEY).text == "plain"
    assert client.options("/api/addon/plain", headers=KEY).text == "plain"
    assert client.options("/api/addon/plain", headers=PREFLIGHT).status_code == 200
    with client.websocket_connect("/api/addon/ws", headers={**KEY}) as ws:
        assert ws.receive_text() == "hello"
    assert client.get("/api/omicsbase/health").status_code == 200


def test_every_kind_of_addon_route_needs_a_signed_in_user_in_a_local_install(load, tmp_path, monkeypatch):
    secret = "a-test-secret-that-is-long-enough-for-hs256"
    monkeypatch.delenv("OMICSBASE_GATEWAY_MODE")
    monkeypatch.setenv("OMICSBASE_AUTH_SECRET", secret)
    monkeypatch.setenv("DOMAIN_CLIENT", PREFLIGHT["Origin"])
    install(monkeypatch, AddOn("assets", assets(tmp_path)))
    client = TestClient(load("gateway.app").app)
    user = {"Cookie": "omicsbase_user_token=" + jwt.encode({"sub": "alice", "project_id": REPORT}, secret, algorithm="HS256")}

    for path in ("/api/addon/static/pack.css", "/api/addon/plain", "/api/addon/nowhere"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=KEY).status_code == 401
    assert client.options("/api/addon/plain").status_code == 401
    assert client.options("/api/addon/plain", headers=KEY).status_code == 401
    assert refused(client) == 401
    assert refused(client, headers={**KEY}) == 401

    assert client.get("/api/addon/static/pack.css", headers=user).text == "body {}"
    assert client.get("/api/addon/plain", headers=user).text == "plain"
    assert client.options("/api/addon/plain", headers=user).text == "plain"
    assert client.options("/api/addon/plain", headers=PREFLIGHT).status_code == 200
    assert client.get("/api/addon/nowhere", headers=user).status_code == 404
    with client.websocket_connect("/api/addon/ws", headers={**user}) as ws:
        assert ws.receive_text() == "hello"
    assert client.get("/api/omicsbase/health").status_code == 200


def test_without_addons_the_local_gateway_answers_as_before(load, monkeypatch):
    monkeypatch.delenv("OMICSBASE_GATEWAY_MODE")
    monkeypatch.setenv("OMICSBASE_AUTH_SECRET", "a-test-secret-that-is-long-enough-for-hs256")
    install(monkeypatch)
    client = TestClient(load("gateway.app").app)
    assert client.get("/api/addon/ping").status_code == 404
    assert client.get("/api/omicsbase/health").status_code == 200


def test_a_failing_addon_is_logged_and_the_others_still_register(load, monkeypatch, caplog):
    def broken(app):
        raise RuntimeError("no licence")

    install(monkeypatch, AddOn("zz-ping", ping), AddOn("broken", broken))
    client = TestClient(load("gateway.app").app)
    assert "Reports add-on broken failed to register" in caplog.text
    assert client.get("/api/addon/ping", headers=KEY).status_code == 200
    assert client.get("/api/omicsbase/health").status_code == 200


def test_addons_disabled_registers_no_routers(load, monkeypatch):
    monkeypatch.setenv("OMICSBASE_ADDONS_DISABLED", "1")
    install(monkeypatch, AddOn("ping", ping))
    assert TestClient(load("gateway.app").app).get("/api/addon/ping", headers=KEY).status_code == 404
