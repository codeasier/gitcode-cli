"""Install verified Actions archives under a new private POSIX directory."""

from __future__ import annotations

import os
import stat
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO
from unicodedata import normalize

from ..errors import APIError

MAX_FILES = 4096
MAX_EXPANDED = 512 * 1024 * 1024


def _component(name: str) -> str:
    if (
        not name.isprintable()
        or not name
        or name in {".", ".."}
        or name.endswith((" ", "."))
        or name.casefold() == ".git"
        or any(c in name for c in "/\\:")
        or len(name.encode()) > 255
    ):
        raise APIError("Unsafe artifact path component.")
    return name


def _members(archive: BinaryIO) -> list[zipfile.ZipInfo]:
    # Bound the central directory *before* ZipFile allocates one object per record.
    archive.seek(-22, os.SEEK_END)
    end = archive.read(22)
    if end[:4] != b"PK\x05\x06" or end[-2:] != b"\0\0" or int.from_bytes(end[12:16], "little") > 2**20:
        raise APIError("Extraction requires a ZIP with a bounded directory and no archive comment.")
    if archive.tell() >= 42:
        archive.seek(-42, os.SEEK_END)
        if archive.read(4) == b"PK\x06\x07":
            raise APIError("ZIP64 extraction is unavailable.")
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
    for item in entries:
        kind = stat.S_IFMT(item.external_attr >> 16)
        if (
            item.orig_filename != item.filename
            or item.flag_bits & 1
            or item.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
            or kind not in {0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG}
            or (item.is_dir() and item.file_size)
        ):
            raise APIError("Unsupported archive member, link or special file.")
    return entries


def _plan(archives: list[tuple[str, BinaryIO]], separate: bool):
    plan = []
    paths: set[tuple[str, ...]] = set()
    names = set()
    size = 0
    for name, archive in archives:
        prefix = (_component(name),) if separate else ()
        key = normalize("NFC", name).casefold()
        if key in names:
            raise APIError("Artifact directory names collide.")
        names.add(key)
        entries = []
        for item in _members(archive):
            parts = prefix + tuple(_component(p) for p in item.filename.removesuffix("/").split("/"))
            canonical = tuple(normalize("NFC", part).casefold() for part in parts)
            size += item.file_size
            if len(parts) > 32 or len(paths) >= MAX_FILES or size > MAX_EXPANDED or canonical in paths:
                raise APIError("Artifact extraction exceeds limits or has conflicting paths.")
            paths.add(canonical)
            entries.append((item, parts))
        plan.append((archive, entries))
    return plan


@contextmanager
def _directory(parent: int, name: str):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _parent(destination: Path):
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise APIError("Extraction requires POSIX directory descriptors.")
    path = destination.absolute()
    if ".." in path.parts or not destination.name or destination.name in {".", ".."}:
        raise APIError("Choose a new directory without '..' components.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise APIError("Choose a private parent directory you own.")
        yield fd
    finally:
        os.close(fd)


def _write(root: int, parts: tuple[str, ...], source: zipfile.ZipFile, item: zipfile.ZipInfo, created: dict):
    current = os.dup(root)
    try:
        for index, part in enumerate(parts if item.is_dir() else parts[:-1]):
            try:
                os.mkdir(part, 0o700, dir_fd=current)
                created[parts[: index + 1]] = True
                if len(created) > MAX_FILES:
                    raise APIError("Too many extracted files and directories.")
            except FileExistsError:
                if not created.get(parts[: index + 1]):
                    raise APIError("Artifact directory collision.") from None
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            os.close(current)
            current = child
        if item.is_dir():
            return
        with source.open(item) as stream:
            fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=current)
            created[parts] = False
            with os.fdopen(fd, "wb") as output:
                count = 0
                while block := stream.read(65536):
                    count += len(block)
                    if count > item.file_size:
                        raise APIError("Expanded file exceeds its declared size.")
                    output.write(block)
                if count != item.file_size:
                    raise APIError("Incomplete artifact file.")
    finally:
        os.close(current)


def _remove(root: int, parts: tuple[str, ...], directory: bool):
    if len(parts) == 1:
        (os.rmdir if directory else os.unlink)(parts[0], dir_fd=root)
    else:
        with _directory(root, parts[0]) as child:
            _remove(child, parts[1:], directory)


@contextmanager
def extraction_destination(destination: Path):
    """Anchor the parent before network access and refuse to merge with existing files."""
    try:
        with _parent(destination) as parent:
            try:
                os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise APIError("Extraction requires a new output directory.")
            yield parent
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error, OverflowError):
        raise APIError("Cannot safely extract the artifact batch; check the archive and destination.") from None


def extract(parent: int, destination: Path, archives: list[tuple[str, BinaryIO]], *, separate: bool) -> int:
    plan = _plan(archives, separate)
    with _parent(destination) as current:
        if not os.path.samestat(os.fstat(current), os.fstat(parent)):
            raise APIError("Extraction parent changed during download.")
    os.mkdir(destination.name, 0o700, dir_fd=parent)
    with _directory(parent, destination.name) as root:
        created = {}
        try:
            for archive, entries in plan:
                with zipfile.ZipFile(archive) as source:
                    for item, parts in entries:
                        _write(root, parts, source, item, created)
                        if len(created) > MAX_FILES:
                            raise APIError("Too many extracted files and directories.")
            with _parent(destination) as current, _directory(current, destination.name) as installed:
                if not os.path.samestat(os.fstat(installed), os.fstat(root)):
                    raise APIError("Extraction directory changed during installation.")
        except BaseException:
            for components, is_dir in reversed(created.items()):
                _remove(root, components, is_dir)
            final = os.stat(destination.name, dir_fd=parent, follow_symlinks=False)
            if os.path.samestat(final, os.fstat(root)):
                os.rmdir(destination.name, dir_fd=parent)
            raise
    return sum(len(entries) for _, entries in plan)
