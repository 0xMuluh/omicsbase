"""How the engine stops a cell: withdraw it, interrupt R, or kill it. No R."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.kernel import executor, note_kernel


class FakeR:
    def poll(self):
        return None


class StopRequestTests(unittest.TestCase):
    """How a cell is stopped, with a fake session: nothing is signalled or killed."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-stop-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / note_kernel.KERNEL_DIR_REL
        self.root.mkdir(parents=True)
        self.request_file = self.root / note_kernel.REQUEST_FILE_NAME
        self.handle = note_kernel.KernelHandle(self.temp.name, 0, FakeR())
        self.handle.ran_cell = True
        self.did = []
        self.on_interrupt = lambda: None
        for item in (
            patch.object(note_kernel, "interrupt_kernel", self.interrupt),
            patch.object(note_kernel, "kill_kernel", lambda handle: self.did.append("kill")),
            patch.object(note_kernel, "POLL_INTERVAL", 0.01),
            patch.object(note_kernel, "INTERRUPT_WAIT_SECONDS", 0.3),
        ):
            item.start()
            self.addCleanup(item.stop)

    def interrupt(self, handle):
        self.assertTrue((Path(self.temp.name) / "run" / note_kernel.CONSOLE_FILE_NAME).exists())
        self.did.append("interrupt")
        self.on_interrupt()

    def begin(self):
        """R takes the request and begins the cell."""
        self.request_file.unlink(missing_ok=True)
        (Path(self.temp.name) / "run").mkdir(exist_ok=True)
        (Path(self.temp.name) / "run" / note_kernel.CONSOLE_FILE_NAME).touch()

    def finish(self, **fields):
        (self.root / "done-r1.json").write_text(json.dumps({"id": "r1", "status": "ok", **fields}))

    def request(self, cancel_check=lambda: True):
        return note_kernel.request_cell(self.handle, request_id="r1", run_dir_rel="run", source="1",
                                        cancel_check=cancel_check)

    def cancel_running(self):
        def cancelled():
            self.begin()
            return True

        return self.request(cancelled)

    def test_an_interrupted_cell_keeps_its_session(self):
        self.on_interrupt = lambda: self.finish(interrupted=True)
        with self.assertRaises(note_kernel.KernelCancelled) as stopped:
            self.cancel_running()
        self.assertTrue(stopped.exception.session_kept)
        self.assertEqual(str(stopped.exception), "Cell execution cancelled")
        self.assertEqual(self.did, ["interrupt"])

    def test_the_time_limit_interrupts_too(self):
        self.on_interrupt = lambda: self.finish(interrupted=True)
        self.begin()
        clock = time.monotonic
        # The limit is six seconds at least; a faster clock spares the wait.
        with patch.object(note_kernel.time, "monotonic", lambda: clock() * 50):
            with self.assertRaisesRegex(note_kernel.KernelTimeout, "exceeded its timeout") as stopped:
                note_kernel.request_cell(self.handle, request_id="r1", run_dir_rel="run", source="1",
                                         timeout_seconds=1)
        self.assertTrue(stopped.exception.session_kept)
        self.assertEqual(self.did, ["interrupt"])

    def test_a_cell_that_does_not_stop_is_interrupted_once_then_killed(self):
        started = time.monotonic()
        with self.assertRaises(note_kernel.KernelCancelled) as stopped:
            self.cancel_running()
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertFalse(stopped.exception.session_kept)
        self.assertEqual(self.did, ["interrupt", "kill"])

    def test_a_cell_that_finishes_in_the_grace_time_returns_its_result(self):
        self.on_interrupt = lambda: self.finish(interrupted=False)
        self.assertEqual(self.cancel_running()["status"], "ok")
        self.assertEqual(self.did, ["interrupt"])

    def test_no_interrupt_is_sent_once_the_cell_has_ended(self):
        self.begin()
        self.finish()
        self.assertEqual(self.request()["status"], "ok")
        self.assertEqual(self.did, [])

    def test_r_that_dies_of_the_interrupt_leaves_a_cancelled_cell(self):
        self.on_interrupt = lambda: setattr(self.handle.proc, "poll", lambda: 1)
        with self.assertRaises(note_kernel.KernelCancelled) as stopped:
            self.cancel_running()
        self.assertFalse(stopped.exception.session_kept)

    def test_a_session_killed_after_the_interrupted_cell_is_not_called_kept(self):
        def answer_and_die():
            self.finish(interrupted=True)
            self.handle.proc.poll = lambda: -9

        self.on_interrupt = answer_and_die
        with self.assertRaises(note_kernel.KernelCancelled) as stopped:
            self.cancel_running()
        self.assertFalse(stopped.exception.session_kept)
        self.handle.out_of_memory = "4Gi"
        self.handle.proc.poll = lambda: None
        with self.assertRaises(note_kernel.KernelOutOfMemory):
            self.cancel_running()

    def test_a_done_marker_that_r_did_not_write_ends_the_cell(self):
        self.on_interrupt = lambda: (self.root / "done-r1.json").write_text("[]")
        self.assertEqual(self.cancel_running()["status"], "ok")

    def test_a_request_a_live_session_has_not_taken_is_withdrawn(self):
        started = time.monotonic()
        with self.assertRaises(note_kernel.KernelCancelled) as stopped:
            self.request()
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertTrue(stopped.exception.session_kept)
        self.assertFalse(self.request_file.exists())
        self.assertEqual(self.did, [])

    def test_a_cell_r_has_taken_is_interrupted_once_it_begins(self):
        def cancelled():
            self.request_file.unlink()
            threading.Timer(0.1, self.begin).start()
            return True

        self.on_interrupt = lambda: self.finish(interrupted=True)
        # Long enough that a slow machine does not kill the session before the cell begins.
        with patch.object(note_kernel, "INTERRUPT_WAIT_SECONDS", 30), \
                self.assertRaises(note_kernel.KernelCancelled) as stopped:
            self.request(cancelled)
        self.assertTrue(stopped.exception.session_kept)
        self.assertEqual(self.did, ["interrupt"])

    def test_a_session_that_is_still_starting_is_killed_at_once(self):
        self.handle.ran_cell = False
        started = time.monotonic()
        with self.assertRaises(note_kernel.KernelCancelled) as stopped:
            self.request()
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertFalse(stopped.exception.session_kept)
        self.assertFalse(self.request_file.exists())
        self.assertEqual(self.did, ["kill"])

    def test_a_session_counts_as_live_after_its_first_cell(self):
        self.handle.ran_cell = False
        self.finish()
        self.request(cancel_check=None)
        self.assertTrue(self.handle.ran_cell)
        # One taken over from an earlier engine may hold objects.
        self.assertTrue(note_kernel.KernelHandle(self.temp.name, 1).ran_cell)

    def test_the_result_says_whether_the_session_was_kept(self):
        for error, key in ((note_kernel.KernelCancelled, "cancelled"), (note_kernel.KernelTimeout, "timed_out")):
            for kept in (True, False):
                with self.subTest(key, kept=kept), \
                        patch.object(executor, "ensure_kernel", return_value=self.handle), \
                        patch.object(executor, "request_cell", side_effect=error("stopped", session_kept=kept)):
                    result = executor.execute_note_cell(self.temp.name, "note", "1")
                self.assertTrue(result[key])
                self.assertIs(result["session_kept"], kept)
                self.assertFalse(result["success"])
                self.assertNotIn("done", result)


if __name__ == "__main__":
    unittest.main()
