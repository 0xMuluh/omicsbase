"""The code review tools as an MCP client sees them; no network and no model calls."""
import asyncio
import unittest

from engine import server

NAMES = ["start_code_review", "read_review_file", "add_review_comments"]


class ReviewToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools = [tool.model_dump(by_alias=True) for tool in asyncio.run(server.mcp.list_tools())]
        cls.names = [tool["name"] for tool in tools]
        cls.schemas = {tool["name"]: tool["inputSchema"] for tool in tools}

    def test_the_tools_are_listed_after_read_cell(self):
        start = self.names.index("read_cell") + 1
        self.assertEqual(self.names[start:start + 3], NAMES)
        self.assertIn("start_code_review", server.NOTE_INSTRUCTIONS)

    def test_the_tools_take_the_note_and_their_arguments(self):
        arguments = {
            "start_code_review": (["repository", "ref", "paths", "thread_id"], ["repository"]),
            "read_review_file": (["review_id", "path", "from_line", "to_line", "thread_id"], ["review_id", "path"]),
            "add_review_comments": (["review_id", "comments", "thread_id"], ["review_id", "comments"]),
        }
        for name, (names, required) in arguments.items():
            schema = self.schemas[name]
            self.assertEqual(list(schema["properties"]), names)
            self.assertEqual(schema["required"], required)
            self.assertEqual(schema["properties"]["thread_id"]["default"], "")
        lines = self.schemas["read_review_file"]["properties"]
        self.assertEqual((lines["from_line"]["default"], lines["to_line"]["default"]), (1, 0))

    def test_the_schema_describes_a_comment(self):
        schema = self.schemas["add_review_comments"]
        self.assertEqual(schema["properties"]["comments"]["items"], {"$ref": "#/$defs/ReviewComment"})
        comment = schema["$defs"]["ReviewComment"]
        self.assertEqual(list(comment["properties"]), [
            "type", "title", "why", "path", "from_line", "to_line", "quote", "replacement", "link", "link_title"])
        for name, field in comment["properties"].items():
            self.assertTrue(field.get("description"), name)

    def test_the_schema_lets_a_bad_comment_reach_its_own_check(self):
        comment = self.schemas["add_review_comments"]["$defs"]["ReviewComment"]
        self.assertNotIn("required", comment)
        fields = comment["properties"]
        self.assertNotIn("enum", fields["type"])
        for name in ("type", "title", "why"):
            self.assertIn("Required", fields[name]["description"])
        for name in ("fix", "mia", "bioc", "check", "gap"):
            self.assertIn(f"{name}: ", fields["type"]["description"])
        for name in ("path", "from_line", "to_line", "quote"):
            self.assertIn("Required for fix, mia and bioc", fields[name]["description"])
        for name in ("from_line", "to_line"):
            self.assertEqual([option["type"] for option in fields[name]["anyOf"]], ["integer", "string", "null"])

    def test_other_clients_keep_no_reviews(self):
        comment = server.ReviewComment(type="check", title="Which samples?", why="The filter is not explained.")
        answers = [server.start_code_review("microbiome/mia"), server.read_review_file("r1", "a.R"),
                   server.add_review_comments("r1", [comment])]
        self.assertEqual(answers, [f"This client keeps no reviews; {name} works in OmicsBase notes." for name in NAMES])


if __name__ == "__main__":
    unittest.main()
