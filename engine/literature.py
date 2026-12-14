"""Literature search for notes (Europe PMC), and the check that a reply cites only papers found.

Each search made for a note is kept in the note's literature log. The log is the cache for
repeated queries and the list a reply's citations are checked against: a DOI, PMID or PMCID in
a reply counts as found only when a search in the same note returned that paper.
"""
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# OMICSBASE_LITERATURE=off leaves the search out of the agent's tools (engine/server.py).
ENABLED = os.environ.get("OMICSBASE_LITERATURE") != "off"
EUROPE_PMC_URL = os.environ.get("OMICSBASE_LITERATURE_URL", "https://www.ebi.ac.uk/europepmc/webservices/rest")
EUROPE_PMC_SEARCH = f"{EUROPE_PMC_URL}/search"
USER_AGENT = os.environ.get("OMICSBASE_USER_AGENT", "OmicsBase literature search (https://omicsbase.utu.fi)")
# Europe PMC sometimes takes 30-45 s to answer, and now and then returns 503; one retry covers both.
TIMEOUT_SECONDS = 60
RETRY_DELAY_SECONDS = 2
DEFAULT_LIMIT = 5
MAX_LIMIT = 10
ABSTRACT_CHARS = 600
LOG_NAME = "literature-lookups.jsonl"
MAX_LOG_RECORDS = 500
MAX_TEXT_CHARS = 200_000

# A DOI runs to the next space or quote; trailing punctuation and unbalanced closing brackets
# belong to the sentence around it, not to the DOI.
_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>]+", re.IGNORECASE)
_PMID = re.compile(
    r"(?:\bPMID\s*:?\s*|pubmed\.ncbi\.nlm\.nih\.gov/|europepmc\.org/(?:abstract|article)/MED/)(\d{4,9})\b",
    re.IGNORECASE,
)
_PMCID = re.compile(r"\bPMC\d{4,9}\b", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def _fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.load(response)


def _fetch_with_retry(url):
    """One more try after a timeout, a lost connection or a server error (5xx); never after 4xx."""
    for attempt in (1, 2):
        try:
            return _fetch(url)
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise
        except (TimeoutError, urllib.error.URLError, ConnectionError):
            if attempt == 2:
                raise
        time.sleep(RETRY_DELAY_SECONDS)


def _text(value):
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub("", value or ""))).strip()


def _paper(record):
    names = [name.strip() for name in (record.get("authorString") or "").rstrip(".").split(",") if name.strip()]
    authors = ", ".join(names[:3]) + (" et al." if len(names) > 3 else "")
    preprint = record.get("source") == "PPR" or any(
        "preprint" in str(kind).lower() for kind in ((record.get("pubTypeList") or {}).get("pubType") or [])
    )
    journal = ((record.get("journalInfo") or {}).get("journal") or {}).get("title") or ""
    if not journal and preprint:
        journal = (record.get("bookOrReportDetails") or {}).get("publisher") or ""
    abstract = _text(record.get("abstractText"))
    if len(abstract) > ABSTRACT_CHARS:
        abstract = abstract[:ABSTRACT_CHARS].rsplit(" ", 1)[0] + " …"
    doi = (record.get("doi") or "").strip().lower()
    url = f"https://doi.org/{doi}" if doi else f"https://europepmc.org/article/{record.get('source')}/{record.get('id')}"
    return {
        "title": _text(record.get("title")).rstrip("."),
        "authors": authors,
        "journal": journal,
        "year": str(record.get("pubYear") or ""),
        "doi": doi,
        "pmid": str(record.get("pmid") or ""),
        "pmcid": str(record.get("pmcid") or "").upper(),
        "url": url,
        "preprint": preprint,
        "abstract": abstract,
    }


def search_europepmc(query, limit=DEFAULT_LIMIT):
    """The most relevant papers and preprints for a query, at most `limit`."""
    params = {"query": query, "format": "json", "resultType": "core", "pageSize": str(limit)}
    data = _fetch_with_retry(f"{EUROPE_PMC_SEARCH}?{urllib.parse.urlencode(params)}")
    return [_paper(record) for record in ((data.get("resultList") or {}).get("result") or [])][:limit]


def log_path(note_dir):
    return Path(note_dir) / ".omicsbase" / LOG_NAME


def _normal(query):
    return " ".join(str(query).lower().split())


def read_log(note_dir):
    """The note's most recent searches; empty when it has none."""
    path = log_path(note_dir)
    if not path.exists():
        return []
    records = []
    with open(path, "r", encoding="utf-8", errors="ignore") as handle:
        for line in handle.readlines()[-MAX_LOG_RECORDS:]:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def cached(note_dir, query, limit):
    """Papers from an earlier identical search in this note, or None."""
    for record in reversed(read_log(note_dir)):
        if record.get("query") == _normal(query) and int(record.get("limit") or 0) >= limit:
            return list(record.get("papers") or [])[:limit]
    return None


def log_search(note_dir, query, limit, papers):
    path = log_path(note_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"query": _normal(query), "limit": limit, "papers": papers}) + "\n")


def to_markdown(query, papers):
    if not papers:
        return (f'No papers found in Europe PMC for "{query}". Say so, and do not cite papers from memory. '
                "A broader query (fewer terms) may find related work.")
    lines = [f'Europe PMC, {len(papers)} papers for "{query}". Cite only these, each with its DOI or PMID: '
             "the papers are recorded with the note and the reply's citations are checked against them. "
             "These are abstracts, not full texts.", ""]
    for number, paper in enumerate(papers, 1):
        label = " (preprint, not peer reviewed)" if paper.get("preprint") else ""
        ids = [f"DOI: {paper['doi']}" if paper.get("doi") else "", f"PMID: {paper['pmid']}" if paper.get("pmid") else ""]
        source = ", ".join(part for part in (paper.get("journal"), paper.get("year")) if part)
        lines.append(f"{number}. **{paper.get('title')}**{label}")
        lines.append(f"   {paper.get('authors')}. {source}. {' | '.join(i for i in ids if i)} | {paper.get('url')}")
        if paper.get("abstract"):
            lines.append(f"   Abstract: {paper['abstract']}")
    return "\n".join(lines)


def unavailable(query, error):
    return (f'The literature search did not answer for "{query}" ({error}). Tell the user it is unavailable '
            "right now, and do not cite papers from memory.")


def _strip_doi(doi):
    doi = doi.rstrip(".,;:")
    for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
        while doi.endswith(closing) and doi.count(closing) > doi.count(opening):
            doi = doi[:-1].rstrip(".,;:")
    return doi.lower()


def identifiers(text):
    """The DOIs, PMIDs and PMCIDs in a text, in order of first appearance."""
    found = [(m.start(), "doi", _strip_doi(m.group(0))) for m in _DOI.finditer(text)]
    found += [(m.start(), "pmid", m.group(1)) for m in _PMID.finditer(text)]
    found += [(m.start(), "pmcid", m.group(0).upper()) for m in _PMCID.finditer(text)]
    seen, ordered = set(), []
    for _, kind, value in sorted(found):
        if (kind, value) not in seen:
            seen.add((kind, value))
            ordered.append((kind, value))
    return ordered


def check_citations(note_dir, text):
    """Split a reply's cited identifiers into papers this note's searches returned and the rest."""
    index = {"doi": {}, "pmid": {}, "pmcid": {}}
    for record in read_log(note_dir):
        for paper in record.get("papers") or []:
            for kind in index:
                if paper.get(kind):
                    index[kind][str(paper[kind]).lower() if kind == "doi" else str(paper[kind])] = paper
    matched, unmatched, seen = [], [], set()
    for kind, value in identifiers(str(text)[:MAX_TEXT_CHARS]):
        paper = index[kind].get(value)
        if paper is None:
            unmatched.append({"kind": kind, "value": value})
            continue
        key = paper.get("doi") or paper.get("pmid") or paper.get("url")
        if key not in seen:
            seen.add(key)
            matched.append({k: v for k, v in paper.items() if k != "abstract"})
    return {"matched": matched, "unmatched": unmatched}
