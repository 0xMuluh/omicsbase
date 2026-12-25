"""Files in a note's folder, opened without following links.

A cell is confined to its note's folder, but the engine is not, and a cell can put a link in
place of any file or folder there, at any moment. So nothing here checks a path and then opens
it: each step opens the next name from the folder already open, and refuses a link. Only
regular files are opened, since a named pipe would keep the engine waiting.

R may use links inside its note. The engine does not read, list or serve what they lead to.

Hard links need no care. A confined session can make one only to a file it may change anyway
(Landlock), and an unconfined one can read all that the engine can.

`note` is the note's folder, which a cell cannot replace. `rel` is a path in it, with "/"
between the names. Whatever goes wrong is an OSError.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import stat
import uuid
from typing import BinaryIO, Callable, Iterator

_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
# Without O_NONBLOCK, opening a named pipe waits for a program at its other end.
_FILE = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL
# A cell can make a file of any size. The files read whole are far smaller than this.
MAX_READ_BYTES = 64 * 1024 * 1024
# The system's own limit for a path. Each folder is opened from the note's, step by step, so
# without a limit a very deep tree would keep the engine busy for minutes.
_MAX_PATH = 4096


def lost(err: OSError) -> bool:
    """Whether the name is gone, or holds something the engine does not open there: a link,
    a pipe, a folder for a file, a file nobody may read."""
    return err.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EISDIR, errno.ENXIO,
                         errno.EINVAL, errno.EACCES, errno.ENAMETOOLONG)


@contextlib.contextmanager
def skip_lost() -> Iterator[None]:
    try:
        yield
    except OSError as err:
        if not lost(err):
            raise


def _names(rel) -> list[str]:
    rel = os.fspath(rel)
    if len(rel) > _MAX_PATH:
        raise OSError(errno.ENAMETOOLONG, os.strerror(errno.ENAMETOOLONG))
    names = rel.split("/")
    if not all(names) or "." in names or ".." in names or any("\0" in name for name in names):
        raise OSError(errno.EINVAL, "Not a path inside the note's folder", rel)
    return names


@contextlib.contextmanager
def folder(note, rel="", make: bool = False) -> Iterator[int]:
    """A descriptor of the folder rel, or of the note's own; with make, missing ones are made."""
    if make:
        os.makedirs(note, exist_ok=True)
    fd = os.open(note, _FOLDER)
    try:
        for name in _names(rel) if rel else ():
            if make:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, dir_fd=fd)
            inner = os.open(name, _FOLDER, dir_fd=fd)
            os.close(fd)
            fd = inner
        yield fd
    finally:
        os.close(fd)


def make_folder(note, rel="") -> None:
    with folder(note, rel, make=True):
        pass


@contextlib.contextmanager
def _place(note, rel, make: bool = False) -> Iterator[tuple[int, str]]:
    """A descriptor of the folder that holds rel, and rel's name in it."""
    *folders, name = _names(rel)
    with folder(note, "/".join(folders), make) as fd:
        yield fd, name


def _open(note, rel, flags: int, mode: str, make: bool = False) -> BinaryIO:
    with _place(note, rel, make) as (folder_fd, name):
        fd = os.open(name, flags | _FILE, 0o666, dir_fd=folder_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "Not a regular file", str(rel))
    return os.fdopen(fd, mode)


def open_file(note, rel) -> BinaryIO:
    """The file rel, open for reading."""
    return _open(note, rel, os.O_RDONLY, "rb")


def open_to_append(note, rel, make: bool = False) -> BinaryIO:
    """The file rel, open for writing at its end, made if missing; also for a lock file."""
    return _open(note, rel, os.O_WRONLY | os.O_CREAT | os.O_APPEND, "ab", make)


def create(note, rel, make: bool = False) -> BinaryIO:
    """A new file rel, open for writing; an error when the name is taken."""
    return _open(note, rel, _NEW_FILE, "wb", make)


@contextlib.contextmanager
def new_file(note, rel, make: bool = False) -> Iterator[BinaryIO]:
    """A new file, open for writing, that gets the name rel once it is written whole. It takes
    the place of whatever has that name, a link included."""
    with _place(note, rel, make) as (fd, name):
        temp = f".{uuid.uuid4().hex}.tmp"
        try:
            with os.fdopen(os.open(temp, _NEW_FILE | _FILE, 0o666, dir_fd=fd), "wb") as handle:
                yield handle
            os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=fd)
            raise


def write_text(note, rel, text: str, make: bool = False) -> None:
    with new_file(note, rel, make) as handle:
        handle.write(text.encode())


def read_text(note, rel) -> str:
    with open_file(note, rel) as handle:
        return handle.read(MAX_READ_BYTES).decode("utf-8", errors="ignore")


def read_json_lines(note, rel) -> list[dict]:
    """The objects in a file that holds one per line. A cell can write there too, so lines that
    hold no object are skipped. An empty list when there is no such file."""
    try:
        lines = read_text(note, rel).split("\n")
    except OSError:
        return []
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def info(note, rel) -> os.stat_result | None:
    """The size, times and so on of the file rel; None when there is no such regular file."""
    try:
        with _place(note, rel) as (fd, name):
            found = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except OSError:
        return None
    return found if stat.S_ISREG(found.st_mode) else None


def remove(note, rel) -> bool:
    """Remove the file rel, or the link in its place; False when it is gone."""
    with skip_lost(), _place(note, rel) as (fd, name):
        os.unlink(name, dir_fd=fd)
        return True
    return False


def _entries(note, rel) -> Iterator[tuple[str, os.stat_result]]:
    """Everything in the folder rel, by name; for a link, the link's own stat."""
    with skip_lost(), folder(note, rel) as fd, os.scandir(fd) as entries:
        for entry in entries:
            with contextlib.suppress(FileNotFoundError):  # removed since it was listed
                yield entry.name, entry.stat(follow_symlinks=False)


def files(note, rel="") -> dict[str, os.stat_result]:
    """The regular files in the folder rel, by name; none when there is no such folder."""
    return {name: found for name, found in _entries(note, rel) if stat.S_ISREG(found.st_mode)}


def walk(note, left_out: Callable[[str], bool] = lambda rel: False,
         start="") -> Iterator[tuple[str, os.stat_result]]:
    """The path and stat of everything below the folder start, a folder before what is in it.
    What left_out names is skipped, a folder with all it holds."""
    pending = [start]
    while pending:
        parent = pending.pop()
        for name, found in _entries(note, parent):
            rel = f"{parent}/{name}" if parent else name
            if left_out(rel):
                continue
            if stat.S_ISDIR(found.st_mode):
                pending.append(rel)
            yield rel, found


def copy_file(note, rel, target) -> None:
    """Copy the file rel to the same place in the folder target, with its times and rights."""
    with open_file(note, rel) as source, new_file(target, rel, make=True) as copied:
        shutil.copyfileobj(source, copied, 1024 * 1024)
        copied.flush()
        found = os.fstat(source.fileno())
        os.fchmod(copied.fileno(), stat.S_IMODE(found.st_mode))
        os.utime(copied.fileno(), ns=(found.st_atime_ns, found.st_mtime_ns))


def copy_folder(note, target, left_out: Callable[[str], bool] = lambda rel: False, start="") -> None:
    """Copy what walk() gives to the same places in the folder target, a link as a link."""
    for rel, found in walk(note, left_out, start):
        with skip_lost():
            if stat.S_ISDIR(found.st_mode):
                make_folder(target, rel)
            elif stat.S_ISLNK(found.st_mode):
                with _place(note, rel) as (fd, name):
                    leads_to = os.readlink(name, dir_fd=fd)
                with _place(target, rel, make=True) as (fd, name), contextlib.suppress(FileExistsError):
                    os.symlink(leads_to, name, dir_fd=fd)
            else:
                copy_file(note, rel, target)
