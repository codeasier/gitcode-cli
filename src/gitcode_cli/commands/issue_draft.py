"""Best-effort private storage for a failed issue submission."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path

from .. import config
from ..utils import safe_echo


def _write_private(content: str) -> Path:
    directory = config.CONFIG_DIR / "issue-drafts"
    for parent in (directory.parent.parent, directory.parent, directory):
        if parent.is_symlink():
            raise OSError("Refusing linked draft storage.")
        parent.mkdir(mode=0o700, exist_ok=True)
        if os.name == "posix":
            info = parent.stat()
            forbidden = 0o077 if parent == directory else 0o022
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & forbidden:
                raise OSError("Untrusted draft directory.")
    fd, path = tempfile.mkstemp(prefix="issue-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        Path(path).unlink(missing_ok=True)
        raise
    return Path(path)


def preserve_issue(draft: dict, token: str) -> None:
    """Never include client state, exceptions, source filenames or credentials."""
    try:
        content = json.dumps(draft, ensure_ascii=True)
        if token and json.dumps(token, ensure_ascii=True)[1:-1] in content:
            safe_echo("Draft not saved: submission may contain credentials.", err=True)
            return
        path = _write_private(content)
    except (OSError, ValueError):
        safe_echo("Unable to securely save issue draft.", err=True)
        return
    safe_echo(
        f'Issue draft saved. Check the repository before retrying with gc issue create --recover "{path}".',
        err=True,
    )
