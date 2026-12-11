#!/usr/bin/env python3
"""Fetch pinned public book sources and atomically install the search index.

Downloads source; never renders books or executes their R/Python chunks.
The books retain their own licenses, documented in knowledge/ATTRIBUTION.md.

An organisation's own sources (--extra-sources) are indexed beside the books, or added to an
existing index (--add-to): private Git repositories, fetched with this machine's own Git
credentials, and folders of documents (Quarto, R Markdown, Markdown, Word, OpenDocument,
HTML, PDF), converted to Markdown first.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def git(repo, *args):
    result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f'Git failed for {repo.name}: {result.stderr.strip()}')
    return result.stdout.strip()


# Converted to Markdown before indexing: with pandoc, or one section per page for PDF.
PANDOC_SUFFIXES = {'.docx': 'docx', '.odt': 'odt', '.html': 'html', '.htm': 'html', '.rtf': 'rtf', '.epub': 'epub'}
TEXT_SUFFIXES = {'.qmd', '.rmd', '.md'}


def check_url(url):
    """Refuse an address with a user name or token in it: it would be kept in the index and its
    links. Private repositories are fetched with Git's own credentials (SSH key, credential helper)."""
    if url and '://' in url and (urlsplit(url).username or urlsplit(url).password):
        raise ValueError(f'Remove the credentials from {urlsplit(url).hostname} in the source list; '
                         'Git uses this machine\'s SSH key or credential helper instead.')


def pandoc_command():
    if shutil.which('pandoc'):
        return ['pandoc']
    if shutil.which('quarto'):
        return ['quarto', 'pandoc']
    raise RuntimeError('Converting Word, OpenDocument or HTML needs pandoc (or Quarto, which includes it).')


def pdf_to_markdown(path, title):
    """One section per page, so a long PDF is not one block."""
    if not shutil.which('pdftotext'):
        raise RuntimeError('Converting PDF needs pdftotext (poppler-utils).')
    result = subprocess.run(['pdftotext', '-enc', 'UTF-8', str(path), '-'], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f'pdftotext failed for {path.name}: {result.stderr.strip()}')
    pages = [page.strip() for page in result.stdout.split('\f')]
    sections = [f'## Page {n}\n\n{text}' for n, text in enumerate(pages, start=1) if text]
    return f'# {title}\n\n' + '\n\n'.join(sections) + '\n'


def document_files(folder):
    """The files of a document folder that can be indexed, sorted."""
    return sorted(f for f in folder.rglob('*')
                  if f.is_file() and not any(part.startswith('.') for part in f.relative_to(folder).parts)
                  and f.suffix.lower() in TEXT_SUFFIXES | set(PANDOC_SUFFIXES) | {'.pdf'})


def import_documents(book, sources):
    """A folder of documents, converted to Markdown under sources/<slug>/<content hash>."""
    folder = Path(book['path']).resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f'Document folder not found: {folder}')
    files = document_files(folder)
    if not files:
        raise RuntimeError(f'No documents to index in {folder}')
    digest = hashlib.sha256()
    for f in files:
        digest.update(str(f.relative_to(folder)).encode() + b'\0' + f.read_bytes())
    book['content_sha256'] = digest.hexdigest()
    parent = sources / book['slug']
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / book['content_sha256'][:16]
    if target.exists():
        return book['slug'], target
    stage = Path(tempfile.mkdtemp(prefix='convert-', dir=parent))
    try:
        for f in files:
            relative = f.relative_to(folder)
            suffix = f.suffix.lower()
            # The indexer reads Quarto and R Markdown files; Markdown is valid Quarto, and the
            # original name stays in front, so sop.md and sop.docx do not collide.
            indexed_as_is = f.name.endswith(('.qmd', '.Qmd', '.Rmd'))
            out = stage / (relative if indexed_as_is else relative.with_name(relative.name + '.qmd'))
            out.parent.mkdir(parents=True, exist_ok=True)
            if suffix in TEXT_SUFFIXES:
                shutil.copyfile(f, out)
            elif suffix == '.pdf':
                out.write_text(pdf_to_markdown(f, f.stem), encoding='utf-8')
            else:
                result = subprocess.run(
                    [*pandoc_command(), '--from', PANDOC_SUFFIXES[suffix], '--to', 'gfm', '--wrap', 'none',
                     str(f), '--output', str(out)], capture_output=True, text=True)
                if result.returncode:
                    raise RuntimeError(f'pandoc failed for {relative}: {result.stderr.strip()}')
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    print(f'Converted {book["slug"]}: {len(files)} documents', flush=True)
    return book['slug'], target


def fetch(book, sources):
    if book.get('path'):
        return import_documents(book, sources)
    check_url(book.get('repository'))
    check_url(book.get('fetch_repository'))
    parent = sources / book['slug']
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / book['commit']
    if target.exists():
        if git(target, 'rev-parse', 'HEAD') != book['commit'] or git(target, 'status', '--porcelain', '--untracked-files=all'):
            raise RuntimeError(f'Cached source differs from its pin: {target}')
        # Detect sparse/deleted source checkouts rather than accepting incomplete content.
        if any(line.startswith(('S ', 's ')) for line in git(target, 'ls-files', '-v').splitlines()):
            raise RuntimeError(f'Sparse source checkout is unsupported: {target}')
        return book['slug'], target
    stage = Path(tempfile.mkdtemp(prefix='download-', dir=parent))
    try:
        git(stage, 'init', '-q')
        git(stage, 'fetch', '--depth=1', '--no-tags', book.get('fetch_repository') or book['repository'], book['commit'])
        git(stage, 'checkout', '--detach', 'FETCH_HEAD')
        if git(stage, 'rev-parse', 'HEAD') != book['commit']:
            raise RuntimeError(f'Commit verification failed: {book["slug"]}')
        # Nested submodules are not silently treated as downloaded book sources.
        if any(line.startswith('160000 ') for line in git(stage, 'ls-files', '--stage').splitlines()):
            raise RuntimeError(f'Source has submodules requiring explicit pins: {book["slug"]}')
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    print(f'Fetched {book["slug"]} at {book["commit"][:12]}', flush=True)
    return book['slug'], target


def book_branch(book, manifest):
    """The branch a book follows; 'release' stands for the manifest's release_branch."""
    branch = book.get('branch')
    return manifest.get('release_branch') if branch == 'release' else branch


def update_pins(manifest, resolve=None):
    """Move each book's pin to the head of its branch. Asks the remotes for the commit ids only;
    the sources are fetched by the next ordinary run. Returns {slug: (old, new)} for moved pins."""
    def ls_remote(repository, branch):
        result = subprocess.run(['git', 'ls-remote', repository, f'refs/heads/{branch}'], capture_output=True, text=True)
        if result.returncode or not result.stdout.strip():
            raise RuntimeError(f'Cannot read branch {branch} of {repository}: {result.stderr.strip()}')
        return result.stdout.split()[0]

    resolve = resolve or ls_remote
    moved = {}
    for index, book in enumerate(manifest['books']):
        branch = book_branch(book, manifest)
        if not branch:
            continue
        old = book['commit']
        new = resolve(book.get('fetch_repository') or book['repository'], branch)
        if new != old:
            # The license statement links carry the commit too.
            manifest['books'][index] = json.loads(json.dumps(book).replace(old, new))
            moved[book['slug']] = (old, new)
    return moved


def description_version(path):
    """The Version field of a source's DESCRIPTION file, if it has one."""
    try:
        for line in (Path(path) / 'DESCRIPTION').read_text(errors='ignore').splitlines():
            if line.startswith('Version:'):
                return line.split(':', 1)[1].strip()
    except OSError:
        pass
    return None


def install(manifest, cache, output, check_anchors=False):
    from engine.knowledge.indexer import build_index
    from engine.knowledge.search import search_bioc_knowledge

    output.parent.mkdir(parents=True, exist_ok=True)
    sources = cache / 'sources'
    sources.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as executor:
        downloaded = dict(executor.map(lambda book: fetch(book, sources), manifest['books']))
    # The original indexer expects <root>/<slug>; only this temporary layout uses links.
    with tempfile.TemporaryDirectory(prefix='index-', dir=cache) as directory:
        layout = Path(directory)
        for slug, path in downloaded.items():
            (layout / slug).symlink_to(path.resolve(), target_is_directory=True)
        handle, temporary = tempfile.mkstemp(prefix='.knowledge-', suffix='.db', dir=output.parent)
        os.close(handle)
        temporary = Path(temporary)
        try:
            stats = build_index(layout, temporary, strict=True, books=manifest['books'])
            expected = {book['slug'] for book in manifest['books']}
            if set(stats) != expected or any(count <= 0 for count in stats.values()):
                raise RuntimeError(f'Incomplete knowledge coverage: {stats}')
            with sqlite3.connect(temporary) as conn:
                if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('SQLite integrity check failed')
                conn.execute('CREATE TABLE knowledge_sources (book_slug TEXT PRIMARY KEY, metadata_json TEXT NOT NULL)')
                for book in manifest['books']:
                    version = book.get('version') or description_version(downloaded[book['slug']])
                    record = dict(source_record(book), version=version) if version else source_record(book)
                    conn.execute('INSERT INTO knowledge_sources VALUES (?, ?)', (book['slug'], json.dumps(record, sort_keys=True)))
                conn.execute('CREATE TABLE knowledge_build (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
                conn.execute('INSERT INTO knowledge_build VALUES (?, ?)', ('manifest_sha256', hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()))
            if check_anchors:
                from engine.knowledge.book_urls import check_anchors as check
                print(f'Checked section links against the live pages: {check(temporary, manifest["books"])}', flush=True)
            result = search_bioc_knowledge('analysis', db_path=temporary)
            if result['status'] != 'success' or result['count'] == 0:
                raise RuntimeError('Search smoke test failed')
            os.chmod(temporary, 0o644)
            os.replace(temporary, output)
        finally:
            if temporary.exists():
                temporary.unlink()
    print(f'Installed {sum(stats.values())} chunks from {len(stats)} books at {output}', flush=True)
    return stats


def source_record(book):
    """What the index keeps about a source: a document folder by its name, not its full path."""
    return dict(book, path=Path(book['path']).name) if book.get('path') else book


def load_extra_sources(path, shipped):
    """An organisation's own sources: {"books": [...]}, each with a slug and title, and either a
    Git repository and commit or a document folder (`path`, relative to the file)."""
    books = json.loads(Path(path).read_text())['books']
    taken = {book['slug'] for book in shipped}
    for book in books:
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', str(book.get('slug', ''))) or not book.get('title'):
            raise ValueError(f'Each source needs a title and a slug of lowercase letters, digits and hyphens: {book.get("slug")!r}')
        if book['slug'] in taken:
            raise ValueError(f'Source slug {book["slug"]!r} is already used')
        taken.add(book['slug'])
        book['own'] = True
        if bool(book.get('path')) == bool(book.get('repository') or book.get('fetch_repository')):
            raise ValueError(f'Source {book["slug"]!r} needs either a path or a repository')
        if book.get('path'):
            book['path'] = str((Path(path).parent / book['path']).resolve())
        elif not book.get('commit'):
            raise ValueError(f'Source {book["slug"]!r} needs the commit to index')
    return books


def indexed_books(index):
    """The books already in an index, without the organisation's own sources added to it."""
    with sqlite3.connect(f'file:{index}?mode=ro', uri=True) as conn:
        slugs = {row[0] for row in conn.execute('SELECT DISTINCT book_slug FROM bioc_knowledge')}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'knowledge_sources'").fetchone():
            slugs -= {slug for slug, record in conn.execute('SELECT book_slug, metadata_json FROM knowledge_sources')
                      if json.loads(record).get('own')}
    return [{'slug': slug} for slug in sorted(slugs)]


def add(books, base, cache, output):
    """Copy the index at `base` with `books` added (their earlier versions replaced), keeping
    the books and package help already in it, and install it at `output`."""
    from engine.knowledge.indexer import add_to_index
    from engine.knowledge.search import search_bioc_knowledge

    sources = cache / 'sources'
    sources.mkdir(parents=True, exist_ok=True)
    downloaded = dict(fetch(book, sources) for book in books)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='index-', dir=cache) as directory:
        layout = Path(directory)
        for slug, path in downloaded.items():
            (layout / slug).symlink_to(path.resolve(), target_is_directory=True)
        handle, temporary = tempfile.mkstemp(prefix='.knowledge-', suffix='.db', dir=output.parent)
        os.close(handle)
        temporary = Path(temporary)
        try:
            shutil.copyfile(base, temporary)
            stats = add_to_index(layout, temporary, books)
            empty = [slug for slug, count in stats.items() if count <= 0]
            if empty:
                raise RuntimeError(f'Nothing indexed from: {", ".join(empty)}')
            with sqlite3.connect(temporary) as conn:
                conn.execute('CREATE TABLE IF NOT EXISTS knowledge_sources (book_slug TEXT PRIMARY KEY, metadata_json TEXT NOT NULL)')
                for book in books:
                    conn.execute('INSERT OR REPLACE INTO knowledge_sources VALUES (?, ?)', (book['slug'], json.dumps(source_record(book), sort_keys=True)))
                if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('SQLite integrity check failed')
            with sqlite3.connect(temporary) as conn:
                words = {slug: next(iter(re.findall(r'[A-Za-z]{4,}', text)), '') for slug, text in conn.execute(
                    'SELECT book_slug, content FROM bioc_knowledge WHERE book_slug IN (%s) GROUP BY book_slug'
                    % ','.join('?' * len(books)), [book['slug'] for book in books])}
            for book in books:
                result = search_bioc_knowledge(words.get(book['slug']) or book['title'], book=book['slug'], db_path=temporary)
                if result['status'] != 'success' or result['count'] == 0:
                    raise RuntimeError(f'Search finds nothing in {book["slug"]}')
            os.chmod(temporary, 0o644)
            os.replace(temporary, output)
        finally:
            if temporary.exists():
                temporary.unlink()
    print(f'Added {sum(stats.values())} chunks from {len(stats)} sources; installed {output}', flush=True)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache-dir', type=Path, default=ROOT / '.knowledge')
    parser.add_argument('--output', type=Path, default=ROOT / 'engine/knowledge/knowledge.db')
    parser.add_argument('--check-anchors', action='store_true',
                        help='Fetch each book page once and keep only section links that exist on it')
    parser.add_argument('--update-pins', action='store_true',
                        help="Move the pins in knowledge/sources.json to each book's branch head, then stop")
    parser.add_argument('--extra-sources', type=Path,
                        help="An organisation's own sources (JSON), indexed beside the books")
    parser.add_argument('--add-to', type=Path, metavar='INDEX',
                        help='Add the --extra-sources to a copy of this index (for example one from '
                             'scripts/fetch_knowledge_db.py) instead of rebuilding the books')
    args = parser.parse_args()
    if args.add_to:
        if not args.extra_sources:
            parser.error('--add-to needs --extra-sources')
        extra = load_extra_sources(args.extra_sources, indexed_books(args.add_to))
        add(extra, args.add_to.resolve(), args.cache_dir.resolve(), args.output.resolve())
        return
    manifest_path = ROOT / 'knowledge/sources.json'
    manifest = json.loads(manifest_path.read_text())
    extra = load_extra_sources(args.extra_sources, manifest['books']) if args.extra_sources else []
    manifest['books'] += extra
    if args.update_pins:
        moved = update_pins(manifest)
        if moved:
            manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
        for slug, (old, new) in moved.items():
            print(f'{slug}: {old[:12]} -> {new[:12]}')
        print(f'{len(moved)} pins moved. Review knowledge/sources.json, then run again without --update-pins.')
        return
    try:
        install(manifest, args.cache_dir.resolve(), args.output.resolve(), check_anchors=args.check_anchors)
    except ImportError as error:
        raise SystemExit('Install knowledge dependencies first: python3 -m pip install -r knowledge/requirements.txt') from error


if __name__ == '__main__':
    main()
