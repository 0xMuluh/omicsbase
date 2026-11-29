"""A rendered report's site for publishing: the file list the author confirms, then a zip of it.

OmicsBase copies the zip to its own server, which serves it at /r/<name>/. Only the rendered
site (_site/) is offered, and only regular files: links are skipped.
"""
import asyncio
import os
import tempfile
import zipfile
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from gateway.auth import require_user
from gateway.project import _report_dir

router = APIRouter(tags=["publish"])

# Files a website is made of. Anything else in _site/ (tables, R objects, sequence files and
# so on) is listed as data and left out unless the author ticks it.
WEB_SUFFIXES = {
    ".html", ".htm", ".css", ".js", ".mjs", ".map", ".svg", ".png", ".jpg", ".jpeg", ".gif",
    ".webp", ".avif", ".ico", ".bmp", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".pdf", ".xml",
}
SMALL_TEXT = 1024 * 1024


def _kind(rel: str, size: int) -> str:
    path = Path(rel)
    suffix = path.suffix.lower()
    if path.parts[0] == "site_libs" or suffix in WEB_SUFFIXES:
        return "web"
    if suffix == ".json" and path.name in {"search.json", "listings.json"}:
        return "web"
    if suffix == ".txt" and size <= SMALL_TEXT:
        return "web"
    return "data"


def _site_files(project_id: str, user_id) -> tuple[Path, list[dict]]:
    site = _report_dir(project_id, user_id) / "_site"
    if not (site / "index.html").is_file():
        raise HTTPException(status_code=404, detail="Render the report before publishing it.")
    files = []
    for root, dirs, names in os.walk(site, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
        for name in names:
            path = Path(root) / name
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(site).as_posix()
            size = path.stat().st_size
            files.append({"path": rel, "bytes": size, "kind": _kind(rel, size)})
    files.sort(key=lambda f: f["path"])
    return site, files


@router.get("/api/omicsbase/report/{project_id}/publish-files")
async def publish_files(request: Request, project_id: str):
    site, files = _site_files(project_id, require_user(request))
    return {
        "files": files,
        "bytes": sum(f["bytes"] for f in files),
        "rendered_at": int((site / "index.html").stat().st_mtime * 1000),
    }


def _zip(site: Path, paths: list[str]) -> str:
    handle, name = tempfile.mkstemp(prefix="omicsbase-publish-", suffix=".zip")
    os.close(handle)
    try:
        with zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for rel in paths:
                zf.write(site / rel, rel)
    except BaseException:
        os.unlink(name)
        raise
    return name


@router.post("/api/omicsbase/report/{project_id}/archive")
async def archive(request: Request, project_id: str, exclude: list[str] = Body(default=[], embed=True)):
    """The site as a zip, without the files in `exclude` (paths from publish-files)."""
    site, files = _site_files(project_id, require_user(request))
    left_out = set(exclude)
    name = await asyncio.to_thread(_zip, site, [f["path"] for f in files if f["path"] not in left_out])
    return FileResponse(name, media_type="application/zip", filename="site.zip",
                        background=BackgroundTask(os.unlink, name))
