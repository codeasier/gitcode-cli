"""Private, opt-in cache for single GitCode JSON GET responses."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import unquote_plus

import click
import httpx

from . import config, rest_api
from ._redact import redacted_transport
from .errors import NetworkError
from .rest_api import Page

_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}
_SENSITIVE = re.compile(
    r"token|secret|password|passwd|credential|authorization|cookie|session|private[-_]?key|api[-_]?key|"
    r'signature|signed[-_]?url|bearer\s|-----BEGIN |\[REDACTED\]|"private"\s*:\s*true|'
    r'"visibility"\s*:\s*"(?:private|internal)"',
    re.I,
)
_PERSONAL = re.compile(
    r"/(?:user|emails?|keys|ssh_keys|hooks|webhooks|oauth|notifications|variables|contents|blobs|raw|logs|artifacts)(?:/|$)",
    re.I,
)


def cache_dir() -> Path:
    return config.CONFIG_DIR / "cache" / "api"


def duration(value: str) -> float:
    if len(value) > 64 or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?(?:ms|s|m|h))+", value):
        raise click.UsageError("--cache requires a positive duration such as 30s, 10m or 1h.")
    seconds = sum(float(n) * _UNITS[u] for n, u in re.findall(r"([0-9]+(?:\.[0-9]+)?)(ms|s|m|h)", value))
    if not 0 < seconds <= 9223372036:
        raise click.UsageError("--cache duration is out of range.")
    return seconds


def _private_directory() -> Path | None:
    root = config.CONFIG_DIR
    directory = cache_dir()
    for path in (root.parent, root, directory.parent, directory):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return None
        if os.name == "posix":
            mask = 0o077 if path in (directory.parent, directory) else 0o022
            if info.st_uid != os.getuid() or info.st_mode & mask:
                return None
    return directory


def _load(path: Path, ttl: float, token: str) -> Page | None:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size > rest_api.MAX_BYTES
        or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077))
    ):
        return None
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("Cache file changed")
        raw = stream.read(rest_api.MAX_BYTES + 1)
    if len(raw) > rest_api.MAX_BYTES:
        return None
    entry = json.loads(raw)
    if (
        not isinstance(entry, dict)
        or entry.get("key") != path.stem
        or not (0 <= time.time() - entry["created"] < min(ttl, entry["ttl"]))
    ):
        return None
    headers = entry["headers"]
    if not isinstance(headers, dict) or any(
        key not in rest_api._SHOW_HEADERS or not isinstance(value, str) or not value.isprintable()
        for key, value in headers.items()
    ):
        return None
    payload = [entry["data"], headers]
    if _SENSITIVE.search(json.dumps(payload, allow_nan=False)) or rest_api.clean_response(payload, token) != payload:
        return None
    return Page(200, headers, entry["data"], True)


def _store(path: Path, ttl: float, page: Page) -> None:
    entry = {"key": path.stem, "created": time.time(), "ttl": ttl, "headers": page.headers, "data": page.data}
    text = json.dumps(entry, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if _SENSITIVE.search(unquote_plus(text)) or len(text.encode()) > rest_api.MAX_BYTES:
        return
    temporary = path.with_name(".tmp-" + secrets.token_hex(16))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(text.encode())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def cached_get(
    endpoint: str, version: str | None, token: str, headers: tuple[str, ...], query: dict[str, str], ttl: float
) -> list[Page]:
    # Validate the exact request before any lookup, even on a hit.
    url, params = rest_api._request_target(endpoint, version, query, token)
    request_headers = rest_api.safe_headers(headers, token)
    target = unquote_plus(url)
    if (
        set(request_headers) != {"accept"}
        or _PERSONAL.search(target)
        or _SENSITIVE.search(target)
        or _SENSITIVE.search(unquote_plus(json.dumps([params, request_headers])))
    ):
        return rest_api.fetch(endpoint, version, "GET", token, headers, query, None, False)

    identity = json.dumps(["GET", url, params, request_headers, token], sort_keys=True)
    name = hashlib.sha256(identity.encode()).hexdigest() + ".json"
    path = None
    with suppress(OSError, ValueError, KeyError, TypeError, RecursionError):
        directory = _private_directory()
        if directory is not None:
            path = directory / name
            hit = _load(path, ttl, token)
            if hit is not None:
                return [hit]

    # Page only carries displayable headers. Inspect cache directives while
    # the stream is open; share the transport's status, size and redaction checks.
    if token:
        request_headers["authorization"] = f"Bearer {token}"
    try:
        with rest_api.open_client() as client, redacted_transport(token):
            client.cookies.clear()
            with client.stream("GET", url, params=params, headers=request_headers, follow_redirects=False) as response:
                page, _, _ = rest_api._read(response, "GET", token, rest_api.MAX_BYTES)
                control = response.headers.get("cache-control", "").lower()
                max_age = re.search(r'max-age\s*=\s*"?([0-9]+)', control)
                if max_age:
                    ttl = min(ttl, float(max_age[1]))
                cacheable = (
                    page.status == 200
                    and ttl > 0
                    and "set-cookie" not in response.headers
                    and "no-cache" not in response.headers.get("pragma", "").lower()
                    and not re.search(r"private|no-store|no-cache|max-age\s*=\s*0", control)
                    and "*" not in response.headers.get("vary", "")
                )
    except httpx.HTTPError:
        raise NetworkError("GitCode API transport failed.") from None
    if path is not None and cacheable:
        with suppress(OSError, ValueError, RecursionError):
            _store(path, ttl, page)
    return [page]
