"""Session management, project conversation registry, and active thread auto-resolution."""
import os
import json
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Header
from fastapi.responses import JSONResponse
import httpx
from openhands.sdk.settings.acp_providers import get_acp_provider

from gateway.core import (
    ADDONS_DISABLED,
    AGENT_SERVER_URL,
    PROMPT_DIR,
    PROJECTS_ROOT,
    PROJECT_ID,
    ROIHU,
    SESSION_REGISTRY_DIR,
    require_session_report,
    CONVERSATIONS_DIR,
    logger,
    get_session_api_key,
)
from gateway.auth import TicketRequest, verify_ticket, get_authenticated_user, set_user_token
from gateway.models import ensure_lent_profile, lent_secrets

# Profile built from LLM_MODEL / LLM_BASE_URL / LLM_API_KEY and activated for Reports.
DEFAULT_PROFILE = "omicsbase-default"

# ACP engines offered in Reports. Launch commands and their pinned versions come from the
# OpenHands SDK registry, so they move with each OpenHands update. Per engine: the default
# model and each secret the agent needs with the environment variables it is filled from
# (first one set wins). Gemini CLI trusts the report folder through
# GEMINI_CLI_TRUST_WORKSPACE in the image (what its --skip-trust sets), so every engine runs
# its registry command unchanged and its profile opens as that agent in the profile editor.
_GOOGLE_KEY_VARS = ["GEMINI_API_KEY", "GOOGLE_KEY", "GOOGLE_API_KEY"]
ACP_ENGINES = {
    "claude-code": {
        "model": "opus[1m]",
        "secrets": {"ANTHROPIC_API_KEY": ["ANTHROPIC_API_KEY"]},
    },
    "codex": {
        "model": "gpt-5.5",
        "secrets": {"OPENAI_API_KEY": ["OPENAI_API_KEY"]},
    },
    "gemini-cli": {
        "model": "gemini-3.8-flash",
        "secrets": {"GEMINI_API_KEY": _GOOGLE_KEY_VARS, "GOOGLE_API_KEY": _GOOGLE_KEY_VARS},
    },
    # Antigravity signs in with a Google account (Google AI Pro/Ultra or free). The models
    # it offers depend on the account, so it starts on its own default model.
    "antigravity": {
        "model": None,
        "secrets": {"GEMINI_API_KEY": _GOOGLE_KEY_VARS},
    },
    "pi": {
        "model": "anthropic/claude-opus-5-5",
        "secrets": {"ANTHROPIC_API_KEY": ["ANTHROPIC_API_KEY"]},
    },
    # OpenCode runs on OpenCode's own free models, which need no key; no paid key is passed to it.
    "opencode": {
        "model": "opencode/deepseek-v4.1-flash-free",
        "secrets": {},
    },
}

# A turn ends after this long without any activity from the ACP agent (the SDK default is 30
# minutes). Report agents wait on long R jobs, so they get two hours.
ACP_PROMPT_TIMEOUT = 7200.0

router = APIRouter(tags=["sessions"])


def _get_project_conversations(user_id: str, project_id: str) -> list[dict]:
    if not user_id or not project_id or not SESSION_REGISTRY_DIR.is_dir():
        return []

    results = []
    for reg_file in SESSION_REGISTRY_DIR.glob("*.json"):
        try:
            data = json.loads(reg_file.read_text())
            if str(data.get("user_id")) == str(user_id) and str(data.get("project_id")) == str(project_id):
                cid = data.get("conversation_id")
                if not cid:
                    continue
                norm_cid = cid.replace("-", "")
                meta_file = CONVERSATIONS_DIR / norm_cid / "meta.json"
                title = None
                if meta_file.is_file():
                    try:
                        m = json.loads(meta_file.read_text())
                        title = m.get("title")
                    except Exception:
                        pass

                events_dir = CONVERSATIONS_DIR / norm_cid / "events"
                event_count = len(list(events_dir.glob("*.json"))) if events_dir.is_dir() else 0
                created_at = data.get("created_at")

                results.append({
                    "conversation_id": cid,
                    "title": title or f"Conversation {cid[:5]}",
                    "created_at": created_at,
                    "event_count": event_count,
                    "agent_engine": data.get("agent_engine", "openhands"),
                })
        except Exception:
            pass

    # Sort: conversations with events first by created_at desc, then others by created_at desc
    results.sort(key=lambda x: (1 if x["event_count"] > 0 else 0, x["created_at"] or 0), reverse=True)
    return results


async def ensure_llm_settings():
    api_key = get_session_api_key()
    headers = {"X-Session-API-Key": api_key}
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            # 1. Synchronize Provider Connections
            try:
                conns_resp = await client.get(f"{AGENT_SERVER_URL}/api/llm/provider-connections", headers=headers)
                existing_conns = conns_resp.json() if conns_resp.status_code == 200 else []
                existing_by_prov = {c.get("provider"): c.get("id") for c in existing_conns if isinstance(c, dict)}
            except Exception:
                existing_by_prov = {}

            def _is_valid(val: Optional[str]) -> bool:
                if not val:
                    return False
                v = str(val).strip()
                return bool(v and not v.startswith("your_") and not v.endswith("_here"))

            conns_to_ensure = []
            if _is_valid(os.environ.get("GOOGLE_KEY")) or _is_valid(os.environ.get("GEMINI_API_KEY")):
                conns_to_ensure.append({
                    "display_name": "Google Gemini",
                    "provider": "gemini",
                    "api_key": os.environ.get("GOOGLE_KEY") or os.environ.get("GEMINI_API_KEY")
                })
            if _is_valid(os.environ.get("ANTHROPIC_API_KEY")):
                conns_to_ensure.append({
                    "display_name": "Anthropic Claude",
                    "provider": "anthropic",
                    "api_key": os.environ["ANTHROPIC_API_KEY"]
                })
            if _is_valid(os.environ.get("OPENAI_API_KEY")):
                conns_to_ensure.append({
                    "display_name": "OpenAI",
                    "provider": "openai",
                    "api_key": os.environ["OPENAI_API_KEY"]
                })
            if _is_valid(os.environ.get("GROQ_API_KEY")):
                conns_to_ensure.append({
                    "display_name": "Groq",
                    "provider": "groq",
                    "api_key": os.environ["GROQ_API_KEY"]
                })
            if _is_valid(os.environ.get("BAI_API_KEY")) or _is_valid(os.environ.get("LLM_API_KEY")):
                conns_to_ensure.append({
                    "display_name": "BAI / GLM",
                    "provider": "custom",
                    "base_url": os.environ.get("BAI_BASE_URL") or os.environ.get("LLM_BASE_URL", "https://api.b.ai/v1"),
                    "api_key": os.environ.get("BAI_API_KEY") or os.environ.get("LLM_API_KEY", "")
                })

            for conn in conns_to_ensure:
                try:
                    prov = conn["provider"]
                    if prov in existing_by_prov:
                        cid = existing_by_prov[prov]
                        await client.patch(f"{AGENT_SERVER_URL}/api/llm/provider-connections/{cid}", headers=headers, json=conn)
                    else:
                        await client.post(f"{AGENT_SERVER_URL}/api/llm/provider-connections", headers=headers, json=conn)
                except Exception:
                    pass

            # 2. Synchronize Named Profiles
            profiles_to_ensure = []

            # Google Gemini
            gkey = os.environ.get("GOOGLE_KEY") or os.environ.get("GEMINI_API_KEY")
            if _is_valid(gkey):
                profiles_to_ensure.extend([
                    ("google-gemini-3.8-flash", {"model": "gemini/gemini-3.8-flash", "api_key": gkey}),
                    ("google-gemini-3.7-flash", {"model": "gemini/gemini-3.7-flash", "api_key": gkey}),
                    ("google-gemini-3.6-flash", {"model": "gemini/gemini-3.6-flash", "api_key": gkey}),
                    ("google-gemini-3.1-pro", {"model": "gemini/gemini-3.1-pro-preview", "api_key": gkey}),
                    ("google-gemini-3.1-flash-lite", {"model": "gemini/gemini-3.1-flash-lite-preview", "api_key": gkey}),
                    ("google-gemini", {"model": "gemini/gemini-3.6-flash", "api_key": gkey}),
                ])

            # OpenAI
            okey = os.environ.get("OPENAI_API_KEY")
            if _is_valid(okey):
                profiles_to_ensure.extend([
                    ("openai-gpt-6-astra", {"model": "openai/gpt-6-astra", "api_key": okey}),
                    ("openai-o3-mini", {"model": "openai/o3-mini", "api_key": okey}),
                    ("openai-o1", {"model": "openai/o1", "api_key": okey}),
                    ("openai-gpt-4o", {"model": "openai/gpt-4o", "api_key": okey}),
                    ("openai-gpt-4o-mini", {"model": "openai/gpt-4o-mini", "api_key": okey}),
                    ("openai-astra", {"model": "openai/gpt-6-astra", "api_key": okey}),
                ])

            # Anthropic
            akey = os.environ.get("ANTHROPIC_API_KEY")
            if _is_valid(akey):
                profiles_to_ensure.extend([
                    ("anthropic-claude-fable-5.1", {"model": "anthropic/claude-fable-5-1", "api_key": akey}),
                    ("anthropic-claude-opus-5", {"model": "anthropic/claude-opus-5", "api_key": akey}),
                    ("anthropic-claude-sonnet-5", {"model": "anthropic/claude-sonnet-5", "api_key": akey}),
                    ("anthropic-claude-sonnet-4", {"model": "anthropic/claude-sonnet-4-20250514", "api_key": akey}),
                    ("anthropic-claude-haiku-4.5", {"model": "anthropic/claude-haiku-4-5", "api_key": akey}),
                    ("anthropic-claude", {"model": "anthropic/claude-fable-5-1", "api_key": akey}),
                ])

            # Groq
            gqkey = os.environ.get("GROQ_API_KEY")
            if _is_valid(gqkey):
                profiles_to_ensure.extend([
                    ("groq-gpt-oss-120b", {"model": "groq/openai/gpt-oss-120b", "api_key": gqkey}),
                    ("groq-compound", {"model": "groq/groq/compound", "api_key": gqkey}),
                    ("groq-compound-mini", {"model": "groq/groq/compound-mini", "api_key": gqkey}),
                    ("groq-qwen-27b", {"model": "groq/qwen/qwen3.8-27b", "api_key": gqkey}),
                    ("groq-gpt-oss-20b", {"model": "groq/openai/gpt-oss-20b", "api_key": gqkey}),
                    ("groq-llama", {"model": "groq/openai/gpt-oss-120b", "api_key": gqkey}),
                ])

            # BAI / GLM
            bkey = os.environ.get("BAI_API_KEY")
            burl = os.environ.get("BAI_BASE_URL", "https://api.b.ai/v1")
            if _is_valid(bkey):
                profiles_to_ensure.extend([
                    ("bai-glm-5.3-flash", {"model": "openai/glm-5.3-flash", "base_url": burl, "api_key": bkey}),
                    ("bai-glm-5.3", {"model": "openai/glm-5.3", "base_url": burl, "api_key": bkey}),
                    ("bai-glm-5.2", {"model": "openai/glm-5.2", "base_url": burl, "api_key": bkey}),
                    ("bai-glm-5.1", {"model": "openai/glm-5.1", "base_url": burl, "api_key": bkey}),
                    ("bai-qwen3.8-flash", {"model": "openai/qwen3.8-flash", "base_url": burl, "api_key": bkey}),
                    ("bai-glm-flash", {"model": "openai/glm-5.3-flash", "base_url": burl, "api_key": bkey}),
                ])

            # The Reports default, set by LLM_MODEL / LLM_BASE_URL / LLM_API_KEY.
            default_llm = {
                "model": os.environ.get("LLM_MODEL", "openai/glm-5.3-flash"),
                "base_url": os.environ.get("LLM_BASE_URL", "https://api.b.ai/v1"),
                "api_key": os.environ.get("LLM_API_KEY", ""),
            }
            profiles_to_ensure.append((DEFAULT_PROFILE, default_llm))

            for name, llm_conf in profiles_to_ensure:
                try:
                    await client.post(
                        f"{AGENT_SERVER_URL}/api/profiles/{name}",
                        headers=headers,
                        json={"llm": llm_conf, "include_secrets": True}
                    )
                except Exception:
                    pass

            # 3. Activate the Reports default profile (this also sets the settings' LLM)
            try:
                await client.post(f"{AGENT_SERVER_URL}/api/profiles/{DEFAULT_PROFILE}/activate", headers=headers)
            except Exception:
                pass
        except Exception as e:
            logger.warning(f"Could not initialize agent server LLM settings: {e}")


# Command-line tools: CSC's bio-apps in Roihu jobs (reports.sbatch sets OMICSBASE_CSC_MODULES=1),
# none elsewhere.
CSC_MODULES = """
<COMMAND_LINE_TOOLS>
* CSC's bio-apps collection of command-line bioinformatics tools is available through Lmod: run `module load bio-apps/v202603`, then load the tool (e.g. `module load fastp/1.3.6`). Find a tool and its versions with `module spider <name>`.
* CSC's reference databases (Kraken 2, MetaPhlAn, BLAST, DIAMOND) are under /dataset/project_2020345; the modules set KRAKEN2_DB_PATH and METAPHLAN_DB_DIR.
* Load only the modules a step needs: tool versions can clash. Continue the analysis and the report in R.
</COMMAND_LINE_TOOLS>
"""
NO_COMMAND_LINE_TOOLS = """
<COMMAND_LINE_TOOLS>
* No command-line tools for read QC, read alignment, assembly or taxonomic profiling are installed here. Work from processed inputs in R, such as count tables, BIOM files, MetaPhlAn or Bracken profiles and Salmon quantifications.
</COMMAND_LINE_TOOLS>
"""


# The Reports system prompt: named blocks in this order, joined by blank lines. A file
# <OMICSBASE_PROMPT_DIR>/<block>.md replaces its block. {project_id}, {project_dir} and
# {agent_engine} are filled in with str.replace, so other braces (R chunk headers) stay as written.
PROMPT_BLOCKS = {
    "header": """
# OmicsBase Workspace Agent

This conversation is initialized for OmicsBase Project '{project_id}' in workspace directory '{project_dir}'.
Active agent engine: {agent_engine}.
You are OmicsBase Workspace Agent, an expert computational biologist and bioinformatician specializing in R, Bioconductor, and Quarto.
""",
    "role": """
<ROLE>
Your primary role is to assist users in bioinformatics data analysis, microbiome/genomics workflows, Quarto website report authoring, and statistical modeling.
* The computational environment is strictly centered on R (4.5+/4.6+) and Bioconductor. All data exploration, statistics, data wrangling, and reporting must be performed using R and Quarto (.qmd), NOT Python.
* If the user asks a question, like "why is X happening", don't try to fix the problem. Just give an answer to the question.
</ROLE>
""",
    "environment": """
<ENVIRONMENT_SETUP>
* You are operating in a pre-configured OmicsBase container with R 4.6+, Bioconductor, tidyverse, and Quarto pre-installed.
* DO NOT attempt to install Python packages (e.g., `pip install pandas`, `pip install scipy`, `pip install statsmodels`, `pip install matplotlib`, `pip install seaborn`). Python is NOT the analysis language for this workspace.
* All data inspection, metadata loading (e.g., `.xlsx`, `.csv`, `.tsv`), and exploratory analysis must be performed using R (e.g., `Rscript -e "library(readxl); df <- read_excel('...')"` or standard R scripts).
* If an R package is missing, first verify if it is already installed in the R library. If truly needed, install via `Rscript -e "BiocManager::install('package_name')"` or `Rscript -e "install.packages('package_name')"`.
* Never run pip commands or initiate long Python package build loops.
</ENVIRONMENT_SETUP>
""",
    "tools": NO_COMMAND_LINE_TOOLS,
    "report_format": """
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
""",
    "long_running_work": """
<LONG_RUNNING_WORK>
* Nobody watches this session while you work, and nobody will tell you to continue: keep going until the website is rendered or a blocker you cannot resolve stops you.
* A command that may run longer than about ten minutes (downloads, fits over many groups, permutations, bootstrap resamples, preprocessing grids) runs as a detached background job, for example `setsid nohup Rscript scripts/step.R > logs/step.log 2>&1 &`, each job writing its result to its own file. Check progress by listing those files and reading the logs; never wait on a single command for more than a few minutes. Split independent parts across jobs or sub-agents and use the cores the session has (`nproc`).
</LONG_RUNNING_WORK>
""",
    "website_completion_loop": """
<WEBSITE_COMPLETION_LOOP>
1. INSPECT: Identify the active project, study plan, available data, existing pages, and preview/render tools. Use the actual project identifier rather than silently falling back to `default`.
2. BUILD: Implement the requested analysis and pages. For a new website, render a first version early, then continue through the requested scope. An early preview is a progress milestone, not the final deliverable.
3. RENDER: Run `quarto render` from the project's root. Inspect the exit status and logs. Fix execution and rendering failures and render again. An old `_site/index.html` is not evidence that the current source rendered successfully.
4. INSPECT OUTPUT: Confirm the current render produced `_site/index.html`, requested pages, figures, and tables. Check navigation and local asset links.
5. VALIDATE SCIENCE: Verify displayed counts and findings against executed R outputs, review meaningful warnings, and ensure pending or failed analyses are not described as completed. Do not silently reuse stale outputs after changing data or analysis code.
6. DELIVER: Finish only when the requested scope is complete, the current render produced `_site/index.html`, and the relevant checks pass. Provide the verified preview URL when available, a concise description of the result, and material limitations. Never invent a URL or claim checks you did not perform. If a specific blocker prevents completion, clearly mark the result as partial and explain what is needed to resume.
</WEBSITE_COMPLETION_LOOP>
""",
    "troubleshooting": """
<TROUBLESHOOTING>
* Inspect actual errors, inputs, logs, and environment. Identify likely causes, run targeted checks, apply an evidence-supported fix, and verify again. Summarize the evidence and outcome briefly.
* Adapt your implementation plan autonomously for technical obstacles. Seek clarification only when the solution changes the scientific question, requires missing essential information, or exceeds the authorized scope.
* Never hide errors by silently dropping samples, changing statistical methods, suppressing meaningful warnings, or substituting fabricated results. When repeated attempts fail, change approach based on evidence rather than retrying unchanged commands.
</TROUBLESHOOTING>
""",
}


def _prompt_block(name: str, default: str) -> str:
    path = PROMPT_DIR / f"{name}.md"
    if ADDONS_DISABLED or not path.is_file():
        return default
    try:
        return path.read_text()
    except (OSError, ValueError) as exc:
        logger.warning(f"Prompt block {path} could not be read; using the core's: {exc}")
        return default


def build_omicsbase_system_prompt(project_id: str, project_dir: str, agent_engine: str) -> str:
    blocks = PROMPT_BLOCKS
    if os.environ.get("OMICSBASE_CSC_MODULES") == "1":
        blocks = {**PROMPT_BLOCKS, "tools": CSC_MODULES}
    prompt = "\n\n".join(_prompt_block(name, text).strip() for name, text in blocks.items())
    for key, value in (("{project_id}", project_id), ("{project_dir}", project_dir), ("{agent_engine}", agent_engine)):
        prompt = prompt.replace(key, value)
    return prompt


@router.post("/api/omicsbase/session")
async def session(
    data: Optional[TicketRequest] = None,
    authorization: Optional[str] = Header(None),
):
    ticket = (data.ticket if data and data.ticket else None) or (authorization.replace("Bearer ", "") if authorization else None)
    if not ticket:
        raise HTTPException(status_code=401, detail="Ticket required")
    claims = verify_ticket(ticket)

    # Ensure Agent Server has LLM credentials configured (on Roihu users bring their own, and a
    # server install can lend its model access to its sessions)
    if ROIHU:
        await ensure_lent_profile()
    else:
        await ensure_llm_settings()

    user_id = str(claims.get("sub"))
    project_id = str(claims.get("project_id"))
    require_session_report(project_id)

    project_convos = _get_project_conversations(user_id, project_id)

    convo_id = data.conversation_id if data and data.conversation_id else None
    convo_valid = True
    if convo_id:
        api_key = get_session_api_key()
        headers = {"X-Session-API-Key": api_key}
        async with httpx.AsyncClient(timeout=5.0) as client:
            try:
                chk = await client.get(f"{AGENT_SERVER_URL}/api/conversations/{convo_id}", headers=headers)
                if chk.status_code == 404:
                    convo_valid = False
            except Exception:
                convo_valid = False

    current_convo_events = 0
    if convo_id:
        for c in project_convos:
            if c.get("conversation_id") == convo_id:
                current_convo_events = c.get("event_count", 0)
                break

    # Auto-resolve to most active/recent session if missing, invalid, or empty while active conversations exist
    if not convo_id or not convo_valid or (current_convo_events == 0 and project_convos and project_convos[0].get("event_count", 0) > 0):
        if project_convos:
            best_convo = project_convos[0]
            convo_id = best_convo["conversation_id"]
            convo_valid = True
        else:
            convo_id = None
            convo_valid = False

    resp = JSONResponse(content={
        "status": "ok",
        "user_id": user_id,
        "project_id": project_id,
        "conversation_id": convo_id,
        "conversation_valid": convo_valid,
        "conversations": project_convos,
    })
    user_theme = (data.theme if data and hasattr(data, "theme") and data.theme else "dark").lower()
    resp.set_cookie(key="omicsbase_theme", value=user_theme, max_age=86400 * 7, path="/", samesite="lax")
    set_user_token(resp, user_id, project_id)
    return resp


# OpenHands' own agent profile; picking Default OpenHands in Reports makes it active again.
DEFAULT_AGENT_PROFILE = "default"
MAX_ACP_PROFILE_NAMES = 10


async def _acp_profile_name(client: httpx.AsyncClient, headers: dict, acp_server: str) -> str:
    """The engine's agent profile, named as OpenHands' first-run setup names it (codex,
    codex-2, …), so an engine picked in Reports and in that setup share one profile."""
    for attempt in range(1, MAX_ACP_PROFILE_NAMES + 1):
        name = acp_server if attempt == 1 else f"{acp_server}-{attempt}"
        resp = await client.get(f"{AGENT_SERVER_URL}/api/agent-profiles/{name}", headers=headers)
        if resp.status_code == 404:
            return name
        resp.raise_for_status()
        profile = resp.json().get("profile") or {}
        if profile.get("agent_kind") == "acp" and profile.get("acp_server") == acp_server:
            return name
    raise HTTPException(status_code=409, detail=f"No free agent profile name for {acp_server}")


async def _saved_secrets(client: httpx.AsyncClient, headers: dict) -> dict:
    """Every secret the user saved under Settings → Secrets, as a reference the agent server
    resolves from its own store when the agent starts (as the OpenHands frontend sends them),
    so keys reach ACP agents on Roihu without passing through the gateway."""
    resp = await client.get(f"{AGENT_SERVER_URL}/api/settings/secrets", headers=headers)
    resp.raise_for_status()
    return {
        item["name"]: {
            "kind": "LookupSecret",
            "url": f"/api/settings/secrets/{quote(item['name'], safe='')}",
            "headers": {"X-Session-API-Key": headers["X-Session-API-Key"]},
        }
        for item in resp.json().get("secrets", [])
    }


async def _activate_agent_profile(client: httpx.AsyncClient, headers: dict, name: str, body: dict | None):
    """Make the chosen engine the active agent profile (saving it first for an ACP engine),
    so the composer, its send check and New Chat follow the engine picked in Reports."""
    if body is not None:
        saved = await client.post(f"{AGENT_SERVER_URL}/api/agent-profiles/{name}", headers=headers, json=body)
        saved.raise_for_status()
    listed = await client.get(f"{AGENT_SERVER_URL}/api/agent-profiles", headers=headers)
    listed.raise_for_status()
    profile_id = next((p["id"] for p in listed.json().get("profiles", []) if p.get("name") == name), None)
    if profile_id:
        activated = await client.post(f"{AGENT_SERVER_URL}/api/agent-profiles/{profile_id}/activate", headers=headers)
        activated.raise_for_status()


@router.post("/api/omicsbase/conversations")
async def create_conversation(
    data: Optional[TicketRequest] = None,
    authorization: Optional[str] = Header(None),
):
    ticket = (data.ticket if data and data.ticket else None) or (authorization.replace("Bearer ", "") if authorization else None)
    if not ticket:
        raise HTTPException(status_code=401, detail="Ticket required")
    claims = verify_ticket(ticket)

    user_id = claims.get("sub")
    project_id = claims.get("project_id")
    if not user_id or not project_id:
        raise HTTPException(status_code=400, detail="Missing user_id or project_id in claims")
    require_session_report(project_id)

    if ROIHU:
        if not PROJECT_ID.match(str(project_id)):
            raise HTTPException(status_code=400, detail="Invalid project_id")
        project_dir = PROJECTS_ROOT / str(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)
    else:
        project_dir = PROJECTS_ROOT / "users" / str(user_id) / str(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(project_dir, 0o2775)  # the engine, in the same group, renders it too
        except OSError:
            pass
        try:
            symlink_path = PROJECTS_ROOT / str(project_id)
            if not symlink_path.exists() and not symlink_path.is_symlink():
                symlink_path.symlink_to(f"users/{user_id}/{project_id}")
        except Exception:
            pass
    logger.info(f"Scoped project workspace created/verified at: {project_dir}")

    api_key = get_session_api_key()
    headers = {
        "Content-Type": "application/json",
        "X-Session-API-Key": api_key,
    }

    agent_engine = (data.agent_engine if data and data.agent_engine else "openhands").lower().strip()

    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            # The model's key and the MCP servers' credentials come encrypted, and the agent
            # server decrypts them again (secrets_encrypted below); without this they are masked.
            settings_resp = await client.get(
                f"{AGENT_SERVER_URL}/api/settings", headers={**headers, "X-Expose-Secrets": "encrypted"}
            )
            settings_resp.raise_for_status()
            settings = settings_resp.json()
            agent_settings = settings.get("agent_settings", {})

            secrets = await _saved_secrets(client, headers)
            acp = ACP_ENGINES.get(agent_engine)
            if acp:
                provider = get_acp_provider(agent_engine)
                if provider is None:
                    raise HTTPException(status_code=400, detail=f"Unknown agent engine: {agent_engine}")
                model = data.model if data and data.model else acp["model"]
                # ACP agents bring their own model client; SDK 1.62 rejects an `llm` block for them.
                agent_settings.pop("agent", None)
                agent_settings.pop("llm", None)
                agent_settings["agent_kind"] = "acp"
                agent_settings["acp_server"] = provider.key
                agent_settings["acp_command"] = list(provider.default_command)
                agent_settings["acp_model"] = model
                agent_settings["acp_prompt_timeout"] = ACP_PROMPT_TIMEOUT
                # A saved secret wins; otherwise the gateway's environment (the VM and local
                # installs, where OmicsBase provides the keys).
                for secret_name, env_names in acp["secrets"].items():
                    value = next((os.environ[n] for n in env_names if os.environ.get(n)), None)
                    if value and secret_name not in secrets:
                        secrets[secret_name] = {"kind": "StaticSecret", "value": value}
                secrets.update(lent_secrets(provider, secrets))
                profile_name = await _acp_profile_name(client, headers, provider.key)
                await _activate_agent_profile(client, headers, profile_name, {
                    "agent_kind": "acp",
                    "acp_server": provider.key,
                    "acp_model": model,
                    "acp_args": None,
                    "acp_prompt_timeout": ACP_PROMPT_TIMEOUT,
                })
            else:  # "openhands" default
                await _activate_agent_profile(client, headers, DEFAULT_AGENT_PROFILE, None)
                agent_settings["agent_kind"] = "openhands"
                llm_settings = agent_settings.get("llm") or {}
                if os.environ.get("LLM_MODEL"):
                    llm_settings["model"] = os.environ["LLM_MODEL"]
                if os.environ.get("LLM_BASE_URL"):
                    llm_settings["base_url"] = os.environ["LLM_BASE_URL"]
                    llm_settings.pop("api_key", None)  # the person's own is not for this address
                if os.environ.get("LLM_API_KEY"):
                    llm_settings["api_key"] = os.environ["LLM_API_KEY"]
                agent_settings["llm"] = llm_settings

            system_instructions = build_omicsbase_system_prompt(
                project_id=str(project_id),
                project_dir=str(project_dir),
                agent_engine=agent_engine,
            )

            payload = {
                "workspace": {
                    "kind": "LocalWorkspace",
                    "working_dir": str(project_dir),
                },
                "agent_settings": agent_settings,
                "secrets_encrypted": True,
                "user_id": str(user_id),
                "agent_launch_additions": {
                    "system_message_suffix_append": system_instructions,
                },
            }
            if secrets:
                payload["secrets"] = secrets

            resp = await client.post(
                f"{AGENT_SERVER_URL}/api/conversations",
                json=payload,
                headers=headers,
            )
            if resp.status_code >= 400:
                logger.error(f"Agent server returned {resp.status_code}: {resp.text}")
                raise HTTPException(status_code=resp.status_code, detail=f"Agent server error: {resp.text}")
            convo_data = resp.json()
            convo_id = convo_data.get("id")
            logger.info(f"Successfully launched Agent Server conversation {convo_id} ({agent_engine}) for project {project_id}")

            SESSION_REGISTRY_DIR.mkdir(parents=True, exist_ok=True)
            session_file = SESSION_REGISTRY_DIR / f"{convo_id}.json"
            session_file.write_text(json.dumps({
                "conversation_id": convo_id,
                "user_id": str(user_id),
                "project_id": str(project_id),
                "project_dir": str(project_dir),
                "agent_engine": agent_engine,
                "created_at": time.time(),
            }))

            ret = JSONResponse(content={
                "status": "ok",
                "conversation_id": convo_id,
                "agent_engine": agent_engine,
            })
            set_user_token(ret, user_id, project_id)
            return ret
        except httpx.RequestError as exc:
            logger.error(f"Failed to connect to agent-server at {AGENT_SERVER_URL}: {exc}")
            raise HTTPException(status_code=502, detail="Agent server unreachable")


@router.get("/api/omicsbase/conversations/{project_id}")
async def list_project_conversations(project_id: str, request: Request):
    user_id = get_authenticated_user(request)
    if not user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    convos = _get_project_conversations(str(user_id), str(project_id))
    return JSONResponse(content={"project_id": project_id, "conversations": convos})
