"""Bounded skill discovery and copy. Never execute files or follow links."""

from __future__ import annotations

import base64
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import click

from ..services.repos import RepoService

MAX_ENTRIES = 4096
MAX_FILES = 128
MAX_FILE = 1024 * 1024
MAX_TOTAL = 8 * MAX_FILE
MAX_DEPTH = 16
MANIFEST = "SKILL.md"
Error = click.ClickException


def check_path(path: str) -> None:
    if not isinstance(path, str) or len(path) > 1024 or path.count("/") >= MAX_DEPTH:
        raise Error("Invalid or excessively deep skill path.")
    for part in path.split("/"):
        if (
            not part.isprintable()
            or part.casefold() in {"", ".", "..", ".git"}
            or part.endswith((" ", "."))
            or "\\" in part
            or ":" in part
        ):
            raise Error("Unsafe skill path.")


@contextmanager
def directory(path: Path, create: bool = False) -> Iterator[int]:
    """Walk every component relative to its already-open parent."""
    if os.name != "posix":
        raise Error("Secure local skill access requires a POSIX filesystem.")
    path = path.absolute()
    if ".." in path.parts:
        raise Error("Use a skill directory without '..'.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_file(fd: int, name: str) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Error("Refusing a linked or special skill file.")
        data = stream.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise Error("Skill file exceeds 1 MiB.")
        return data


def local_files(root: Path, hidden: bool, *, installed: bool = False) -> list[str]:
    files: list[str] = []
    count = 0

    def walk(fd: int, prefix: str) -> None:
        nonlocal count
        with os.scandir(fd) as entries:
            for entry in entries:
                count += 1
                if count > MAX_ENTRIES:
                    raise Error("Too many entries in skill source.")
                if not installed and entry.name.casefold() == ".git":
                    continue
                path = prefix + entry.name
                check_path(path)
                if entry.is_dir(follow_symlinks=False):
                    if hidden or not entry.name.startswith("."):
                        with directory(root / path) as child:
                            walk(child, path + "/")
                elif entry.is_file(follow_symlinks=False):
                    files.append(path)
                else:
                    raise Error("Refusing links or special files in skill source.")

    with directory(root) as fd:
        walk(fd, "")
    return files


class Remote:
    def __init__(self, service: RepoService, owner: str, repo: str, ref: str | None, expected_id: str | None = None):
        self.service = service
        self.target = owner, repo
        info = service.get(owner, repo)
        identity = info.get("id") if isinstance(info, dict) else None
        self.identity = str(identity) if type(identity) in (str, int) and identity else None
        if self.identity and (len(self.identity) > 128 or not self.identity.isprintable()):
            raise Error("Invalid repository ID.")
        if expected_id and self.identity != expected_id:
            raise Error("Source repository identity changed.")
        if ref is None:
            ref = info.get("default_branch") if isinstance(info, dict) else None
        if not ref:
            raise Error("Cannot determine the default branch; specify a version.")
        check_path(ref)
        commit = service.get_commit(owner, repo, ref)
        sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not re.fullmatch("[0-9a-fA-F]{40}", sha):
            raise Error("Cannot resolve skill version to a commit.")
        self.sha = sha

    def files(self, hidden: bool) -> list[str]:
        result = self.service.get_tree(*self.target, self.sha, recursive=1)
        if not isinstance(result, dict) or result.get("truncated"):
            raise Error("Invalid or truncated skill tree.")
        tree = result.get("tree")
        if not isinstance(tree, list) or len(tree) > MAX_ENTRIES:
            raise Error("Invalid or oversized skill tree.")
        files = []
        seen: set[str] = set()
        for item in tree:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise Error("Invalid skill tree entry.")
            path = item["path"]
            check_path(path)
            if path in seen:
                raise Error("Duplicate skill tree entry.")
            seen.add(path)
            if item.get("type") == "tree":
                continue
            if not hidden and any(p.startswith(".") for p in path.split("/")[:-1]):
                continue
            if item.get("type") != "blob" or item.get("mode") not in ("100644", "100755"):
                raise Error("Refusing links or unknown skill file modes.")
            files.append(path)
        return files

    def read(self, path: str) -> bytes:
        item = self.service.contents(*self.target, path, ref=self.sha)
        if not isinstance(item, dict) or item.get("type") != "file" or item.get("encoding") != "base64":
            raise Error("Expected a base64 skill file.")
        content = item.get("content")
        if not isinstance(content, str) or len(content) > MAX_FILE * 2 or item.get("truncated"):
            raise Error("Invalid or oversized skill file.")
        try:
            data = base64.b64decode(content.replace("\n", "").replace("\r", ""), validate=True)
        except ValueError as exc:
            raise Error("Invalid base64 skill content.") from exc
        if len(data) > MAX_FILE or item.get("size", len(data)) != len(data) or item.get("path", path) != path:
            raise Error("Skill file exceeds 1 MiB or differs from requested file.")
        return data


def validate(name: str, data: bytes) -> None:
    """Accept only simple scalar frontmatter, without a YAML interpreter."""
    if len(name) > 64 or not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise Error("Invalid skill directory name.")
    lines = data.decode("utf-8").splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise Error("Expected SKILL.md frontmatter.")
    fields: dict[str, str] = {}
    for line in lines[1 : lines.index("---", 1)]:
        if not line.strip() or line.startswith("#"):
            continue
        key, sep, value = line.partition(":")
        value = value.strip()
        if not sep or not re.fullmatch("[a-zA-Z0-9_-]+", key) or key in fields or not value:
            raise Error("Only single-line scalar skill frontmatter is supported.")
        if value[0] in "[{!&*|>#":
            raise Error("Expected a scalar frontmatter value.")
        if value[0] in "\"'":
            if len(value) < 2 or value[-1] != value[0]:
                raise Error("Invalid quoted skill field.")
            value = value[1:-1]
        fields[key] = value
    if fields.get("name") != name or not 1 <= len(fields.get("description", "").strip()) <= 1024:
        raise Error("Skill name must match its directory and description must contain 1–1024 characters.")


def install(root: Path, bundles: dict[str, dict[str, bytes]]) -> None:
    with directory(root, create=True) as parent:
        for name in bundles:
            try:
                os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise Error("Skill destination already exists; refusing overwrite.")
        for name, bundle in bundles.items():
            os.mkdir(name, 0o700, dir_fd=parent)
            # Publish the manifest last so a failed asset copy cannot activate the skill.
            for path in sorted(bundle, key=lambda p: p == MANIFEST):
                dest = root / name / path
                with directory(dest.parent, create=True) as fd:
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    with os.fdopen(os.open(dest.name, flags, 0o600, dir_fd=fd), "wb") as stream:
                        stream.write(bundle[path])
