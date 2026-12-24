"""The engine follows no link in a note's folder. A cell can put a link, a pipe or a folder in
place of anything there, while the engine, which is not confined, reads and writes in it."""
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from engine import literature, server
from engine.kernel import cell_status, executor, note_folder, note_kernel, sandbox
from engine.kernel.cell_files import cell_files, snapshot
from engine.knowledge import book_refs

SECRET = "test-secret"
HEADERS = {"X-Internal-Secret": SECRET}
RUN = "a" * 24
RUN_DIR = "runs/cell_test"
OTHER_TEXT = "text of another note"
KERNEL_DIR = str(note_kernel.KERNEL_DIR_REL)


class NoteLinkCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-links-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.note, self.other = self.root / "note", self.root / "other"
        self.note.mkdir()
        self.write(self.other / RUN_DIR / note_kernel.CONSOLE_FILE_NAME, OTHER_TEXT)
        self.write(self.other / RUN_DIR / "tables" / "table_001.csv", f"a\n{OTHER_TEXT}\n")
        self.write(self.other / RUN_DIR / "plots" / "plot_001.png", OTHER_TEXT * 20)
        self.write(self.other / RUN_DIR / "widgets" / "widget_001.html", OTHER_TEXT)
        self.write(self.other / KERNEL_DIR / "tmp" / "Rtmp1", OTHER_TEXT)
        self.write(self.other / "secret.txt", OTHER_TEXT)
        for item in (patch.object(server, "PROJECTS_DIR", self.temp.name),
                     patch.object(server, "INTERNAL_SECRET", SECRET),
                     patch.dict(os.environ, {"OMICSBASE_ENGINE_SECRET": SECRET})):
            item.start()
            self.addCleanup(item.stop)
        self.client = TestClient(server.app, headers=HEADERS)
        self.before = self.others_files()

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def link(self, rel, target):
        """A link at rel in the note, in place of what is there."""
        path = self.note / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        path.unlink(missing_ok=True)
        path.symlink_to(target)

    def pipe(self, rel):
        path = self.note / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        os.mkfifo(path)

    def others_files(self):
        return {str(p.relative_to(self.other)): p.read_text() for p in self.other.rglob("*") if p.is_file()}

    def assert_other_note_untouched(self):
        self.assertEqual(self.others_files(), self.before)

    def within(self, seconds, action, *args, **kwargs):
        """The answer of action, which must not wait for the other end of a pipe."""
        answer = []
        thread = threading.Thread(target=lambda: answer.append(action(*args, **kwargs)), daemon=True)
        thread.start()
        thread.join(seconds)
        self.assertFalse(thread.is_alive(), "still waiting")
        return answer[0]


class CellOutputTests(NoteLinkCase):
    """What the engine shows after a cell: here a function in place of R changes the run's folder."""

    def run_cell(self, change):
        def request(handle, request_id, run_dir_rel, source, timeout_seconds, cancel_check, on_phase=None):
            change(run_dir_rel)
            return {"id": request_id}

        with patch.object(executor, "ensure_kernel", return_value=object()), \
                patch.object(executor, "request_cell", side_effect=request):
            return executor.execute_note_cell(self.temp.name, "note", "1")

    def assert_shows_nothing_of_the_other_note(self, result):
        self.assertNotIn(OTHER_TEXT, json.dumps(result, default=str))
        self.assertEqual((result["plots"], result["tables"], result["widgets"]), ([], [], []))

    def test_a_link_in_place_of_a_runs_file_is_not_shown(self):
        def change(run):
            self.link(f"{run}/{note_kernel.CONSOLE_FILE_NAME}", self.other / "secret.txt")
            self.link(f"{run}/plots/plot_001.png", self.other / RUN_DIR / "plots" / "plot_001.png")
            self.link(f"{run}/tables/table_001.csv", self.other / RUN_DIR / "tables" / "table_001.csv")
            self.link(f"{run}/widgets/widget_001.html", self.other / RUN_DIR / "widgets" / "widget_001.html")

        self.assert_shows_nothing_of_the_other_note(self.run_cell(change))

    def test_a_link_in_place_of_a_runs_folder_is_not_shown(self):
        def change(run):
            for name in ("plots", "tables", "widgets"):
                self.link(f"{run}/{name}", self.other / RUN_DIR / name)

        self.assert_shows_nothing_of_the_other_note(self.run_cell(change))

    def test_a_link_in_place_of_the_run_or_of_all_runs_is_not_shown(self):
        def change_run(run):
            self.link(run, self.other / RUN_DIR)

        def change_runs(run):
            (self.other / run).parent.mkdir(exist_ok=True)
            shutil.copytree(self.other / RUN_DIR, self.other / run)
            self.link("runs", self.other / "runs")

        self.assert_shows_nothing_of_the_other_note(self.run_cell(change_run))
        self.assert_shows_nothing_of_the_other_note(self.run_cell(change_runs))

    def test_events_are_not_read_through_a_link(self):
        events = self.write(self.other / "events.jsonl", json.dumps({"type": "error", "content": OTHER_TEXT}))
        result = self.run_cell(lambda run: self.link(f"{run}/{note_kernel.EVENTS_FILE_NAME}", events))
        self.assertIsNone(result["error"])

    def test_pipes_do_not_hold_the_engine(self):
        def change(run):
            for name in (note_kernel.CONSOLE_FILE_NAME, note_kernel.EVENTS_FILE_NAME, "calls.json",
                         "tables/table_001.csv", "plots/plot_001.png"):
                self.pipe(f"{run}/{name}")

        result = self.within(20, self.run_cell, change)
        self.assertTrue(result["success"], result)

    def test_a_runs_folder_is_not_made_through_a_link(self):
        self.link("runs", self.other / "runs")
        with self.assertRaises(OSError):
            self.run_cell(lambda run: None)
        self.assert_other_note_untouched()

    def test_the_list_of_saved_files_does_not_enter_a_folder_that_became_a_link(self):
        self.write(self.note / "results" / "mine.csv", "1")
        self.write(self.other / "results" / "theirs.csv", "1")
        real = os.scandir

        def scandir(path):
            # The cell's leftover process swaps the folder once the engine has seen it.
            found = list(real(path))
            if any(entry.name == "results" for entry in found) and not (self.note / "results").is_symlink():
                for entry in found:
                    entry.stat(follow_symlinks=False)
                self.link("results", self.other / "results")
            return _Listing(found)

        before = snapshot(str(self.root / "nothing"))
        with patch.object(os, "scandir", scandir):
            listed = cell_files(str(self.note), before, "note", "http://engine")
        self.assertNotIn("theirs.csv", json.dumps(listed))

    def test_the_book_badge_and_its_logs_do_not_follow_links(self):
        self.link(".omicsbase/knowledge-lookups.jsonl", self.other / "secret.txt")
        self.link(".omicsbase/literature-lookups.jsonl", self.other / "secret.txt")
        for log in (lambda: book_refs.log_lookups(self.note, [{"book": "oma", "heading": "h"}]),
                    lambda: literature.log_search(self.note, "q", 1, [])):
            with self.assertRaises(OSError):
                log()
        self.assertEqual(book_refs.read_lookups(self.note), [])
        self.assertEqual(literature.read_log(self.note), [])
        self.assert_other_note_untouched()


class _Listing(list):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class StatusTests(NoteLinkCase):
    def output(self, run_dir=RUN_DIR):
        return cell_status.read_output(str(self.note), {"run_dir": run_dir}, 0)[0]

    def test_live_output_is_not_read_through_a_link(self):
        console = f"{RUN_DIR}/{note_kernel.CONSOLE_FILE_NAME}"
        self.link(console, self.other / console)
        self.assertEqual(self.output(), "")
        self.link(RUN_DIR, self.other / RUN_DIR)
        self.assertEqual(self.output(), "")
        self.link("runs", self.other / "runs")
        self.assertEqual(self.output(), "")

    def test_live_output_comes_from_the_note_itself_only(self):
        # The record is in the note's folder too, where a cell can change it.
        self.assertEqual(self.output(f"../other/{RUN_DIR}"), "")
        self.assertEqual(self.output(str(self.other / RUN_DIR)), "")

    def test_live_output_and_status_do_not_wait_for_a_pipe(self):
        self.pipe(f"{RUN_DIR}/{note_kernel.CONSOLE_FILE_NAME}")
        self.pipe(f"{KERNEL_DIR}/exec-{RUN}.json")
        self.assertEqual(self.within(5, self.output), "")
        self.assertIsNone(self.within(5, cell_status.read, str(self.note), RUN))
        self.assertEqual(self.within(5, cell_status.active_runs, str(self.note)), 0)

    def test_a_record_that_a_cell_rewrote_does_not_stop_the_count_of_runs(self):
        for text in ("[]", "[" * 100_000, "1"):
            self.write(self.note / KERNEL_DIR / f"exec-{RUN}.json", text)
            self.assertIsNone(cell_status.read(str(self.note), RUN))
            self.assertEqual(cell_status.active_runs(str(self.note)), 0)

    def test_status_files_are_not_written_or_removed_through_a_link(self):
        theirs = self.write(self.other / KERNEL_DIR / f"exec-{RUN}.json", "{}")
        os.utime(theirs, (1, 1))
        self.before = self.others_files()
        self.link(f"{KERNEL_DIR}/exec-{RUN}.json.tmp", self.other / "secret.txt")
        cell_status.start(str(self.note), RUN, "running")
        self.assert_other_note_untouched()
        self.link(KERNEL_DIR, self.other / KERNEL_DIR)
        with self.assertRaises(OSError):
            cell_status.start(str(self.note), RUN, "running")
        cell_status.remove_old(str(self.note))
        self.assert_other_note_untouched()


class SessionFilesTests(NoteLinkCase):
    def start(self):
        with patch.object(note_kernel, "session_command",
                          lambda folder, command: (["/bin/echo", "started"], {"PATH": "/bin"})):
            handle = note_kernel.start_kernel(str(self.note))
        handle.proc.wait(5)

    def test_the_sessions_files_are_not_written_through_links(self):
        for name in ("kernel.R", "kernel.pid.tmp", "request.json.tmp"):
            self.link(f"{KERNEL_DIR}/{name}", self.other / "secret.txt")
        self.start()
        self.assert_other_note_untouched()
        self.link(f"{KERNEL_DIR}/kernel.log", self.other / "secret.txt")
        with self.assertRaises(OSError):
            self.start()
        self.assert_other_note_untouched()

    def test_a_session_does_not_start_in_a_folder_that_is_a_link(self):
        self.link(KERNEL_DIR, self.other / KERNEL_DIR)
        for start in (self.start, lambda: note_kernel.ensure_kernel(str(self.note)),
                      lambda: sandbox.session_command(str(self.note), ["Rscript"])):
            with self.assertRaises(OSError):
                start()
        self.assert_other_note_untouched()

    def test_a_locked_file_is_the_notes_own(self):
        for name in ("start.lock", "execute.lock"):
            self.link(f"{KERNEL_DIR}/{name}", self.other / name)
        with self.assertRaises(OSError):
            note_kernel.ensure_kernel(str(self.note))
        with self.assertRaises(OSError):
            server._run_cell("1", "note", 5)
        self.assert_other_note_untouched()

    def test_a_session_whose_folder_was_changed_is_stopped_and_the_others_still_are(self):
        handles = []
        for name in ("gone", "linked", "piped", "fine"):
            folder = self.root / name / KERNEL_DIR
            folder.mkdir(parents=True)
            process = subprocess.Popen(["/bin/sleep", "60"])
            handle = note_kernel.KernelHandle(str(self.root / name), process.pid, process)
            handle.last_used = 0
            handles.append(handle)
        shutil.rmtree(self.root / "gone")
        (self.root / "linked" / KERNEL_DIR / "execute.lock").symlink_to(self.other / "secret.txt")
        os.mkfifo(self.root / "piped" / KERNEL_DIR / "execute.lock")
        with patch.dict(note_kernel._kernels, {h.project_dir: h for h in handles}, clear=True), \
                patch.object(note_kernel, "SAVE_WAIT_SECONDS", 0.2):
            self.assertEqual(self.within(30, note_kernel.reap_idle_kernels), 4)
        self.assertTrue(all(handle.proc.poll() is not None for handle in handles))
        self.assertFalse((self.root / "gone").exists())

    def test_a_cell_still_has_its_time_limit_when_its_sessions_folder_becomes_a_link(self):
        (self.note / KERNEL_DIR).mkdir(parents=True)
        process = subprocess.Popen(["/bin/sleep", "60"])
        self.addCleanup(process.kill)
        handle = note_kernel.KernelHandle(str(self.note), process.pid, process)

        def swap():
            self.link(KERNEL_DIR, self.other / KERNEL_DIR)

        with patch.object(note_kernel, "R_START_SECONDS", 1):
            with self.assertRaises(note_kernel.KernelTimeout):
                note_kernel.request_cell(handle, request_id="r1", run_dir_rel=RUN_DIR, source="1", cancel_check=swap)
        self.assertIsNotNone(process.poll())

    def test_a_pid_file_that_a_cell_rewrote_does_not_stop_the_notes_deletion(self):
        for text in ("9" * 40, "x", ""):
            self.write(self.note / KERNEL_DIR / "kernel.pid", text)
            note_kernel.kill_note_kernel(str(self.note))
        self.pipe(f"{KERNEL_DIR}/kernel.pid")
        self.within(5, note_kernel.kill_note_kernel, str(self.note))


class RequestTests(NoteLinkCase):
    def test_an_upload_does_not_go_through_a_link(self):
        put = lambda name: TestClient(server.app, headers=HEADERS | {"X-File-Id": "f1"},
                                      raise_server_exceptions=False).put(f"/api/projects/note/data/{name}", content=b"x")
        self.link("data", self.other)
        self.assertNotEqual(put("counts.tsv").status_code, 200)
        self.assert_other_note_untouched()
        (self.note / "data").unlink()
        self.link("data/.owners", self.other)
        self.assertNotEqual(put("counts.tsv").status_code, 200)
        self.assert_other_note_untouched()

    def test_an_upload_does_not_wait_for_a_pipe_that_has_its_name(self):
        self.pipe("data/counts.tsv")
        response = self.within(10, lambda: self.client.put(
            "/api/projects/note/data/counts.tsv", content=b"x", headers={"X-File-Id": "f1"}))
        self.assertEqual(response.status_code, 409)

    def test_a_cancel_request_is_not_written_through_a_link(self):
        self.link(f"{KERNEL_DIR}/cancel-{RUN}.flag", self.other / "secret.txt")
        self.client.post("/api/cancel", json={"thread_id": "note", "execution_id": RUN})
        self.assert_other_note_untouched()

    def test_a_render_writes_no_starting_files_through_a_link(self):
        self.link("index.qmd", self.other / "index.qmd")
        with patch.object(asyncio, "create_subprocess_exec", side_effect=RuntimeError("not rendered here")):
            with self.assertRaises(RuntimeError):
                self.client.post("/api/projects/note/render")
        self.link("_site", self.other)
        self.write(self.other / "index.html", OTHER_TEXT)
        status = self.client.get("/api/projects/note/status").json()
        self.assertFalse(status["has_site"])
        self.assertNotIn("secret.txt", json.dumps(status["files"]))
        self.assertFalse((self.other / "index.qmd").exists())

    def test_the_status_of_a_note_is_listed_beside_the_engines_other_requests(self):
        def walk(*args):
            with self.assertRaises(RuntimeError):  # none runs in a thread of its own
                asyncio.get_running_loop()
            return iter([])

        with patch.object(note_folder, "walk", walk):
            self.assertEqual(self.client.get("/api/projects/note/status").json()["files"], [])

    def test_a_copy_keeps_links_as_links_and_leaves_pipes_out(self):
        self.write(self.note / "results" / "table.csv", "1")
        self.link("latest", "results")
        self.link("theirs.txt", self.other / "secret.txt")
        self.pipe("pipe")
        old = 1_600_000_000_123_456_789
        os.utime(self.note / "results" / "table.csv", ns=(old, old))
        response = self.within(10, self.client.post, "/api/projects/copy1/copy", json={"source": "note"})
        self.assertEqual(response.json(), {"success": True, "copied": True})
        copy = self.root / "copy1"
        self.assertEqual(os.readlink(copy / "latest"), "results")
        self.assertTrue((copy / "theirs.txt").is_symlink())
        self.assertFalse(os.path.lexists(copy / "pipe"))
        # The time tells whether a later cell has replaced a file, so a copy keeps it.
        self.assertEqual((copy / "results" / "table.csv").stat().st_mtime_ns, old)

    def test_a_copy_is_not_written_through_a_link_in_its_target(self):
        self.write(self.note / "results" / "secret.txt", "mine")
        self.write(self.note / "secret.txt", "mine")
        target = self.root / "copy2"
        target.mkdir()
        (target / "results").symlink_to(self.other)
        (target / "secret.txt").symlink_to(self.other / "secret.txt")
        self.client.post("/api/projects/copy2/copy", json={"source": "note"})
        self.assert_other_note_untouched()
        self.assertEqual((target / "secret.txt").read_text(), "mine")
        self.assertFalse((target / "secret.txt").is_symlink())


class ServedFilesTests(NoteLinkCase):
    def setUp(self):
        super().setUp()
        self.write(self.note / RUN_DIR / "plots" / "plot_001.png", "0123456789")
        self.write(self.note / "_site" / "index.html", "<p>site</p>")

    def get(self, path, **headers):
        return self.client.get(f"/projects/{path}", headers=headers, follow_redirects=False)

    def test_files_are_served_with_their_type_ranges_and_times(self):
        url = f"note/{RUN_DIR}/plots/plot_001.png"
        whole = self.get(url)
        self.assertEqual((whole.status_code, whole.text), (200, "0123456789"))
        self.assertEqual(whole.headers["content-type"], "image/png")
        part = self.get(url, Range="bytes=2-4")
        self.assertEqual((part.status_code, part.text), (206, "234"))
        self.assertEqual(self.get(url, **{"If-None-Match": whole.headers["etag"]}).status_code, 304)
        self.assertEqual(self.client.head(f"/projects/{url}").headers["content-length"], "10")
        self.assertEqual(self.client.post(f"/projects/{url}").status_code, 405)
        self.assertEqual(self.get(f"note/{RUN_DIR}/plots/none.png").status_code, 404)
        self.assertEqual(self.get(f"note/{RUN_DIR}/%00").status_code, 404)

    def test_a_folder_is_served_by_its_index_page(self):
        self.assertEqual(self.get("note/_site/").text, "<p>site</p>")
        self.assertTrue(self.get("note/_site").headers["location"].endswith("/projects/note/_site/"))
        self.assertEqual(self.get(f"note/{RUN_DIR}/").status_code, 404)

    def test_links_are_not_served(self):
        self.link("theirs.txt", self.other / "secret.txt")
        self.link("up.txt", "../other/secret.txt")
        self.link("folder", self.other)
        self.link("system.txt", "/etc/hostname")
        self.link("_site", self.other)
        self.write(self.other / "index.html", OTHER_TEXT)
        for path in ("theirs.txt", "up.txt", "folder/secret.txt", "folder/", "system.txt", "_site/", "_site/secret.txt"):
            self.assertEqual(self.get(f"note/{path}").status_code, 404, path)

    def test_a_pipe_is_not_waited_for(self):
        self.pipe("pipe.csv")
        self.assertEqual(self.within(5, self.get, "note/pipe.csv").status_code, 404)

    def test_a_report_is_served_by_the_link_the_engine_made_to_it(self):
        mine, theirs = self.root / "users" / "alice" / "report1", self.root / "users" / "bob" / "report2"
        self.write(mine / "_site" / "index.html", "alice's report")
        self.write(theirs / "_site" / "index.html", "bob's report")
        status = self.client.get("/api/projects/report1/status").json()
        self.assertTrue(status["has_site"])
        self.assertIn("_site", os.listdir(mine))
        self.assertEqual(os.readlink(self.root / "report1"), "users/alice/report1")
        self.assertEqual(self.get("report1/_site/").text, "alice's report")
        (mine / "peek").symlink_to("../../bob/report2/_site")
        self.assertEqual(self.get("report1/peek/").status_code, 404)
        # Any other link beside the notes is not followed, whoever made it.
        (self.root / "report3").symlink_to("users/bob/report2")
        (self.root / "report4").symlink_to("other")
        self.assertEqual(self.get("report3/_site/").status_code, 404)
        self.assertEqual(self.get("report4/secret.txt").status_code, 404)

    def test_a_folder_swapped_for_a_link_at_any_moment_gives_nothing_away(self):
        console = f"{RUN_DIR}/{note_kernel.CONSOLE_FILE_NAME}"
        self.write(self.note / console, "mine")
        real, aside = self.note / RUN_DIR, self.note / "aside"
        stop = threading.Event()

        def swap():
            while not stop.is_set():
                os.rename(real, aside)
                os.symlink(self.other / RUN_DIR, real)
                os.unlink(real)
                os.rename(aside, real)

        swapping = threading.Thread(target=swap)
        swapping.start()
        try:
            seen, end = set(), time.monotonic() + 6
            while time.monotonic() < end:
                seen.add(cell_status.read_output(str(self.note), {"run_dir": RUN_DIR}, 0)[0])
                seen.add(self.get(f"note/{RUN_DIR}/plots/plot_001.png").text[:20])
        finally:
            stop.set()
            swapping.join()
        self.assertIn("mine", seen)
        self.assertFalse([text for text in seen if OTHER_TEXT[:20] in text], seen)


class RealSessionTests(NoteLinkCase):
    """With real R, in the sandbox."""

    def tearDown(self):
        for path, handle in list(note_kernel._kernels.items()):
            if path.startswith(self.temp.name):
                note_kernel.kill_kernel(handle)

    def test_a_cell_that_links_its_output_to_the_engines_environment_shows_nothing_of_it(self):
        result = server._run_cell(
            'cat("printed first\\n")\n'
            'f <- list.files("runs", "note_console", all.files = TRUE, recursive = TRUE, full.names = TRUE)\n'
            'unlink(f); file.symlink("/proc/self/environ", f)\n'
            'invisible(file.symlink("../../../../other/secret.txt", file.path(dirname(f), "tables", "x.csv")))',
            "note", 60, RUN)
        self.assertTrue(result["success"], result)
        self.assertEqual((result["stdout"], result["tables"]), ("", []))
        self.assertEqual(server._execution_status("note", RUN, 0)["output"], "")

    def test_a_cell_may_use_links_inside_its_note(self):
        result = server._run_cell(
            'dir.create("results"); invisible(file.symlink("results", "latest"))\n'
            'writeLines("1", "latest/one.txt"); cat(readLines("latest/one.txt"))', "note", 60)
        self.assertEqual(result["stdout"], "1")
        self.assertEqual([f["path"] for f in result["files"]], ["results/one.txt"])


if __name__ == "__main__":
    unittest.main()
