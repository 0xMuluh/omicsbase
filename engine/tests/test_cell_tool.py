"""The cell tool's arguments; no R and no model calls."""
import inspect
import unittest

from engine import server


class CellToolTests(unittest.TestCase):
    def test_the_cell_tool_takes_the_analysis_choices(self):
        params = inspect.signature(server.execute_r_cell).parameters
        self.assertEqual(params["choices"].default, "")
        self.assertEqual(params["choices"].annotation, str)


if __name__ == "__main__":
    unittest.main()
