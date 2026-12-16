"""Add-ons: installed packages in the entry-point group omicsbase.engine.

Each entry point resolves to a module or object that may define INSTRUCTIONS, text appended
to the MCP server's instructions, and register(ctx), called once with an EngineContext after
the core's routes are added. Add-ons load in the order of their entry-point names. With none
installed, or with OMICSBASE_ADDONS_DISABLED=1, nothing here changes what the engine does.

An add-on that raises is logged and left out of that call; it never stops the engine.
"""
import logging
import os
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.requests import Request

logger = logging.getLogger("engine.addons")

GROUP = "omicsbase.engine"

# The core's own events (engine/server.py). An add-on records events under other names.
CORE_EVENTS = frozenset({"cell.start", "cell.finish", "note.upload", "note.copy", "note.delete"})

# Cell executors by language. R is the core's own (engine/kernel/executor.py).
executors: dict[str, Callable[..., dict[str, Any]]] = {}
sinks: list[Callable[[str, dict], None]] = []
startup_hooks: list[Callable[[], None]] = []
shutdown_hooks: list[Callable[[], None]] = []
delete_hooks: list[Callable[[str], None]] = []


@dataclass(frozen=True)
class EngineContext:
    """What an add-on's register(ctx) gets: the MCP server, the app, read-only values, the
    core's caller check, sandbox launcher and record of the files a cell wrote, and the
    methods that add hooks."""
    mcp: MCPServer
    app: Starlette
    projects_dir: str
    base_url: str
    internal_secret_check: Callable[[Request], bool]
    confined_command: Callable[[str, list[str]], tuple[list[str], dict[str, str]]]
    snapshot: Callable[..., Any]
    cell_files: Callable[..., dict[str, Any]]

    def add_executor(self, language: str, fn: Callable[..., dict[str, Any]]) -> None:
        """Run cells of `language` with fn, called like execute_note_cell and returning the same keys."""
        if language == "r":
            raise ValueError("R cells are the core's; an add-on cannot replace their executor")
        executors[language] = fn

    def add_event_sink(self, fn: Callable[[str, dict], None]) -> None:
        sinks.append(fn)

    def add_startup(self, fn: Callable[[], None]) -> None:
        startup_hooks.append(fn)

    def add_shutdown(self, fn: Callable[[], None]) -> None:
        shutdown_hooks.append(fn)

    def add_delete_hook(self, fn: Callable[[str], None]) -> None:
        delete_hooks.append(fn)

    def emit(self, event: str, **fields) -> None:
        """Record an add-on's own event through the registered sinks, as the core records its
        own. The name must contain a dot, and the core's own names are reserved."""
        if not isinstance(event, str) or "." not in event or event in CORE_EVENTS:
            raise ValueError(f"an add-on event needs a dotted name of its own, not {event!r}")
        emit(event, **fields)


def load() -> list[tuple[str, Any]]:
    """The installed add-ons as (entry-point name, object), sorted by name."""
    if os.environ.get("OMICSBASE_ADDONS_DISABLED") == "1":
        return []
    loaded = []
    for point in sorted(entry_points(group=GROUP), key=lambda point: point.name):
        try:
            loaded.append((point.name, point.load()))
        except Exception:
            logger.exception("engine add-on %s failed to load", point.name)
    return loaded


def instructions(loaded: list[tuple[str, Any]]) -> list[str]:
    """The add-ons' INSTRUCTIONS, in load order. One that is not text is logged and left out."""
    texts = []
    for name, addon in loaded:
        try:
            text = getattr(addon, "INSTRUCTIONS", "")
        except Exception:
            logger.exception("engine add-on %s: INSTRUCTIONS could not be read", name)
            continue
        if not isinstance(text, str):
            logger.error("engine add-on %s: INSTRUCTIONS is not text", name)
        elif text:
            texts.append(text)
    return texts


def register(loaded: list[tuple[str, Any]], ctx: EngineContext) -> None:
    for name, addon in loaded:
        try:
            register = getattr(addon, "register", None)
            if register:
                register(ctx)
        except Exception:
            logger.exception("engine add-on %s failed to register", name)


def name_of(fn) -> str:
    return f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', repr(fn))}"


def emit(event: str, **fields) -> None:
    """Pass an event to every sink. A sink that fails is logged and the others still run."""
    for sink in sinks:
        try:
            sink(event, fields)
        except Exception:
            logger.exception("event sink %s failed on %s", name_of(sink), event)


def run_hooks(hooks: list[Callable[..., None]], *args) -> None:
    """Call each hook with args. A hook that fails is logged and the others still run."""
    for hook in hooks:
        try:
            hook(*args)
        except Exception:
            logger.exception("add-on hook %s failed", name_of(hook))
