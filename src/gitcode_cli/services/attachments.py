"""Preflight a bounded batch before making any irreversible attachment writes."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from ..client import GitCodeClient
from ..errors import APIError, GCError

MAX_FILES = 10
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
_HOSTS = {"api.gitcode.com", "raw.gitcode.com", "gitcode.com", "api.atomgit.com", "atomgit.com"}


def _snapshot(path: Path, remaining: int) -> tuple[str, bytes]:
    if not path.name.isprintable() or "\\" in path.name:
        raise GCError("Invalid attachment filename.")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise GCError("Attachments must be regular files, not symlinks.")
    if not 0 < info.st_size <= MAX_FILE_BYTES or info.st_size > remaining:
        raise GCError("Attachments must be nonempty, at most 20 MiB each and 50 MiB total.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise GCError("Attachment changed during validation.")
        content = stream.read(info.st_size + 1)
    if len(content) != info.st_size:
        raise GCError("Attachment changed during validation.")
    return path.name, content


def _relative(value: object) -> str:
    if not isinstance(value, str) or len(value) > 4096 or re.search(r"%(?![a-fA-F0-9]{2})", value):
        raise ValueError
    parts = [unquote(part, errors="strict") for part in value.split("/")]
    if len(parts) < 2 or parts[0] != "uploads":
        raise ValueError
    if any(not part.isprintable() or part in {"", ".", ".."} or any(c in part for c in "\\/%?#") for part in parts):
        raise ValueError
    return quote("/".join(parts))


def _destination(data: object, owner: str, repo: str) -> str:
    if not isinstance(data, dict) or data.get("success") is not True:
        raise ValueError
    prefix = f"/{owner}/{repo}/attachment/"
    full = data.get("full_path")
    if full is None:
        return f"https://api.gitcode.com{prefix}{_relative(data.get('path'))}"
    if (
        not isinstance(full, str)
        or not full.startswith("https://")
        or not full.isprintable()
        or re.search(r"[?#]", full)
    ):
        raise ValueError
    url = urlsplit(full)
    if url.netloc not in _HOSTS or not url.path.startswith(prefix):
        raise ValueError
    relative = _relative(url.path[len(prefix) :])
    if data.get("path") is not None and _relative(data["path"]) != relative:
        raise ValueError
    return f"https://{url.netloc}{prefix}{relative}"


def attach_files(client: GitCodeClient, owner: str, repo: str, body: str, paths: tuple[str, ...]) -> str:
    """Append Markdown links in input order, returning only after the entire batch succeeds."""
    if not paths:
        return body
    if len(paths) > MAX_FILES:
        raise GCError(f"At most {MAX_FILES} attachments are allowed.")
    files = []
    remaining = MAX_TOTAL_BYTES
    for index, path in enumerate(paths, 1):
        try:
            name, content = _snapshot(Path(path), remaining)
        except (OSError, ValueError, OverflowError):
            raise GCError(f"Cannot read attachment {index}.") from None
        files.append((name, content))
        remaining -= len(content)

    links = []
    for name, content in files:
        try:
            data = client.upload_attachment(owner, repo, name, content)
            destination = _destination(data, owner, repo)
        except (GCError, ValueError) as exc:
            status = exc.status_code if isinstance(exc, APIError) else None
            detail = f" (HTTP {status})" if status else ""
            raise APIError(
                f"Attachment {len(links) + 1} failed{detail}; {len(links)}/{len(files)} uploads confirmed. "
                "Files may remain on the server. Verify remote state before retrying.",
                status,
            ) from None
        label = re.sub(r"([\\[\]`*_<>&~|])", r"\\\1", name)
        links.append(f"[{label}]({destination})")
    return "\n\n".join(([body] if body else []) + links)
