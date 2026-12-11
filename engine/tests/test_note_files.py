"""Uploads into a note and note copies go through the engine's API, not a shared disk."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from engine import server

SECRET = "test-secret"


class NoteFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-note-files-test-")
        self.patches = [
            patch.object(server, "PROJECTS_DIR", self.temp.name),
            patch.object(server, "INTERNAL_SECRET", SECRET),
            patch.dict(os.environ, {"OMICSBASE_AUTH_SECRET": SECRET}),
        ]
        for item in self.patches:
            item.start()
        self.client = TestClient(server.app)
        self.root = Path(self.temp.name)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def put(self, note, name, body, secret=SECRET, file_id=None):
        headers = {"X-Internal-Secret": secret} | ({"X-File-Id": file_id} if file_id else {})
        return self.client.put(f"/api/projects/{note}/data/{name}", content=body, headers=headers)

    def owner(self, note, name, file_id):
        response = self.client.head(f"/api/projects/{note}/data/{name}",
                                    headers={"X-Internal-Secret": SECRET, "X-File-Id": file_id})
        return response.status_code, response.headers.get("x-data-owner")

    def test_upload_lands_in_the_note_data_folder(self):
        response = self.put("note1", "counts.tsv", b"a\tb\n1\t2\n")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"success": True, "workspacePath": "data/counts.tsv", "bytes": 8})
        self.assertEqual((self.root / "note1" / "data" / "counts.tsv").read_bytes(), b"a\tb\n1\t2\n")
        self.assertEqual([p.name for p in (self.root / "note1" / "data").iterdir()], ["counts.tsv"])

    def test_upload_over_the_size_limit_is_refused_and_leaves_nothing(self):
        with patch.object(server, "MAX_UPLOAD_BYTES", 4):
            self.assertEqual(self.put("note1", "big.tsv", b"12345").status_code, 413)
            chunks = iter([b"123", b"45"])  # no Content-Length: counted while it streams
            self.assertEqual(self.put("note1", "big.tsv", chunks).status_code, 413)
            self.assertEqual(self.put("note1", "small.tsv", b"1234").status_code, 200)
        self.assertEqual(sorted(p.name for p in (self.root / "note1" / "data").iterdir()), ["small.tsv"])

    def test_upload_keeps_the_existing_working_copy(self):
        self.put("note1", "counts.tsv", b"original")
        response = self.put("note1", "counts.tsv", b"replacement")
        self.assertEqual(response.json()["bytes"], len(b"original"))
        self.assertEqual((self.root / "note1" / "data" / "counts.tsv").read_bytes(), b"original")

    def test_head_tells_whether_a_note_already_has_the_file(self):
        url = "/api/projects/note1/data/counts.tsv"
        headers = {"X-Internal-Secret": SECRET}
        self.assertEqual(self.client.head(url, headers=headers).status_code, 404)
        self.put("note1", "counts.tsv", b"x")
        self.assertEqual(self.client.head(url, headers=headers).status_code, 200)

    def test_a_name_belongs_to_the_upload_that_stored_it(self):
        self.assertEqual(self.owner("note1", "counts.tsv", "f1"), (404, None))
        self.assertEqual(self.put("note1", "counts.tsv", b"first", file_id="f1").status_code, 200)
        self.assertEqual(self.owner("note1", "counts.tsv", "f1"), (200, "self"))
        self.assertEqual(self.owner("note1", "counts.tsv", "f2"), (200, "other"))
        taken = self.put("note1", "counts.tsv", b"second", file_id="f2")
        self.assertEqual(taken.status_code, 409)
        # The owner keeps its working copy, which R may have changed.
        (self.root / "note1" / "data" / "counts.tsv").write_bytes(b"first, edited")
        self.assertEqual(self.put("note1", "counts.tsv", b"first", file_id="f1").status_code, 200)
        self.assertEqual((self.root / "note1" / "data" / "counts.tsv").read_bytes(), b"first, edited")

    def test_another_upload_with_the_same_bytes_still_needs_its_own_name(self):
        self.put("note1", "counts.tsv", b"same", file_id="f1")
        self.assertEqual(self.put("note1", "counts.tsv", b"same", file_id="f2").status_code, 409)

    def test_a_copy_without_owner_goes_to_the_upload_with_its_bytes(self):
        self.put("note1", "counts.tsv", b"old upload")
        self.assertEqual(self.owner("note1", "counts.tsv", "f1"), (200, "none"))
        self.assertEqual(self.put("note1", "counts.tsv", b"new upload", file_id="f1").status_code, 409)
        self.assertEqual(self.put("note1", "counts.tsv", b"old upload", file_id="f2").status_code, 200)
        self.assertEqual(self.owner("note1", "counts.tsv", "f2"), (200, "self"))

    def test_a_removed_copy_frees_its_name(self):
        self.put("note1", "counts.tsv", b"first", file_id="f1")
        (self.root / "note1" / "data" / "counts.tsv").unlink()
        self.assertEqual(self.put("note1", "counts.tsv", b"second", file_id="f2").status_code, 200)
        self.assertEqual(self.owner("note1", "counts.tsv", "f2"), (200, "self"))

    def test_upload_rejects_an_unsafe_file_id(self):
        self.assertEqual(self.put("note1", "counts.tsv", b"x", file_id="../f1").status_code, 400)

    def test_upload_needs_the_secret(self):
        self.assertEqual(self.put("note1", "counts.tsv", b"x", secret="wrong").status_code, 401)
        self.assertFalse((self.root / "note1").exists())

    def test_upload_rejects_unsafe_names(self):
        for note, name in (("note1", ".hidden"), ("note1", "..%2Fescape"), ("bad.id", "x.tsv")):
            self.assertIn(self.put(note, name, b"x").status_code, (400, 404))
        self.assertFalse(any(self.root.rglob("escape")))

    def test_copy_takes_files_and_saved_session_but_not_the_live_process_or_bad_saves(self):
        kernel = self.root / "src" / ".omicsbase" / "note-kernel"
        kernel.mkdir(parents=True)
        (kernel / "workspace.RData").write_bytes(b"saved")
        (kernel / "workspace.RData.bad-20261122-135246").write_bytes(b"unreadable")
        (kernel / "kernel.pid").write_text("12345")
        (kernel / "execute.lock").write_text("")
        (self.root / "src" / "data").mkdir()
        (self.root / "src" / "data" / "counts.tsv").write_text("x")
        response = self.client.post("/api/projects/dst/copy", json={"source": "src"},
                                    headers={"X-Internal-Secret": SECRET})
        self.assertEqual(response.json(), {"success": True, "copied": True})
        copied = self.root / "dst" / ".omicsbase" / "note-kernel"
        self.assertEqual((copied / "workspace.RData").read_bytes(), b"saved")
        self.assertFalse((copied / "workspace.RData.bad-20261122-135246").exists())
        self.assertFalse((copied / "kernel.pid").exists())
        self.assertFalse((copied / "execute.lock").exists())
        self.assertTrue((self.root / "dst" / "data" / "counts.tsv").exists())

    def test_copy_without_data_keeps_results_but_not_uploads_or_saved_session(self):
        (self.root / "src" / ".omicsbase" / "note-kernel").mkdir(parents=True)
        (self.root / "src" / ".omicsbase" / "note-kernel" / "workspace.RData").write_bytes(b"saved")
        (self.root / "src" / "data").mkdir()
        (self.root / "src" / "data" / "counts.tsv").write_text("x")
        (self.root / "src" / "runs" / "r1" / "plots").mkdir(parents=True)
        (self.root / "src" / "runs" / "r1" / "plots" / "plot1.png").write_bytes(b"png")
        (self.root / "src" / "runs" / "r1" / "data").mkdir()
        (self.root / "src" / "runs" / "r1" / "data" / "table.csv").write_text("y")
        response = self.client.post("/api/projects/dst/copy", json={"source": "src", "include_data": False},
                                    headers={"X-Internal-Secret": SECRET})
        self.assertEqual(response.json(), {"success": True, "copied": True})
        self.assertFalse((self.root / "dst" / "data").exists())
        self.assertFalse((self.root / "dst" / ".omicsbase" / "note-kernel").exists())
        self.assertTrue((self.root / "dst" / "runs" / "r1" / "plots" / "plot1.png").exists())
        self.assertTrue((self.root / "dst" / "runs" / "r1" / "data" / "table.csv").exists())

    def test_copy_of_a_note_without_files_is_a_no_op(self):
        response = self.client.post("/api/projects/dst/copy", json={"source": "missing"},
                                    headers={"X-Internal-Secret": SECRET})
        self.assertEqual(response.json(), {"success": True, "copied": False})
        self.assertFalse((self.root / "dst").exists())

    def test_copy_needs_the_secret_and_safe_ids(self):
        self.assertEqual(self.client.post("/api/projects/dst/copy", json={"source": "src"}).status_code, 401)
        bad = self.client.post("/api/projects/dst/copy", json={"source": "../etc"},
                               headers={"X-Internal-Secret": SECRET})
        self.assertEqual(bad.status_code, 400)

    def delete(self, path, secret=SECRET):
        return self.client.delete(path, headers={"X-Internal-Secret": secret})

    def test_deleting_a_note_removes_its_folder(self):
        self.put("note1", "counts.tsv", b"1")
        (self.root / "note1" / "runs").mkdir()
        (self.root / "note2").mkdir()
        self.assertEqual(self.delete("/api/projects/note1", secret="wrong").status_code, 401)
        self.assertTrue((self.root / "note1").exists())
        self.assertEqual(self.delete("/api/projects/note1").json(), {"success": True, "deleted": True})
        self.assertFalse((self.root / "note1").exists())
        self.assertTrue((self.root / "note2").exists())
        # Deleting again, or a note that never ran, succeeds with nothing to remove.
        self.assertEqual(self.delete("/api/projects/note1").json(), {"success": True, "deleted": False})
        # The Reports tree is not a note.
        (self.root / "users").mkdir()
        self.assertEqual(self.delete("/api/projects/users").status_code, 400)
        self.assertTrue((self.root / "users").exists())

    def test_deleting_a_users_reports_removes_their_folders_and_links_only(self):
        for user in ("alice", "bob"):
            (self.root / "users" / user / f"report-{user}").mkdir(parents=True)
            os.symlink(os.path.join("users", user, f"report-{user}"), self.root / f"report-{user}")
        self.assertEqual(self.delete("/api/users/alice/reports", secret="wrong").status_code, 401)
        self.assertEqual(self.delete("/api/users/alice/reports").json(), {"success": True, "deleted": True})
        self.assertFalse((self.root / "users" / "alice").exists())
        self.assertFalse(os.path.lexists(self.root / "report-alice"))
        self.assertTrue((self.root / "users" / "bob" / "report-bob").is_dir())
        self.assertTrue((self.root / "report-bob").is_symlink())
        self.assertIn(self.delete("/api/users/..%2Fbob/reports").status_code, (400, 404))


if __name__ == "__main__":
    unittest.main()
