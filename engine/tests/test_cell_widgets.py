"""Interactive outputs a cell made: one self-contained page each in the run's widgets/ folder,
reported beside its plots and tables. No R runs here; the kernel's own capture is R code."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.kernel import executor, note_kernel

BASE = "http://engine:8001"


def run_writing(files):
    """Runs a cell whose kernel writes `files` (path relative to the run folder) and
    returns the engine's result."""
    with tempfile.TemporaryDirectory() as projects:
        note = Path(projects) / "note-1"
        note.mkdir(parents=True)

        def fake_request(handle, request_id, run_dir_rel, source, timeout_seconds, cancel_check,
                         on_phase=None):
            for rel, body in files.items():
                path = note / run_dir_rel / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body)
            return {"id": request_id}

        with patch.object(executor, "ensure_kernel", return_value=object()), \
                patch.object(executor, "request_cell", side_effect=fake_request):
            return executor.execute_note_cell(projects, "note-1", "ggplotly(p)", base_url=BASE)


class WidgetResultTests(unittest.TestCase):
    def test_a_widget_page_is_reported_with_its_size_and_url(self):
        result = run_writing({"widgets/widget_001.html": "<html>plotly</html>"})
        run_dir = result["engine_run_dir"]
        self.assertEqual(result["widgets"], [{
            "file": "widget_001.html",
            "bytes": len("<html>plotly</html>"),
            "url": f"{BASE}/projects/note-1/{run_dir}/widgets/widget_001.html",
        }])
        self.assertIn(f"[Interactive output]({result['widgets'][0]['url']})", result["markdown"])

    def test_widgets_are_reported_in_order_and_other_files_are_left_alone(self):
        result = run_writing({
            "widgets/widget_002.html": "b",
            "widgets/widget_001.html": "a",
            "widgets/widget_001_files/jquery.js": "x",
            "plots/plot_001.png": "\x89PNG" + "0" * 200,
        })
        self.assertEqual([w["file"] for w in result["widgets"]],
                         ["widget_001.html", "widget_002.html"])
        self.assertEqual(len(result["plots"]), 1)

    def test_a_run_without_widgets_reports_none(self):
        self.assertEqual(run_writing({})["widgets"], [])


class KernelScriptTests(unittest.TestCase):
    """The capture itself is R in the kernel script; check the script it renders."""

    def test_the_kernel_saves_printed_widgets_as_self_contained_pages(self):
        script = note_kernel.build_kernel_script()
        self.assertIn("inherits(x, 'htmlwidget')", script)
        self.assertIn("selfcontained = TRUE", script)
        self.assertIn(str(note_kernel.WIDGET_MAX_BYTES), script)
        # The widget check runs before data frames, so DT::datatable(df) stays interactive.
        self.assertLess(script.index(".note_widget <- function"),
                        script.index(".note_display <- function"))
        self.assertLess(script.index("if (.note_widget(x))"),
                        script.index("is.data.frame(x) && ncol(x) > 0L"))

    def test_a_cell_that_captures_no_plots_says_why_its_widget_is_not_shown(self):
        script = note_kernel.build_kernel_script(capture_plots=False)
        self.assertIn("the cell runs without plot capture", script)

    def test_a_page_that_still_loads_from_the_network_is_flagged(self):
        script = note_kernel.build_kernel_script()
        self.assertIn("still loads a library from the network", script)

    def test_a_page_is_built_outside_the_run_and_copied_in_only_when_whole(self):
        script = note_kernel.build_kernel_script()
        widget = script[script.index(".note_widget <- function"):
                        script.index(".note_display <- function")]
        self.assertIn("saveWidget(x, tmp,", widget)
        self.assertLess(widget.index("if (!saved) return(TRUE)"),
                        widget.index("file.copy(tmp, f"))
        self.assertLess(widget.index("{0}".format(note_kernel.WIDGET_MAX_BYTES)),
                        widget.index("file.copy(tmp, f"))
        self.assertLess(widget.index("file.copy(tmp, f"),
                        widget.index(".note_state$widgets <- .note_state$widgets + 1L"))


if __name__ == "__main__":
    unittest.main()
