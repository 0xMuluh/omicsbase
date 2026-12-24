"""Which ids and addresses the engine takes for a note, and what a copy limited to some files holds."""
import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import jwt
from starlette.testclient import TestClient

from engine import server

SECRET = "engine-secret-that-is-long-enough-for-hs256"
RUN = "a" * 24
# The app asks for them by these names.
SEARCH_LOGS = [".omicsbase/knowledge-lookups.jsonl", ".omicsbase/literature-lookups.jsonl"]


class EngineCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-ids-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for item in (patch.object(server, "PROJECTS_DIR", self.temp.name),
                     patch.object(server, "INTERNAL_SECRET", SECRET),
                     patch.dict(os.environ, {"OMICSBASE_ENGINE_SECRET": SECRET})):
            item.start()
            self.addCleanup(item.stop)
        self.client = TestClient(server.app, headers={"X-Internal-Secret": SECRET}, raise_server_exceptions=False)

    def write(self, rel, text="x"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def files(self, folder=""):
        base = self.root / folder
        return sorted(str(p.relative_to(base)) for p in base.rglob("*") if not p.is_dir())


class NoteIdTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.write("users/alice/report1/report.qmd", "alice's report")
        self.write("note/a.txt")

    def requests(self, note):
        """Every request that names a note, with the id in each place that takes one."""
        yield self.client.post("/api/execute", json={"code": "1", "thread_id": note})
        yield self.client.post("/api/execute", json={
            "code": "1", "thread_id": note, "execution_id": RUN, "wait": False})
        yield self.client.get(f"/api/executions/{RUN}", params={"thread_id": note})
        yield self.client.post("/api/cancel", json={"thread_id": note, "execution_id": RUN})
        yield self.client.head(f"/api/projects/{note}/data/x.csv")
        yield self.client.put(f"/api/projects/{note}/data/x.csv", content=b"x")
        yield self.client.post(f"/api/projects/{note}/copy", json={"source": "note"})
        yield self.client.post(f"/api/projects/{note}/copy-shared", json={"source": "note"})
        yield self.client.post("/api/projects/copy/copy", json={"source": note})
        yield self.client.post(f"/api/projects/{note}/citations", json={"text": "x"})
        yield self.client.post(f"/api/projects/{note}/render")
        yield self.client.get(f"/api/projects/{note}/status")
        yield self.client.delete(f"/api/projects/{note}")

    def test_the_folder_of_all_reports_is_not_a_note(self):
        before = self.files()
        for note in ("users", "Users", "USERS"):
            for response in self.requests(note):
                self.assertEqual(response.status_code, 400, (note, response.request.method, response.request.url))
            self.assertEqual(self.client.get(f"/projects/{note}/alice/report1/report.qmd").status_code, 404)
            self.assertIn("Invalid note id", asyncio.run(server.execute_r_cell("1", note)))
        with patch.object(server, "search_bioc_knowledge", return_value={"matches": [{"book": "oma"}], "markdown": ""}):
            server.search_bioc_books("alpha diversity", thread_id="users")
        self.assertEqual(self.files(), before)

    def test_only_letters_digits_and_dashes_name_a_note(self):
        for note in ("a.b", "note\n", "", 5, None, ["note"]):
            response = self.client.post("/api/execute", json={"code": "1", "thread_id": note})
            self.assertEqual(response.status_code, 400, note)
        self.assertEqual(self.client.get("/api/projects/a.b/status").status_code, 400)
        self.assertEqual(self.client.get("/api/projects/0f0e-1a_B/status").status_code, 200)


class AddressTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.write("mine/_site/index.html", "mine")
        self.write("theirs/_site/index.html", "theirs")
        claims = {"aud": "omicsbase-openhands", "iss": "librechat", "purpose": "project",
                  "project_id": "mine", "sub": "u1", "exp": int(time.time()) + 60}
        self.token = jwt.encode(claims, SECRET, algorithm="HS256")
        self.viewer = TestClient(server.app, headers={"Authorization": f"Bearer {self.token}"})

    def test_an_address_opens_the_project_it_names_first(self):
        self.assertEqual(self.viewer.get("/projects/mine/_site/index.html").text, "mine")
        self.assertEqual(self.viewer.get("/projects/theirs/_site/index.html").status_code, 401)
        for path in ("/projects/mine/%2e%2e/theirs/_site/index.html", "/projects/mine%2F..%2Ftheirs/_site/index.html",
                     "/projects/mine/_site/%2e%2e/%2E%2E/theirs/_site/", "/projects/mine/.%2e/theirs/_site/index.html",
                     "/projects/mine%23/%2e%2e/theirs/_site/index.html", "/projects/mine%3F/%2e%2e/theirs/_site/index.html",
                     "/projects/mine/%2e/_site/index.html", "/projects/mine//_site/index.html",
                     "/api/projects/mine%2F..%2Ftheirs/status"):
            response = self.viewer.get(path)
            self.assertEqual(response.status_code, 400, path)
            self.assertNotIn("theirs", response.text)

    def test_an_address_with_dots_as_sent_is_refused(self):
        # The test client works out ".." before it sends; a browser or curl need not.
        sent = []

        async def send(message):
            sent.append(message)

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        path = "/projects/mine/../theirs/_site/index.html"
        scope = {"type": "http", "method": "GET", "path": path, "raw_path": path.encode(), "query_string": b"",
                 "headers": [(b"host", b"x"), (b"authorization", f"Bearer {self.token}".encode())],
                 "scheme": "http", "server": ("x", 80), "http_version": "1.1"}
        asyncio.run(server.app(scope, receive, send))
        self.assertEqual(sent[0]["status"], 400)

    def test_file_names_with_dots_are_served(self):
        self.write("mine/runs/r1/plots/a..b.v1.png", "png")
        self.assertEqual(self.viewer.get("/projects/mine/runs/r1/plots/a..b.v1.png").text, "png")


class LimitedCopyTests(EngineCase):
    def setUp(self):
        super().setUp()
        for rel in ("data/counts.csv", "data/patients.csv", "results/table.csv", "results/later.csv", "notes.txt",
                    "runs/cell_1/.note_console.txt", "runs/cell_1/plots/plot_001.png", "runs/cell_2/.note_console.txt",
                    ".omicsbase/note-kernel/workspace.RData", *SEARCH_LOGS):
            self.write(f"src/{rel}", rel)

    def copy(self, only, address="copy", **body):
        response = self.client.post(f"/api/projects/dst/{address}", json={"source": "src", "only": only, **body})
        return response.status_code, response.json()

    def test_a_copy_with_only_holds_those_runs_and_files_and_nothing_else(self):
        answer = self.copy({"runs": ["runs/cell_1", "runs/cell_gone"],
                            "files": ["data/counts.csv", "results/table.csv", "results/gone.csv"]})
        self.assertEqual(answer, (200, {"success": True, "copied": True}))
        self.assertEqual(self.files("dst"), ["data/counts.csv", "results/table.csv", "runs/cell_1/.note_console.txt",
                                             "runs/cell_1/plots/plot_001.png"])

    def test_a_copy_with_only_keeps_which_upload_has_a_name(self):
        # Else the next cell in the copy would store the upload again, and under another name.
        self.write("src/data/.owners/counts.csv", "f1")
        self.write("src/data/.owners/other.csv", "f2")
        self.copy({"files": ["data/counts.csv", "data/other.csv"]})
        self.assertEqual(self.files("dst"), ["data/.owners/counts.csv", "data/counts.csv"])
        held = self.client.head("/api/projects/dst/data/counts.csv", headers={"X-File-Id": "f1"})
        self.assertEqual(held.headers["X-Data-Owner"], "self")

    def test_a_copy_with_only_never_holds_the_saved_session(self):
        # Each names the same folder on a disk that ignores case, as a Mac's does.
        saved = [f"{name}/note-kernel/workspace.RData" for name in (".omicsbase", ".OmicsBase", ".omic\u017fbase")]
        for rel in saved:
            self.write(f"src/{rel}")
        self.copy({"runs": [".omicsbase/note-kernel", ".omicsbase", "runs/../.omicsbase", "runs"], "files": saved},
                  include_data=True)
        self.assertEqual(self.files("dst"), [])

    def test_a_copy_with_only_holds_the_search_logs_it_names(self):
        for named in ([], SEARCH_LOGS[:1], SEARCH_LOGS):
            self.copy({"runs": [], "files": named})
            self.assertEqual(self.files("dst"), named)

    def test_a_copy_for_another_person_never_holds_the_search_logs(self):
        self.copy({"runs": [], "files": ["notes.txt", *SEARCH_LOGS]}, "copy-shared")
        self.assertEqual(self.files("dst"), ["notes.txt"])
        everything = self.files("src")
        for target, address in (("shared", "copy-shared"), ("own", "copy")):
            self.client.post(f"/api/projects/{target}/{address}", json={"source": "src"})
        self.assertEqual(self.files("own"), everything)
        self.assertEqual(self.files("shared"), sorted(set(everything) - set(SEARCH_LOGS)))

    def test_a_saved_file_is_copied_while_it_is_as_the_run_left_it(self):
        found = (self.root / "src/results/table.csv").stat()
        as_saved = {"path": "results/table.csv", "bytes": found.st_size, "modified": int(found.st_mtime)}
        changed = ({"bytes": found.st_size + 1}, {"modified": int(found.st_mtime) - 1}, {"path": "results/gone.csv"},
                   {"path": "results"}, {"path": "a\0b"})
        self.copy({"saved": [{**as_saved, **other} for other in changed]})
        self.assertEqual(self.files("dst"), [])
        for kept in (as_saved, {**as_saved, "modified": None}):
            self.client.delete("/api/projects/dst")
            # An earlier run of the cell saved another version.
            self.copy({"saved": [{**as_saved, "bytes": 1}, kept, {**as_saved, "bytes": 2}]})
            self.assertEqual(self.files("dst"), ["results/table.csv"])

    def test_a_search_log_is_copied_under_its_exact_name_and_not_through_a_link(self):
        knowledge, literature = SEARCH_LOGS
        self.write(f"other/{literature}")
        (self.root / "src" / literature).unlink()
        (self.root / "src" / literature).symlink_to(self.root / "other" / literature)
        self.write(f"src/{knowledge}.old")
        self.copy({"runs": SEARCH_LOGS, "files": [literature, f"{knowledge}.old", f"./{knowledge}", f"{knowledge}/",
                                                  f"data/../{knowledge}", knowledge.upper()]})
        self.assertEqual(self.files("dst"), [])

    def test_a_copy_with_only_skips_paths_that_leave_the_note(self):
        self.write("other/secret.txt")
        (self.root / "src" / "linked").symlink_to("../other")
        (self.root / "src" / "linked.txt").symlink_to("../other/secret.txt")
        (self.root / "src" / "runs" / "cell_3").symlink_to("../../other")
        self.copy({"runs": ["/etc", "../other", "runs/cell_3", "data", ""],
                   "files": [str(self.root / "other/secret.txt"), "../other/secret.txt", "data/../notes.txt",
                             "linked/secret.txt", "linked.txt", "data", "", "a\0b"]})
        self.assertEqual(self.files("dst"), [])

    def test_a_copy_with_a_limit_that_cannot_be_read_copies_nothing(self):
        for only in (None, [], "runs", {"runs": None}, {"files": 5}, {"saved": ["notes.txt"]}):
            self.assertEqual(self.copy(only)[0], 400, only)
        self.assertFalse((self.root / "dst").exists())


if __name__ == "__main__":
    unittest.main()
