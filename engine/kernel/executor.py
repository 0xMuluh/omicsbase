import logging
import os
import uuid
import pandas as pd
from typing import Callable, Dict, Any, Optional

from engine.kernel.note_kernel import (
    ensure_kernel,
    request_cell,
    KernelBusy,
    KernelCancelled,
    KernelOutOfMemory,
    KernelTimeout,
    CONSOLE_FILE_NAME,
    EVENTS_FILE_NAME,
)

from engine.kernel import note_folder
from engine.kernel.cell_files import cell_files, snapshot
from engine.knowledge import book_refs
from engine.knowledge.search import DEFAULT_DB_PATH as KNOWLEDGE_DB_PATH

logger = logging.getLogger(__name__)

# Console text returned per cell, to the model and to the note: the start and the end.
OUTPUT_MAX_CHARS = int(os.environ.get("NOTE_OUTPUT_MAX_CHARS", "20000"))
OUTPUT_TAIL_CHARS = OUTPUT_MAX_CHARS // 5


def _size_label(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    if n >= 1_000:
        return f"{n / 1_000:.0f} KB"
    return f"{n} bytes"


def read_console(note_dir: str, run_dir: str, max_chars: int = OUTPUT_MAX_CHARS) -> str:
    """The cell's console text, or its start and end with a note of what was left out."""
    try:
        f = note_folder.open_file(note_dir, f"{run_dir}/{CONSOLE_FILE_NAME}")
    except OSError:
        return ""
    with f:
        size = os.fstat(f.fileno()).st_size
        if size <= max_chars:
            return f.read(max_chars).decode("utf-8", errors="replace")
        tail_chars = min(OUTPUT_TAIL_CHARS, max_chars)
        head = f.read(max_chars - tail_chars).decode("utf-8", errors="ignore")
        f.seek(size - tail_chars)
        tail = f.read(tail_chars).decode("utf-8", errors="ignore")
    omitted = size - (max_chars - tail_chars) - tail_chars
    return (
        f"{head}\n\n[... {_size_label(omitted)} of output omitted. Print a summary, "
        f"head() or dim() instead of the whole object.]\n\n{tail}"
    )


def execute_note_cell(
    projects_dir: str,
    thread_id: str,
    code: str,
    base_url: str = "http://localhost:8001",
    timeout_seconds: int = 180,
    cancel_check: Optional[Callable[[], bool]] = None,
    on_status: Optional[Callable[..., None]] = None,
) -> Dict[str, Any]:
    """
    Executes an R cell in the thread's persistent R kernel.
    Returns console output, formatted markdown, plot/table URLs and the files the cell
    saved in the note's folder, for LibreChat.
    on_status(phase) and on_status(run_dir=..., cell_id=...) report the run's progress.
    timeout_seconds counts from when R begins to run the cell, not from the call.
    """
    thread_dir = os.path.join(projects_dir, thread_id)
    cell_id = uuid.uuid4().hex[:8]
    run_dir_rel = f"runs/cell_{cell_id}"
    note_folder.make_folder(thread_dir, run_dir_rel)
    if on_status:
        on_status(run_dir=run_dir_rel, cell_id=cell_id)

    try:
        handle = ensure_kernel(thread_dir, on_phase=on_status)
        files_before = snapshot(thread_dir)
        done_payload = request_cell(
            handle,
            request_id=cell_id,
            run_dir_rel=run_dir_rel,
            source=code,
            timeout_seconds=timeout_seconds,
            cancel_check=cancel_check,
            on_phase=on_status,
        )
    except KernelBusy as e:
        return {
            "success": False,
            "error": str(e),
            "stdout": f"[Engine Busy]: {str(e)}",
            "markdown": f"**Engine busy:** {str(e)} R was not run.",
            "cell_id": cell_id,
            "engine_run_dir": run_dir_rel,
            "run_dir": run_dir_rel,
        }
    except KernelCancelled as e:
        return {
            "success": False,
            "cancelled": True,
            "session_kept": e.session_kept,
            "error": str(e),
            "stdout": f"[Kernel Cancelled]: {str(e)}",
            "markdown": f"**Cancelled:**\n```\n{str(e)}\n```",
            "cell_id": cell_id,
            "engine_run_dir": run_dir_rel,
            "run_dir": run_dir_rel,
        }
    except KernelTimeout as e:
        return {
            "success": False,
            "timed_out": True,
            "session_kept": e.session_kept,
            "error": str(e),
            "stdout": f"[Kernel Timeout]: {str(e)}",
            "markdown": f"**Timed out:**\n```\n{str(e)}\n```",
            "cell_id": cell_id,
            "engine_run_dir": run_dir_rel,
            "run_dir": run_dir_rel,
        }
    except KernelOutOfMemory as e:
        # out_of_memory tells a gateway to give the note a pod of its own next time.
        return {
            "success": False,
            "out_of_memory": True,
            "error": str(e),
            "markdown": f"**{e}**",
            "cell_id": cell_id,
            "engine_run_dir": run_dir_rel,
            "run_dir": run_dir_rel,
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "stdout": f"[Kernel Error]: {str(e)}",
            "markdown": f"**Kernel Execution Error:**\n```\n{str(e)}\n```",
            "cell_id": cell_id,
            "engine_run_dir": run_dir_rel,
            "run_dir": run_dir_rel,
        }

    stdout = read_console(thread_dir, run_dir_rel)
    events = note_folder.read_json_lines(thread_dir, f"{run_dir_rel}/{EVENTS_FILE_NAME}")
    run_url = f"{base_url}/projects/{thread_id}/{run_dir_rel}"

    plot_urls = [
        f"{run_url}/plots/{p}"
        for p, found in sorted(note_folder.files(thread_dir, f"{run_dir_rel}/plots").items())
        if p.endswith(".png") and found.st_size > 100
    ]

    # Interactive outputs: one self-contained HTML page each, shown under the cell in a frame
    # that may run its scripts and reach nothing else.
    widgets = [
        {"file": w, "bytes": found.st_size, "url": f"{run_url}/widgets/{w}"}
        for w, found in sorted(note_folder.files(thread_dir, f"{run_dir_rel}/widgets").items())
        if w.endswith(".html")
    ]

    # Table sizes as R reported them, so a preview never reads a whole table.
    table_sizes = {
        os.path.basename(str(event.get("path", ""))): (event.get("rows"), event.get("cols"))
        for event in events
        if event.get("type") == "table"
    }
    table_previews = []
    for t in sorted(note_folder.files(thread_dir, f"{run_dir_rel}/tables")):
        if t.endswith(".csv"):
            try:
                with note_folder.open_file(thread_dir, f"{run_dir_rel}/tables/{t}") as f:
                    n_rows, n_cols = table_sizes.get(t, (None, None))
                    if n_rows is None:
                        n_rows = max(0, sum(1 for _ in f) - 1)
                        f.seek(0)
                    df = pd.read_csv(f, nrows=10)
                cols = [str(c) for c in df.columns]
                header = "| " + " | ".join(cols) + " |"
                sep = "| " + " | ".join(["---"] * len(cols)) + " |"
                rows = [
                    "| " + " | ".join(str(val) for val in r) + " |"
                    for _, r in df.iterrows()
                ]
                table_md = "\n".join([header, sep] + rows)
                table_previews.append(
                    {
                        "file": t,
                        "rows": int(n_rows),
                        "cols": int(n_cols if n_cols is not None else len(df.columns)),
                        "markdown": table_md,
                        "url": f"{run_url}/tables/{t}",
                    }
                )
            except Exception as ex:
                logger.warning("Failed to render table %s: %s", t, ex)

    md_parts = []
    if stdout.strip():
        md_parts.append(f"```r\n{stdout.strip()}\n```")

    for tbl in table_previews:
        md_parts.append(
            f"**Table ({tbl['rows']} rows x {tbl['cols']} cols):**\n\n{tbl['markdown']}\n"
        )

    for p_url in plot_urls:
        md_parts.append(f"![Plot Output]({p_url})")

    for widget in widgets:
        md_parts.append(f"[Interactive output]({widget['url']})")

    full_markdown = "\n\n".join(md_parts) if md_parts else "(Cell executed with no output)"

    errors = [
        str(event.get("content", "R execution failed"))[:2000]
        for event in events
        if event.get("type") == "error"
    ][:20]
    result = {
        "success": not errors,
        "error": "\n".join(errors) if errors else None,
        "cell_id": cell_id,
        "stdout": stdout,
        "plots": plot_urls,
        "widgets": widgets,
        "tables": table_previews,
        "markdown": full_markdown,
        "engine_run_dir": run_dir_rel,
        "run_dir": run_dir_rel,
        "done": done_payload,
    }
    # Files the cell saved in the note's folder, for download under the cell.
    try:
        result.update(cell_files(thread_dir, files_before, thread_id, base_url))
    except Exception as ex:
        logger.warning("Listing the files of cell %s failed: %s", cell_id, ex)
        result["files"] = []
    # Book badge: only for a cell that ran without error and called analysis functions.
    if not errors:
        try:
            refs = book_refs.book_refs_for_run(thread_dir, run_dir_rel, KNOWLEDGE_DB_PATH)
            if refs:
                result["book_refs"] = refs
        except Exception as ex:
            logger.warning("Book references failed for cell %s: %s", cell_id, ex)
    return result
