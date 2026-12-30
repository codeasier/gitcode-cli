"""Remove only recognized gc api --cache entries, never a cache tree."""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from . import api_cache, config, rest_api
from .errors import ConfigError


def _linked(info: os.stat_result) -> bool:
    reparse_point = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    return stat.S_ISLNK(info.st_mode) or bool(reparse_point)


def _managed(path: Path) -> bool:
    if not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
        return False
    info = path.lstat()
    if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > rest_api.MAX_BYTES:
        return False
    if os.name == "posix" and info.st_uid != os.getuid():
        return False
    try:
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                return False
            entry = json.loads(stream.read(rest_api.MAX_BYTES + 1))
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(entry, dict)
        and set(entry) == {"key", "created", "ttl", "headers", "data"}
        and entry["key"] == path.stem
        and isinstance(entry["headers"], dict)
        and isinstance(entry["created"], (float, int))
        and isinstance(entry["ttl"], (float, int))
        and os.path.samestat(info, path.lstat())
    )


def clear_api_cache() -> int:
    directory = api_cache.cache_dir()
    count = 0
    try:
        for root in (config.CONFIG_DIR.parent, config.CONFIG_DIR, directory.parent, directory):
            try:
                info = root.lstat()
            except FileNotFoundError:
                return 0
            if _linked(info) or not stat.S_ISDIR(info.st_mode):
                raise ConfigError("Refusing linked or invalid cache storage.")
            if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o022):
                raise ConfigError("Refusing unsafe cache storage.")
        for path in directory.iterdir():
            try:
                if _managed(path):
                    path.unlink()
                    count += 1
            except FileNotFoundError:
                continue
    except OSError:
        raise ConfigError("Unable to clear the GitCode API cache.") from None
    return count
