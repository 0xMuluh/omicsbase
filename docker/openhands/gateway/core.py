"""Core configuration, filesystem paths, and base helpers for OmicsBase Gateway."""
import os
import re
import json
import logging
from pathlib import Path
from typing import Optional
from fastapi import HTTPException

logging.basicConfig(level=logging.INFO, format="[omicsbase-gateway] %(levelname)s: %(message)s")
logger = logging.getLogger("omicsbase_gateway")

AUTH_SECRET = os.environ.get("OMICSBASE_AUTH_SECRET", "")
AGENT_SERVER_URL = os.environ.get("AGENT_SERVER_URL", "http://127.0.0.1:18000")
PROJECTS_ROOT = Path(os.environ.get("PROJECTS_ROOT", "/projects"))
SESSION_REGISTRY_DIR = Path("/home/openhands/.openhands/omicsbase_sessions")
CONVERSATIONS_DIR = Path(os.environ.get("OH_CONVERSATIONS_PATH", "/home/openhands/.openhands/agent-canvas/conversations"))
ASSETS_DIR = Path(__file__).parent / "assets"
# In a user's own Reports job on Roihu the gateway serves one person: each report is a
# folder under PROJECTS_ROOT, and every request must carry the job's session key.
ROIHU = os.environ.get("OMICSBASE_GATEWAY_MODE") == "roihu"
# OmicsBase report (project) ids are MongoDB object ids.
PROJECT_ID = re.compile(r"^[a-f0-9]{24}$")
# A Roihu session started for one report serves only that report; its folder is the only one
# mounted. Empty for a session that serves every report.
SESSION_REPORT = os.environ.get("OMICSBASE_REPORT", "")
# An install that lends its own model access to reports gives a session the address of its model
# proxy and the report's key for it (reports_launcher.py). The key leaves the environment here, so
# a page this process renders does not carry it.
MODELS_URL = os.environ.get("OMICSBASE_SESSION_MODELS_URL", "").rstrip("/")
MODELS_KEY = os.environ.pop("OMICSBASE_SESSION_MODELS_KEY", "") if MODELS_URL else ""
# Add-ons installed in the image: prompt blocks that replace the core's and routers (entry
# point group omicsbase.reports); report_home.sh puts the agent plugins in ~/.agents/plugins.
# OMICSBASE_ADDONS_DISABLED=1 turns them all off.
ADDONS_DISABLED = os.environ.get("OMICSBASE_ADDONS_DISABLED") == "1"
PROMPT_DIR = Path(os.environ.get("OMICSBASE_PROMPT_DIR", "/opt/omicsbase/prompt.d"))


def require_session_report(project_id) -> None:
    """Refuse a report this session does not serve, rather than make an empty folder for it."""
    if SESSION_REPORT and str(project_id) != SESSION_REPORT:
        raise HTTPException(
            status_code=409,
            detail="This report runs in a session of its own. Open it from its own Workspace.",
        )

# Normalize Google/Gemini API key environment variables for ACP agents & LiteLLM
if os.environ.get("GOOGLE_KEY"):
    if not os.environ.get("GEMINI_API_KEY"):
        os.environ["GEMINI_API_KEY"] = os.environ["GOOGLE_KEY"]
    if not os.environ.get("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = os.environ["GOOGLE_KEY"]



def get_session_api_key() -> str:
    key = os.environ.get("LOCAL_BACKEND_API_KEY") or os.environ.get("OH_SESSION_API_KEYS_0", "")
    if not key:
        key_file = Path("/home/openhands/.openhands/agent-canvas/api-key.txt")
        if key_file.exists():
            key = key_file.read_text().strip()
    return key


def _registry_entry(conversation_id: str) -> dict:
    session_file = SESSION_REGISTRY_DIR / f"{conversation_id}.json"
    if session_file.is_file():
        try:
            return json.loads(session_file.read_text())
        except Exception:
            pass
    return {}


def _get_conversation_owner(conversation_id: str) -> Optional[str]:
    if not conversation_id or conversation_id == "default":
        return None
    owner = _registry_entry(conversation_id).get("user_id")
    return str(owner) if owner else None


def _get_project_dir(conversation_id: str, user_id: Optional[str] = None) -> Path:
    """The report folder for a conversation or report id.

    On Roihu every report is a folder under PROJECTS_ROOT. When one gateway serves
    several users, only the caller's own folders (PROJECTS_ROOT/users/<user_id>) are
    searched. An id that matches no folder is a 404. "default" (the editor that stands in
    for VS Code, which knows no report) opens the session's own report, or in a session
    serving every report the caller's most recent one.
    """
    if ROIHU:
        root = PROJECTS_ROOT
    elif user_id:
        root = PROJECTS_ROOT / "users" / str(user_id)
    else:
        raise HTTPException(status_code=401, detail="Authentication required")
    base = root.resolve()

    if conversation_id == "default" and SESSION_REPORT:
        conversation_id = SESSION_REPORT
    if conversation_id == "default":
        reports = [p for p in root.glob("*") if p.is_dir()]
        return max(reports, key=lambda p: p.stat().st_mtime) if reports else root

    for candidate in (Path(_registry_entry(conversation_id).get("project_dir") or root), root / conversation_id):
        resolved = candidate.resolve()
        if resolved != base and resolved.is_relative_to(base) and resolved.is_dir():
            require_session_report(resolved.relative_to(base).parts[0])
            return candidate
    raise HTTPException(status_code=404, detail="Report not found")


def _resolve_safe_path(base_dir: Path, rel_path: str) -> Path:
    clean_rel = rel_path.lstrip("/").replace("\\", "/")
    target = (base_dir / clean_rel).resolve()
    base_resolved = base_dir.resolve()
    if not target.is_relative_to(base_resolved):
        raise HTTPException(status_code=403, detail="Access denied: path traversal")
    return target
