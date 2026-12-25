"""Stopping a cell: R is interrupted and keeps its objects, or is killed when it does not
answer. With real R; no model API calls."""
import asyncio
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from engine import server
from engine.kernel import executor, note_folder, note_kernel

# What a stopped cell must leave as it found it.
STATE = "print(c(sink.number(), nrow(showConnections()), length(dev.list()))); print(basename(getwd()))"


class StopCellTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-stop-test-")
        self.scope = os.path.join(self.temp.name, "note")
        self.patches = [patch.object(server, "PROJECTS_DIR", self.temp.name)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for path, handle in list(note_kernel._kernels.items()):
            if path.startswith(self.temp.name):
                note_kernel.kill_kernel(handle)
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    async def run_cell(self, code, timeout=60, execution_id=None):
        return await asyncio.to_thread(server._run_cell, code, "note", timeout, execution_id)

    def handle(self):
        return note_kernel._kernels[self.scope]

    def cancel(self, execution_id):
        note_folder.open_to_append(*server._cancel_flag("note", execution_id), make=True).close()

    async def cancel_when(self, code, reached):
        """Runs code and cancels it once reached(status) holds. The result, and how long the
        cell took to stop."""
        execution_id = uuid.uuid4().hex[:24]
        run = asyncio.create_task(self.run_cell(code, execution_id=execution_id))
        for _ in range(600):
            status = server._execution_status("note", execution_id, 0)
            if status and reached(status):
                break
            await asyncio.sleep(0.05)
        else:
            self.fail(f"the cell did not get there: {status}")
        self.assertFalse(run.done())
        started = time.monotonic()
        self.cancel(execution_id)
        return await run, time.monotonic() - started

    async def cancel_running(self, code):
        return await self.cancel_when(code, lambda status: "begun" in status["output"])

    async def cancel_in_system(self, command, then=""):
        """Cancels a cell while command runs in system(), where R ignores the interrupt."""
        # The command itself gives the sign: before system() an interrupt would still count.
        sign = Path(self.scope) / f"begun-{uuid.uuid4().hex}"
        return await self.cancel_when(f'system("touch {sign.name}; {command}"); {then}',
                                      lambda status: sign.exists())

    async def test_cancel_keeps_the_session_its_objects_and_the_output(self):
        await self.run_cell("x <- 41")
        before = (await self.run_cell(STATE))["stdout"]
        pid = self.handle().pid
        # base::cat() text stays in evaluate() until the expression ends.
        result, seconds = await self.cancel_running(
            'y <- 1; setwd(tempdir())\n'
            '{ plot(1); cat("begun\\n"); base::cat("held back\\n"); Sys.sleep(60) }\nz <- 1')
        self.assertTrue(result["cancelled"], result)
        self.assertTrue(result["session_kept"], result)
        self.assertFalse(result["success"])
        self.assertNotIn("done", result)
        self.assertLess(seconds, note_kernel.INTERRUPT_WAIT_SECONDS)
        self.assertIn("begun\nheld back\n", executor.read_console(self.scope, result["run_dir"]))
        self.assertEqual((await self.run_cell(STATE))["stdout"], before)
        result = await self.run_cell('print(x + 1); print(c(exists("y"), exists("z")))')
        self.assertTrue(result["success"], result)
        self.assertEqual(result["stdout"], "[1] 42\n[1]  TRUE FALSE\n")
        self.assertEqual(self.handle().pid, pid)

    async def test_the_time_limit_keeps_the_session(self):
        await self.run_cell("x <- 41")
        pid = self.handle().pid
        result = await self.run_cell("repeat sqrt(2)", timeout=1)
        self.assertTrue(result["timed_out"], result)
        self.assertTrue(result["session_kept"], result)
        self.assertNotIn("done", result)
        self.assertEqual((await self.run_cell("print(x + 1)"))["stdout"], "[1] 42\n")
        self.assertEqual(self.handle().pid, pid)

    async def test_an_interrupted_slow_cell_is_still_saved(self):
        with patch.object(note_kernel, "SAVE_AFTER_CELL_SECONDS", 0):
            result, _ = await self.cancel_running('y <- 41; cat("begun\\n"); Sys.sleep(60)')
        self.assertTrue(result["session_kept"], result)
        await self.run_cell("1")  # begins after the save
        note_kernel.kill_kernel(self.handle())
        self.assertIn("[1] 42", (await self.run_cell("print(y + 1)"))["stdout"])

    async def test_a_cell_that_does_not_stop_is_killed_and_the_session_restored(self):
        cells = {
            "swallowed": lambda: self.cancel_running(
                'repeat tryCatch({ cat("begun\\n"); Sys.sleep(60) }, interrupt = function(e) NULL)'),
            "in system()": lambda: self.cancel_in_system("sleep 8"),
        }
        for name, cancel in cells.items():
            with self.subTest(name), patch.object(note_kernel, "INTERRUPT_WAIT_SECONDS", 1):
                with patch.object(note_kernel, "SAVE_AFTER_CELL_SECONDS", 0):
                    await self.run_cell("x <- 41")
                await self.run_cell("1")  # begins after the save
                pid = self.handle().pid
                result, seconds = await cancel()
                self.assertTrue(result["cancelled"], result)
                self.assertFalse(result["session_kept"], result)
                self.assertGreaterEqual(seconds, 1)
                result = await self.run_cell("print(x + 1)")
                self.assertIn("session was restarted; 1 saved objects were restored", result["stdout"])
                self.assertIn("[1] 42", result["stdout"])
                self.assertNotEqual(self.handle().pid, pid)

    async def test_a_cell_that_finishes_after_the_cancel_returns_its_result(self):
        # system() ignores the interrupt, so the cell runs on to its end.
        result, _ = await self.cancel_in_system("sleep 1", then='print("finished")')
        self.assertTrue(result["success"], result)
        self.assertIn("done", result)
        self.assertNotIn("cancelled", result)
        self.assertIn("finished", result["stdout"])

    async def test_an_interrupt_that_comes_late_does_not_hit_the_next_cell(self):
        await self.run_cell("x <- 0")
        handle = self.handle()
        for i in range(1, 21):
            note_kernel.interrupt_kernel(handle)
            result = await self.run_cell("x <- x + 1; print(x)")
            self.assertEqual(result["stdout"], f"[1] {i}\n", result)
        # While R waits for a cell.
        note_kernel.interrupt_kernel(handle)
        await asyncio.sleep(0.5)
        self.assertEqual((await self.run_cell("print(x)"))["stdout"], "[1] 20\n")
        self.assertIs(self.handle(), handle)

    async def test_a_cancel_as_the_cell_ends_leaves_the_next_cell_alone(self):
        await self.run_cell("x <- 41")
        pid = self.handle().pid
        for step in range(10):
            execution_id = uuid.uuid4().hex[:24]
            run = asyncio.create_task(self.run_cell("Sys.sleep(0.5)", execution_id=execution_id))
            await asyncio.sleep(0.4 + step * 0.05)
            if not run.done():
                self.cancel(execution_id)
            await run
            result = await self.run_cell("print(x + 1)")
            self.assertEqual(result["stdout"], "[1] 42\n", result)
            self.assertEqual(self.handle().pid, pid)

    async def test_a_cancel_before_a_live_session_begins_the_cell_keeps_it(self):
        await self.run_cell("x <- 41")
        pid = self.handle().pid
        started = time.monotonic()
        result = await asyncio.to_thread(
            executor.execute_note_cell, self.temp.name, "note", "Sys.sleep(60); ran <- TRUE",
            cancel_check=lambda: True)
        self.assertTrue(result["cancelled"], result)
        self.assertTrue(result["session_kept"], result)
        self.assertLess(time.monotonic() - started, note_kernel.INTERRUPT_WAIT_SECONDS)
        result = await self.run_cell('print(x + 1); print(exists("ran"))')
        self.assertEqual(result["stdout"], "[1] 42\n[1] FALSE\n")
        self.assertEqual(self.handle().pid, pid)

    async def test_a_cancel_while_r_prepares_the_cell_stops_it_before_its_first_line(self):
        build = note_kernel.build_kernel_script
        prepared = "  .note_t1 <- proc.time()\n"

        def slow(**kwargs):
            script = build(**kwargs)
            self.assertEqual(script.count(prepared), 1)
            # Not Sys.sleep(), which lets interrupts through.
            return script.replace(
                prepared, prepared + "  while ((proc.time() - .note_t1)[['elapsed']] < 2) NULL\n")

        with patch.object(note_kernel, "build_kernel_script", slow):
            result, _ = await self.cancel_when("ran <- TRUE", lambda status: status["phase"] == "running")
        self.assertTrue(result["cancelled"], result)
        self.assertTrue(result["session_kept"], result)
        self.assertEqual((await self.run_cell('print(exists("ran"))'))["stdout"], "[1] FALSE\n")

    async def test_a_cell_that_interrupts_itself_fails_and_the_session_goes_on(self):
        result = await self.run_cell("x <- 41; tools::pskill(Sys.getpid(), tools::SIGINT); Sys.sleep(5)")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "The cell was interrupted.")
        self.assertIn("The cell was interrupted.", result["markdown"])
        self.assertEqual((await self.run_cell("print(x + 1)"))["stdout"], "[1] 42\n")


if __name__ == "__main__":
    unittest.main()
