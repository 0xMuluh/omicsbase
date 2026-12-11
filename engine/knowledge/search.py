"""Query service for the embedded Bioconductor knowledge index."""

from __future__ import annotations

import os
import json
from urllib.parse import quote
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

# KNOWLEDGE_DB: an index with an organisation's own sources added (scripts/setup_knowledge.py
# --add-to), used instead of the one in the image.
DEFAULT_DB_PATH = Path(os.environ.get("KNOWLEDGE_DB") or Path(__file__).resolve().parent / "knowledge.db")

ENGLISH_STOPWORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are",
    "as", "at", "be", "because", "been", "before", "being", "below", "between", "both", "but",
    "by", "can", "did", "do", "does", "doing", "don", "down", "during", "each", "few", "for",
    "from", "further", "had", "has", "have", "having", "he", "her", "here", "hers", "herself",
    "him", "himself", "his", "how", "i", "if", "in", "into", "is", "it", "its", "itself",
    "just", "me", "more", "most", "my", "myself", "no", "nor", "not", "now", "of", "off", "on",
    "once", "only", "or", "other", "our", "ours", "ourselves", "out", "over", "own", "s", "same",
    "she", "should", "so", "some", "such", "t", "than", "that", "the", "their", "theirs", "them",
    "themselves", "then", "there", "these", "they", "this", "those", "through", "to", "too",
    "under", "until", "up", "very", "was", "we", "were", "what", "when", "where", "which",
    "while", "who", "whom", "why", "will", "with", "you", "your", "yours", "yourself",
}

def _sanitize_fts5_query(query: str) -> str:
    """Sanitize user query for SQLite FTS5 syntax, dropping common English stopwords."""
    terms = re.findall(r'[\w-]+', query)
    if not terms:
        return ""
    # Filter stopwords while keeping code identifiers and domain terms
    filtered = [t for t in terms if t.lower() not in ENGLISH_STOPWORDS]
    target_terms = filtered if filtered else terms
    return " OR ".join(f'"{term}"' for term in target_terms)

def search_bioc_knowledge(
    query: str,
    book: Optional[str] = None,
    limit: int = 4,
    db_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Search the pinned Bioconductor QMD knowledge index.
    Returns ranked sections with prose and canonical R code snippets.
    """
    db_file = Path(db_path or DEFAULT_DB_PATH).resolve()
    if not db_file.exists():
        return {
            "status": "error",
            "error": f"Knowledge index not found at {db_file}",
            "matches": [],
            "markdown": "Bioconductor knowledge index is not available."
        }

    sanitized = _sanitize_fts5_query(query)
    if not sanitized:
        return {
            "status": "error",
            "error": "Query contains no searchable words.",
            "matches": [],
            "markdown": "No valid search terms provided."
        }

    limit = max(1, min(limit, 8))
    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()

    try:
        if book and book.strip():
            slug_filter = book.strip().lower()
            cur.execute(
                """
                SELECT book_slug, book_title, chapter_title, heading_path,
                       chunk_type, prose, code, content, source_file, bm25(bioc_knowledge) as rank
                FROM bioc_knowledge
                WHERE bioc_knowledge MATCH ? AND (book_slug = ? OR book_slug = ?)
                ORDER BY rank
                LIMIT ?;
                """,
                (sanitized, slug_filter, f"pkg:{slug_filter}", limit),
            )
        else:
            cur.execute(
                """
                SELECT book_slug, book_title, chapter_title, heading_path,
                       chunk_type, prose, code, content, source_file, bm25(bioc_knowledge) as rank
                FROM bioc_knowledge
                WHERE bioc_knowledge MATCH ?
                ORDER BY rank
                LIMIT ?;
                """,
                (sanitized, limit),
            )

        rows = cur.fetchall()
    except sqlite3.OperationalError as e:
        conn.close()
        return {
            "status": "error",
            "error": f"FTS5 Query failed: {e}",
            "matches": [],
            "markdown": f"Search query failed: {e}"
        }

    source_metadata = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_sources'").fetchone():
        source_metadata = {slug: json.loads(data) for slug, data in conn.execute('SELECT book_slug, metadata_json FROM knowledge_sources')}
    # Web address and heading id per section; absent in an index built before they were kept.
    section_links = {}
    if rows and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sections'").fetchone():
        for row in rows:
            key = (row[0], row[8], row[3])
            if key not in section_links:
                section_links[key] = conn.execute(
                    "SELECT anchor, url FROM sections WHERE book_slug = ? AND source_file = ? AND heading_path = ?",
                    key,
                ).fetchone()
    conn.close()

    matches = []
    md_sections = []

    for row in rows:
        book_slug, book_title, chapter_title, heading_path, chunk_type, prose, code, content, source_file, rank = row
        match = {
            "book": book_slug,
            "book_title": book_title,
            "chapter": chapter_title,
            "heading": heading_path,
            "type": chunk_type,
            "prose": prose,
            "code": code,
            "source_file": source_file,
            "score": round(abs(rank), 3),
        }
        link = section_links.get((book_slug, source_file, heading_path))
        if link:
            match['anchor'], match['url'] = link
        provenance = source_metadata.get(book_slug)
        if provenance:
            if book_slug.startswith('pkg:'):
                # Help pages and vignettes come from the installed package, not from a repository
                # tree; link the package's own page (its DESCRIPTION URL, else Bioconductor's).
                match['source_url'] = provenance.get('repository') or ''
            elif provenance.get('repository') and provenance.get('commit'):
                match['source_url'] = f"{provenance['repository']}/blob/{provenance['commit']}/{quote(source_file)}"
            else:
                # An organisation's own document folder: no repository to link.
                match['source_url'] = ''
            match['source_commit'] = provenance.get('commit') or provenance.get('content_sha256', '')
            match['attribution'] = provenance.get('attribution', '')
            match['license_statements'] = provenance.get('license_statements', [])
        matches.append(match)

        # Build clean markdown excerpt for the LLM
        sec = f"### [{book_title}] {chapter_title} - {heading_path}\n"
        if provenance:
            if match['source_url']:
                sec += f"*Source: [{book_slug}/{source_file}]({match['source_url']})*\n"
            else:
                sec += f"*Source: `{book_slug}/{source_file}`*\n"
            if match.get('url') and match['url'] != match['source_url']:
                sec += f"*Book page: {match['url']}*\n"
            if match['attribution']:
                sec += f"*Attribution: {match['attribution']}*\n"
            terms = '; '.join(item['statement'] for item in match['license_statements'])
            if terms:
                sec += f"*Source license statements: {terms}*\n"
            sec += "\n"
        else:
            sec += f"*Source: `{book_slug}/{source_file}`*\n\n"
        if prose:
            sec += f"{prose.strip()}\n\n"
        if code:
            sec += f"```r\n{code.strip()}\n```\n"
        md_sections.append(sec)

    summary_md = f"Found {len(matches)} relevant Bioconductor references for '{query}':\n\n" + "\n---\n\n".join(md_sections) if matches else f"No relevant Bioconductor references found for '{query}'."

    return {
        "status": "success",
        "count": len(matches),
        "matches": matches,
        "markdown": summary_md,
    }

if __name__ == "__main__":
    test_query = "quality control cell filtering"
    res = search_bioc_knowledge(test_query, limit=2)
    print(f"Query: {test_query}")
    print(f"Results count: {res['count']}")
    print(res["markdown"][:600] + "...")
