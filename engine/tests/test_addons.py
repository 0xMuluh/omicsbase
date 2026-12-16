"""Add-ons: entry points, cell executors by language, events and hooks. With none installed
the engine answers as before. No R."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from engine import addons, note_pods, server
from engine.kernel import cell_files, cell_status
from engine.kernel.sandbox import confined_command

SECRET = "test-secret"
RUN = "a" * 24
EXECUTOR_ARGS = {"projects_dir", "thread_id", "code", "base_url", "timeout_seconds", "cancel_check", "on_status"}


def cell_result(language, files=()):
    return {"success": True, "error": None, "cell_id": language, "stdout": f"{language} ran\n", "plots": [],
            "tables": [], "markdown": f"{language} ran", "run_dir": f"runs/cell_{language}",
            "files": [{"path": path, "bytes": 1, "mtime_ns": 1, "url": f"/projects/note/{path}"} for path in files]}


def entry_point(name, addon):
    """Stands in for an installed package's importlib.metadata entry point."""
    return SimpleNamespace(name=name, load=lambda: addon)


class AddonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-addons-test-")
        self.calls = {"r": [], "python": []}
        self.events = []
        self.patches = [
            patch.object(server, "PROJECTS_DIR", self.temp.name),
            patch.object(server, "INTERNAL_SECRET", SECRET),
            patch.dict(os.environ, {"OMICSBASE_AUTH_SECRET": SECRET}),
            patch.object(server, "execute_note_cell", self.executor("r", files=["out.csv"])),
            patch.dict(addons.executors, clear=True),
            patch.object(addons, "sinks", []),
            patch.object(addons, "startup_hooks", []),
            patch.object(addons, "shutdown_hooks", []),
            patch.object(addons, "delete_hooks", []),
        ]
        for item in self.patches:
            item.start()
        self.client = TestClient(server.app, headers={"X-Internal-Secret": SECRET})
        self.root = Path(self.temp.name)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def executor(self, language, files=()):
        def execute(**kwargs):
            self.calls[language].append(kwargs)
            return cell_result(language, files)
        return execute

    def context(self, mcp=None, app=None):
        return addons.EngineContext(mcp=mcp or MCPServer(name="test"), app=app or Starlette(),
                                    projects_dir=self.temp.name, base_url=server.BASE_URL,
                                    internal_secret_check=server._internal_caller,
                                    confined_command=confined_command, snapshot=cell_files.snapshot,
                                    cell_files=cell_files.cell_files)

    def post(self, **body):
        return self.client.post("/api/execute", json={"code": "1 + 1", "thread_id": "note", **body})

    def sink(self, event, fields):
        self.events.append((event, fields))

    def test_without_addons_cells_run_in_r_as_before(self):
        with patch.object(addons, "entry_points", lambda group: []):
            self.assertEqual(addons.load(), [])
        self.assertEqual(server.mcp.instructions,
                         server.NOTE_INSTRUCTIONS + "\n\n" + server.LITERATURE_INSTRUCTIONS)
        for body in ({}, {"language": "r"}, {"language": None}):
            response = self.post(**body)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), cell_result("r", ["out.csv"]))
        self.assertEqual(len(self.calls["r"]), 3)
        call = self.calls["r"][0]
        self.assertEqual(set(call), EXECUTOR_ARGS)
        self.assertEqual((call["projects_dir"], call["thread_id"], call["code"], call["base_url"],
                          call["timeout_seconds"]),
                         (self.temp.name, "note", "1 + 1", server.BASE_URL, server.CELL_TIMEOUT_SECONDS))
        self.assertFalse(call["cancel_check"]())

    def test_addons_disabled_loads_none(self):
        addon = SimpleNamespace(INSTRUCTIONS="Never read.")
        with patch.object(addons, "entry_points", lambda group: [entry_point("one", addon)]), \
                patch.dict(os.environ, {"OMICSBASE_ADDONS_DISABLED": "1"}):
            self.assertEqual(addons.load(), [])

    def test_entry_point_registers_an_executor_a_tool_and_a_route(self):
        def python_help(topic: str) -> str:
            return f"help for {topic}"

        async def ping(request):
            return JSONResponse({"ok": True})

        def register(ctx):
            contexts.append(ctx)
            ctx.add_executor("python", self.executor("python", files=["data/table.parquet"]))
            ctx.mcp.add_tool(python_help, name="python_help")
            ctx.app.add_route("/api/python/ping", ping, methods=["GET"])
            ctx.add_event_sink(self.sink)

        contexts = []
        broken = SimpleNamespace(register=lambda ctx: 1 / 0)
        python = SimpleNamespace(INSTRUCTIONS="Python cells run with python.", register=register)
        texts = SimpleNamespace(INSTRUCTIONS="Second text.")
        points = [entry_point("c-texts", texts), entry_point("a-python", python), entry_point("b-broken", broken)]
        with patch.object(addons, "entry_points", lambda group: points if group == addons.GROUP else []):
            loaded = addons.load()
        self.assertEqual([name for name, _ in loaded], ["a-python", "b-broken", "c-texts"])
        self.assertEqual(addons.instructions(loaded), ["Python cells run with python.", "Second text."])

        mcp, app = MCPServer(name="test"), Starlette()
        with self.assertLogs("engine.addons", "ERROR") as logs:
            addons.register(loaded, self.context(mcp, app))
        self.assertIn("b-broken", logs.output[0])
        self.assertIn("python_help", [tool.name for tool in asyncio.run(mcp.list_tools())])
        self.assertEqual(TestClient(app).get("/api/python/ping").json(), {"ok": True})
        # A language's executor confines its process and records its files with the core's own functions.
        self.assertIs(contexts[0].confined_command, confined_command)
        self.assertIs(contexts[0].snapshot, cell_files.snapshot)
        self.assertIs(contexts[0].cell_files, cell_files.cell_files)

        response = self.post(language="python", execution_id=RUN, user_id="user-1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), cell_result("python", ["data/table.parquet"]))
        self.assertEqual(self.calls["r"], [])
        self.assertEqual(set(self.calls["python"][0]), EXECUTOR_ARGS)
        cell = {"thread_id": "note", "execution_id": RUN, "language": "python", "user_id": "user-1"}
        self.assertEqual(self.events, [
            ("cell.start", cell),
            ("cell.finish", {**cell, "success": True, "cancelled": False, "files": ["data/table.parquet"]}),
        ])
        # R cells still go to R, with the same lock and status record.
        self.assertEqual(self.post(language="r").json(), cell_result("r", ["out.csv"]))

    def test_a_failing_executor_fails_its_cell_and_the_run_still_finishes(self):
        def broken(**kwargs):
            raise RuntimeError("python is not installed")

        def pathless(**kwargs):
            return {**cell_result("julia"), "files": [{"bytes": 1}]}

        addons.executors.update(python=broken, julia=pathless)
        addons.sinks.append(self.sink)
        for language, execution_id, error in (("python", RUN, "python is not installed"),
                                              ("julia", "b" * 24, "'path'")):
            self.events.clear()
            with self.assertLogs("engine", "ERROR") as logs:
                response = self.post(language=language, execution_id=execution_id)
            self.assertIn(f"{language} cell executor", logs.output[0])
            self.assertIn("broken" if language == "python" else "pathless", logs.output[0])
            message = f"Execution failed: {error}"
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"success": False, "error": message, "markdown": f"**{message}**"})
            self.assertEqual([event for event, _ in self.events], ["cell.start", "cell.finish"])
            self.assertEqual(self.events[1][1]["files"], [])
            self.assertFalse(self.events[1][1]["success"])
            record = cell_status.read(str(self.root / "note"), execution_id)
            self.assertEqual((record["phase"], record["done"]), ("done", True))

    def test_a_failing_r_cell_still_reports_its_finish(self):
        def broken(**kwargs):
            raise OSError("disk full")

        addons.sinks.append(self.sink)
        with patch.object(server, "execute_note_cell", broken), self.assertRaises(OSError):
            server._run_cell("1 + 1", "note", 5, RUN, user_id="user-1")
        cell = {"thread_id": "note", "execution_id": RUN, "language": "r", "user_id": "user-1"}
        self.assertEqual(self.events, [
            ("cell.start", cell),
            ("cell.finish", {**cell, "success": False, "cancelled": False, "files": []}),
        ])

    def test_unknown_language_is_refused(self):
        for language in ("julia", ["python"], 3):
            for wait in (True, False):
                response = self.post(language=language, execution_id=RUN, wait=wait)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"success": False, "error": f"Unknown cell language: {language}"})
        self.assertEqual(self.calls["r"], [])
        self.assertEqual(os.listdir(self.root), [])

    def test_user_id_is_a_short_string(self):
        self.assertEqual(self.post(user_id="u" * 65).status_code, 400)
        self.assertEqual(self.post(user_id=42).status_code, 400)
        self.assertEqual(self.post(user_id="u" * 64).status_code, 200)
        self.assertEqual(len(self.calls["r"]), 1)

    def test_instructions_that_are_not_text_are_logged_and_left_out(self):
        class Unreadable:
            @property
            def INSTRUCTIONS(self):
                raise RuntimeError("settings missing")

        loaded = [("a-list", SimpleNamespace(INSTRUCTIONS=["x"])), ("b-text", SimpleNamespace(INSTRUCTIONS="Kept.")),
                  ("c-unreadable", Unreadable()), ("d-none", SimpleNamespace())]
        with self.assertLogs("engine.addons", "ERROR") as logs:
            self.assertEqual(addons.instructions(loaded), ["Kept."])
        self.assertIn("a-list", logs.output[0])
        self.assertIn("c-unreadable", logs.output[1])

    def test_a_register_that_cannot_be_read_is_logged_and_the_others_still_register(self):
        class Unreadable:
            @property
            def register(self):
                raise ImportError("optional dependency missing")

        registered = []
        loaded = [("a-unreadable", Unreadable()), ("b-plain", SimpleNamespace(register=registered.append))]
        ctx = self.context()
        with self.assertLogs("engine.addons", "ERROR") as logs:
            addons.register(loaded, ctx)
        self.assertIn("a-unreadable", logs.output[0])
        self.assertEqual(registered, [ctx])

    def test_r_executor_cannot_be_replaced(self):
        ctx = self.context()
        with self.assertRaises(ValueError):
            ctx.add_executor("r", self.executor("python"))
        self.assertEqual(addons.executors, {})
        self.post()
        self.assertEqual((len(self.calls["r"]), len(self.calls["python"])), (1, 0))

    def test_a_failing_sink_is_logged_and_the_others_still_get_the_event(self):
        def broken(event, fields):
            raise RuntimeError("audit store down")

        addons.sinks.extend([broken, self.sink])
        with self.assertLogs("engine.addons", "ERROR"):
            response = self.post(user_id="user-1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([event for event, _ in self.events], ["cell.start", "cell.finish"])
        self.assertEqual(self.events[1][1]["files"], ["out.csv"])

    def test_an_add_on_records_its_own_events_through_the_sinks(self):
        addons.sinks.append(self.sink)
        ctx = self.context()
        ctx.emit("storage.read", thread_id="note", bytes=3)
        self.assertEqual(self.events, [("storage.read", {"thread_id": "note", "bytes": 3})])
        for name in ("cell.finish", "note.delete", "nodot", ""):
            with self.subTest(name), self.assertRaises(ValueError):
                ctx.emit(name)
        self.assertEqual(len(self.events), 1)

    def test_gateway_forwards_language_and_user_id_to_the_pod(self):
        payloads = []

        def run_cell(thread_id, payload, timeout_seconds, on_phase, cancelled):
            payloads.append(payload)
            return cell_result(payload["language"])

        addons.executors["python"] = self.executor("python")
        addons.sinks.append(self.sink)
        with patch.object(note_pods, "ENABLED", True), patch.object(note_pods, "run_cell", run_cell):
            self.post()
            self.post(language="python", execution_id=RUN, user_id="user-1")
        self.assertEqual(payloads, [
            {"code": "1 + 1", "thread_id": "note", "execution_id": None,
             "timeout_seconds": server.CELL_TIMEOUT_SECONDS, "language": "r", "user_id": None},
            {"code": "1 + 1", "thread_id": "note", "execution_id": RUN,
             "timeout_seconds": server.CELL_TIMEOUT_SECONDS, "language": "python", "user_id": "user-1"},
        ])
        # The pod that runs the cell reports it; the gateway does not.
        self.assertEqual(self.events, [])
        self.assertEqual(self.calls, {"r": [], "python": []})

    def test_copy_and_delete_are_reported_and_delete_hooks_run(self):
        deleted = []
        addons.sinks.append(self.sink)
        addons.delete_hooks.extend([lambda thread_id: 1 / 0, deleted.append])
        (self.root / "src" / "runs").mkdir(parents=True)
        self.client.post("/api/projects/dst/copy", json={"source": "src"})
        self.client.post("/api/projects/dst/copy", json={"source": "missing"})
        with self.assertLogs("engine.addons", "ERROR"):
            response = self.client.delete("/api/projects/dst")
        self.assertEqual(response.json(), {"success": True, "deleted": True})
        self.assertEqual(deleted, ["dst"])
        self.assertEqual(self.events, [("note.copy", {"source_thread_id": "src", "thread_id": "dst"}),
                                       ("note.delete", {"thread_id": "dst"})])
        # A note without a folder has nothing to delete: no hook runs and nothing is reported.
        self.assertEqual(self.client.delete("/api/projects/dst").json(), {"success": True, "deleted": False})
        self.assertEqual(deleted, ["dst"])
        self.assertEqual(len(self.events), 2)

    def test_without_add_ons_upload_copy_delete_and_shutdown_hand_no_add_on_work_to_a_thread(self):
        (self.root / "src").mkdir()
        with patch.object(asyncio, "to_thread", wraps=asyncio.to_thread) as to_thread:
            self.client.put("/api/projects/dst/data/counts.tsv", content=b"a\tb\n", headers={"X-File-Id": "file-1"})
            self.client.post("/api/projects/dst/copy", json={"source": "src"})
            self.assertEqual(self.client.delete("/api/projects/dst").json(), {"success": True, "deleted": True})
            with patch.object(server, "save_all_kernels", lambda: None), TestClient(server.app):
                pass
        self.assertFalse([call for call in to_thread.call_args_list if call.args[0] in (addons.emit, addons.run_hooks)])

    def test_a_stored_upload_is_reported(self):
        addons.sinks.append(self.sink)

        def put(name, body, file_id):
            return self.client.put(f"/api/projects/note/data/{name}", content=body, headers={"X-File-Id": file_id})

        self.assertEqual(put("counts.tsv", b"a\tb\n", "file-1").status_code, 200)
        self.assertEqual(self.events, [("note.upload", {"thread_id": "note", "user_id": None,
                                                        "path": "data/counts.tsv", "bytes": 4})])
        # A kept copy, a name held by another upload, a file too large and a HEAD store nothing.
        self.assertEqual(put("counts.tsv", b"a\tb\n", "file-1").status_code, 200)
        self.assertEqual(put("counts.tsv", b"other\n", "file-2").status_code, 409)
        with patch.object(server, "MAX_UPLOAD_BYTES", 4):
            self.assertEqual(put("big.tsv", b"12345", "file-3").status_code, 413)
        self.assertEqual(self.client.head("/api/projects/note/data/counts.tsv").status_code, 200)
        self.assertEqual(len(self.events), 1)
        # X-User-Id names the uploader; a name over 64 characters is left out.
        for name, user_id in (("a.tsv", "user-1"), ("b.tsv", "u" * 64), ("c.tsv", "u" * 65)):
            self.client.put(f"/api/projects/note/data/{name}", content=b"a\n", headers={"X-User-Id": user_id})
        self.assertEqual([fields["user_id"] for _, fields in self.events[1:]], ["user-1", "u" * 64, None])

    def test_startup_hooks_run_before_the_server_and_shutdown_hooks_after_sessions_are_saved(self):
        order = []
        addons.startup_hooks.extend([lambda: 1 / 0, lambda: order.append("startup")])
        addons.shutdown_hooks.append(lambda: order.append("shutdown"))
        with patch.object(note_pods, "ENABLED", False), patch.object(server, "start_reaper"), \
                patch.object(server.session_memory, "LIMIT", 0), \
                patch("uvicorn.run", lambda app, **kwargs: order.append("uvicorn")), \
                self.assertLogs("engine.addons", "ERROR"):
            server.main()
        self.assertEqual(order, ["startup", "uvicorn"])
        with patch.object(server, "save_all_kernels", lambda: order.append("saved")):
            with TestClient(server.app):
                pass
        self.assertEqual(order, ["startup", "uvicorn", "saved", "shutdown"])


if __name__ == "__main__":
    unittest.main()
