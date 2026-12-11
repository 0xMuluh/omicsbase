"""An organisation's own sources in the book search: document folders converted to Markdown
and added to an existing index, which keeps its books (scripts/setup_knowledge.py)."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from engine.knowledge.indexer import build_index
from engine.knowledge.search import search_bioc_knowledge
from scripts.setup_knowledge import add, check_url, indexed_books, load_extra_sources, pandoc_command

BOOK = {"slug": "demo-book", "title": "Demo book"}


class OwnSourcesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-own-sources-")
        self.root = Path(self.temp.name)
        books = self.root / "books" / BOOK["slug"]
        books.mkdir(parents=True)
        (books / "intro.qmd").write_text("# Alpha diversity\n\nShannon index of each sample.\n")
        self.base = self.root / "base.db"
        build_index(self.root / "books", self.base, strict=True, books=[BOOK], exports={})
        self.docs = self.root / "sops"
        self.docs.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def sources(self, books):
        path = self.root / "own-sources.json"
        path.write_text(json.dumps({"books": books}))
        return path

    def test_documents_are_added_and_the_books_stay(self):
        (self.docs / "plate-layout.md").write_text("# Plate layout\n\nNegative controls go in column twelve.\n")
        (self.docs / "nested").mkdir()
        word_source = self.root / "extraction.md"
        word_source.write_text("# DNA extraction\n\n## Bead beating\n\nBeat the zirconium beads for ninety seconds.\n")
        subprocess.run([*pandoc_command(), str(word_source), "-o", str(self.docs / "nested" / "extraction.docx")], check=True)
        (self.docs / ".hidden.md").write_text("# Hidden\n\nNot indexed.\n")
        books = load_extra_sources(self.sources([{"slug": "core-sops", "title": "Core facility SOPs", "path": "sops"}]), [BOOK])
        out = self.root / "out" / "knowledge.db"
        stats = add(books, self.base, self.root / "cache", out)
        self.assertGreater(stats["core-sops"], 0)
        hits = search_bioc_knowledge("zirconium beads", book="core-sops", db_path=out)
        self.assertEqual(hits["matches"][0]["heading"], "DNA extraction > Bead beating")
        self.assertEqual(search_bioc_knowledge("column twelve controls", db_path=out)["count"] > 0, True)
        self.assertEqual(search_bioc_knowledge("Hidden", book="core-sops", db_path=out)["count"], 0)
        self.assertGreater(search_bioc_knowledge("Shannon", book=BOOK["slug"], db_path=out)["count"], 0)
        with sqlite3.connect(out) as conn:
            record = json.loads(conn.execute("SELECT metadata_json FROM knowledge_sources WHERE book_slug = 'core-sops'").fetchone()[0])
        self.assertEqual(len(record["content_sha256"]), 64)
        # Added again after a change: the old version is replaced, not kept beside it. The
        # books already in the index are read from it, without the organisation's own.
        self.assertEqual(indexed_books(out), [{"slug": BOOK["slug"]}])
        (self.docs / "plate-layout.md").write_text("# Plate layout\n\nBlanks go in row H.\n")
        books = load_extra_sources(self.sources([{"slug": "core-sops", "title": "Core facility SOPs", "path": "sops"}]), indexed_books(out))
        add(books, out, self.root / "cache", out)
        self.assertEqual(search_bioc_knowledge("column twelve controls", db_path=out)["count"], 0)
        self.assertGreater(search_bioc_knowledge("blanks row", book="core-sops", db_path=out)["count"], 0)

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("quarto"), "needs pdftotext and Quarto's typst")
    def test_a_pdf_becomes_one_section_per_page(self):
        typ = self.root / "sop.typ"
        typ.write_text("Thaw the reagents on ice.\n#pagebreak()\nCentrifuge at four thousand g.\n")
        made = subprocess.run(["quarto", "typst", "compile", str(typ), str(self.docs / "sop.pdf")], capture_output=True)
        if made.returncode:
            self.skipTest(f"Quarto could not make the test PDF: {made.stderr.decode()[-200:]}")
        books = load_extra_sources(self.sources([{"slug": "pdf-sops", "title": "PDF SOPs", "path": "sops"}]), [BOOK])
        out = self.root / "pdf.db"
        add(books, self.base, self.root / "cache", out)
        hit = search_bioc_knowledge("centrifuge thousand", book="pdf-sops", db_path=out)["matches"][0]
        self.assertEqual(hit["heading"], "sop > Page 2")

    def test_source_lists_are_checked(self):
        cases = [
            [{"slug": BOOK["slug"], "title": "Same slug", "path": "sops"}],
            [{"slug": "Bad Slug", "title": "x", "path": "sops"}],
            [{"slug": "both", "title": "x", "path": "sops", "repository": "https://example.org/r.git", "commit": "a" * 40}],
            [{"slug": "no-commit", "title": "x", "repository": "https://example.org/r.git"}],
        ]
        for books in cases:
            with self.assertRaises(ValueError):
                load_extra_sources(self.sources(books), [BOOK])
        resolved = load_extra_sources(self.sources([{"slug": "ok", "title": "x", "path": "sops"}]), [BOOK])
        self.assertEqual(resolved[0]["path"], str(self.docs.resolve()))

    def test_credentials_in_a_repository_address_are_refused(self):
        with self.assertRaises(ValueError):
            check_url("https://x-access-token:secret@github.com/org/methods.git")
        check_url("https://github.com/org/methods.git")
        check_url("git@github.com:org/methods.git")

    def test_the_engine_reads_the_index_named_in_knowledge_db(self):
        code = "from engine.knowledge.search import DEFAULT_DB_PATH; print(DEFAULT_DB_PATH)"
        env = dict(os.environ, KNOWLEDGE_DB="/app/custom-knowledge/knowledge.db")
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "/app/custom-knowledge/knowledge.db")


if __name__ == "__main__":
    unittest.main()
