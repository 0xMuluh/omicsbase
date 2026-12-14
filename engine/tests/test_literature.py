"""Literature searches for a note are logged there, and a reply's citations are checked against them."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import urllib.error
from unittest.mock import patch

from starlette.testclient import TestClient

from engine import literature, server

# Two records as Europe PMC returned them (resultType=core, 1 Dec 2026), abstracts shortened.
ARTICLE = {
    "id": "42993212", "source": "MED", "pmid": "42993212", "pmcid": None,
    "doi": "10.1007/s11274-026-05386-y",
    "title": "Genomic and probiotic characterization of newly isolated Akkermansia strains from camel and horse "
             "feces in alleviating obesity and metabolic dysregulation.",
    "authorString": "Dai J, Li Z, Zheng C, Li Y, Li X, Ni W, Hu S.",
    "pubYear": "2026", "pubTypeList": {"pubType": ["Journal Article"]},
    "journalInfo": {"journal": {"title": "World journal of microbiology & biotechnology"}},
    "abstractText": "Accumulating evidence points to <i>Akkermansia muciniphila</i> as a promising candidate.",
    "bookOrReportDetails": None,
}
PREPRINT = {
    "id": "PPR1381558", "source": "PPR", "pmid": None, "pmcid": None,
    "doi": "10.64898/2026.11.26.769534",
    "title": "Pasteurized Akkermansia muciniphila does not prevent carcinogenesis in L2-IL1B mouse model of "
             "Gastroesophageal Adenocarcinoma",
    "authorString": "Proano-Vasco A, Sieroslawski IM, Borgmann M.",
    "pubYear": "2026", "pubTypeList": {"pubType": ["Preprint"]}, "journalInfo": None,
    "abstractText": "In the L2-IL1B mouse model of gastroesophageal adenocarcinoma (GEAC), we previously showed.",
    "bookOrReportDetails": {"publisher": "bioRxiv", "yearOfPublication": 2026},
}
RESPONSE = {"hitCount": 2, "resultList": {"result": [ARTICLE, PREPRINT]}}
ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ("OMICSBASE_LITERATURE", "OMICSBASE_LITERATURE_URL", "OMICSBASE_USER_AGENT")


class LiteratureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-literature-test-")
        self.calls = []

        def fetch(url):
            self.calls.append(url)
            return RESPONSE

        self.patches = [
            patch.object(server, "PROJECTS_DIR", self.temp.name),
            patch.object(server, "INTERNAL_SECRET", "test-secret"),
            # The project-route middleware reads the secret from the environment.
            patch.dict(os.environ, {"OMICSBASE_ENGINE_SECRET": "test-secret"}),
            patch.object(literature, "_fetch", side_effect=fetch),
            patch.object(literature, "RETRY_DELAY_SECONDS", 0),
        ]
        for item in self.patches:
            item.start()
        self.note = Path(self.temp.name) / "note-1"
        self.log = self.note / ".omicsbase" / literature.LOG_NAME

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def search(self, query="Akkermansia obesity", **kwargs):
        return asyncio.run(server.search_literature(query, **kwargs))

    def test_records_are_read_as_papers(self):
        article, preprint = literature.search_europepmc("Akkermansia", 5)
        self.assertEqual(article["authors"], "Dai J, Li Z, Zheng C et al.")
        self.assertEqual(article["journal"], "World journal of microbiology & biotechnology")
        self.assertEqual(article["pmid"], "42993212")
        self.assertEqual(article["url"], "https://doi.org/10.1007/s11274-026-05386-y")
        self.assertNotIn("<i>", article["abstract"])
        self.assertFalse(article["preprint"])
        self.assertTrue(preprint["preprint"])
        self.assertEqual(preprint["journal"], "bioRxiv")
        self.assertIn("pageSize=5", self.calls[0])

    def test_tool_lists_the_papers_with_their_identifiers(self):
        text = self.search()
        self.assertIn("DOI: 10.1007/s11274-026-05386-y", text)
        self.assertIn("PMID: 42993212", text)
        self.assertIn("(preprint, not peer reviewed)", text)
        self.assertIn("Cite only these", text)

    def test_tool_logs_for_its_note_only_and_reuses_the_search(self):
        self.search()
        self.search(thread_id="../outside")
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])
        self.search(thread_id="note-1")
        self.search("  akkermansia   OBESITY ", thread_id="note-1")
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        self.assertEqual(len(self.calls), 3)

    def test_a_failed_search_says_so_and_logs_nothing(self):
        with patch.object(literature, "_fetch", side_effect=TimeoutError("timed out")):
            text = self.search(thread_id="note-1")
        self.assertIn("do not cite papers from memory", text)
        self.assertFalse(self.log.exists())

    def test_a_timeout_or_server_error_is_tried_once_more(self):
        busy = urllib.error.HTTPError("https://www.ebi.ac.uk", 503, "Service Unavailable", {}, None)
        for first in (TimeoutError("timed out"), busy, urllib.error.URLError("reset")):
            with patch.object(literature, "_fetch", side_effect=[first, RESPONSE]) as fetch:
                self.assertEqual(len(literature.search_europepmc("Akkermansia", 5)), 2)
                self.assertEqual(fetch.call_count, 2)

    def test_a_client_error_is_not_retried(self):
        bad = urllib.error.HTTPError("https://www.ebi.ac.uk", 400, "Bad Request", {}, None)
        with patch.object(literature, "_fetch", side_effect=bad) as fetch:
            with self.assertRaises(urllib.error.HTTPError):
                literature.search_europepmc("Akkermansia", 5)
            self.assertEqual(fetch.call_count, 1)

    def test_two_failures_say_the_search_is_unavailable(self):
        with patch.object(literature, "_fetch", side_effect=TimeoutError("timed out")) as fetch:
            self.assertIn("unavailable right now", self.search(thread_id="note-1"))
            self.assertEqual(fetch.call_count, 2)
        self.assertFalse(self.log.exists())

    def test_no_results_tells_the_agent_not_to_cite_from_memory(self):
        with patch.object(literature, "_fetch", return_value={"resultList": {"result": []}}):
            self.assertIn("do not cite papers from memory", self.search(thread_id="note-1"))

    def test_citations_from_the_search_are_matched_and_others_are_not(self):
        self.search(thread_id="note-1")
        reply = ("Dai et al. (https://doi.org/10.1007/S11274-026-05386-Y). agree; see also PMID: 42993212 and "
                 "the preprint (doi:10.64898/2026.11.26.769534). An altered one: 10.1007/s11274-026-05386-z, "
                 "an invented one: 10.1016/S0140-6736(20)30183-5, and PMC1234567.")
        result = literature.check_citations(self.note, reply)
        self.assertEqual([p["doi"] for p in result["matched"]],
                         ["10.1007/s11274-026-05386-y", "10.64898/2026.11.26.769534"])
        self.assertNotIn("abstract", result["matched"][0])
        self.assertEqual(result["unmatched"], [
            {"kind": "doi", "value": "10.1007/s11274-026-05386-z"},
            {"kind": "doi", "value": "10.1016/s0140-6736(20)30183-5"},
            {"kind": "pmcid", "value": "PMC1234567"},
        ])

    def test_a_note_without_searches_matches_nothing(self):
        result = literature.check_citations(self.note, "See 10.1007/s11274-026-05386-y.")
        self.assertEqual(result, {"matched": [], "unmatched": [{"kind": "doi", "value": "10.1007/s11274-026-05386-y"}]})

    def test_the_citation_check_is_for_omicsbase_only(self):
        self.search(thread_id="note-1")
        client = TestClient(server.app)
        body = {"text": "PMID 42993212"}
        self.assertEqual(client.post("/api/projects/note-1/citations", json=body).status_code, 401)
        headers = {"X-Internal-Secret": "test-secret"}
        self.assertEqual(client.post("/api/projects/bad.id/citations", json=body, headers=headers).status_code, 400)
        res = client.post("/api/projects/note-1/citations", json=body, headers=headers)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["matched"][0]["pmid"], "42993212")


class LiteratureSettingsTests(unittest.TestCase):
    """The settings are read when the engine starts, so each case starts a new Python."""

    def start(self, code, **settings):
        env = {name: value for name, value in os.environ.items() if name not in SETTINGS}
        with tempfile.TemporaryDirectory(prefix="ob-literature-settings-") as projects:
            env.update(PROJECTS_DIR=projects, OMICSBASE_ADDONS_DISABLED="1", **settings)
            proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,
                                  text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout.splitlines()[-1])

    def server_tools(self, **settings):
        code = ("import asyncio, json; from engine import server; "
                "print(json.dumps([[t.name for t in asyncio.run(server.mcp.list_tools())], server.mcp.instructions]))")
        return self.start(code, **settings)

    def test_europe_pmc_address_and_user_agent_can_be_set(self):
        code = ("import json; from engine import literature; "
                "print(json.dumps([literature.EUROPE_PMC_SEARCH, literature.USER_AGENT]))")
        self.assertEqual(self.start(code), ["https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                                            "OmicsBase literature search (https://omicsbase.utu.fi)"])
        self.assertEqual(
            self.start(code, OMICSBASE_LITERATURE_URL="https://pmc.example.org/rest",
                       OMICSBASE_USER_AGENT="Example notes (https://notes.example.org)"),
            ["https://pmc.example.org/rest/search", "Example notes (https://notes.example.org)"])

    def test_literature_off_drops_the_tool_and_its_instructions(self):
        tools, instructions = self.server_tools()
        self.assertIn("search_literature", tools)
        self.assertEqual(instructions, server.NOTE_INSTRUCTIONS + "\n\n" + server.LITERATURE_INSTRUCTIONS)
        tools, instructions = self.server_tools(OMICSBASE_LITERATURE="off")
        self.assertNotIn("search_literature", tools)
        self.assertIn("execute_r_cell", tools)
        self.assertEqual(instructions, server.NOTE_INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()
