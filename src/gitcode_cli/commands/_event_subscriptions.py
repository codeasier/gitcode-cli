"""Local polling presets. Never read the auth file or persist client/session data."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import click

from .. import config
from ..repo import validate_gitcode_repo

HEAD = "com.github.pull_request.head.changed.v1"
STATE = "com.github.pull_request.state.changed.v1"
FIELDS = ("createdAt", "eventTypes", "eventsUrl", "expiresAt", "id", "resourceUrl", "url")
_MAX_SIZE = 1024 * 1024


def target(resource: str) -> tuple[str, str, int]:
    match = re.fullmatch(
        r"https://gitcode\.com/([\w.-]{1,255})/([\w.-]{1,255})/(?:pulls?|merge_requests)/([1-9][0-9]{0,17})/?", resource
    )
    if not match:
        raise click.BadParameter("Expected https://gitcode.com/OWNER/REPO/pull/NUMBER.", param_hint="--resource")
    owner, repo = validate_gitcode_repo("gitcode.com", match[1], match[2])
    return owner, repo, int(match[3])


def event_types(groups) -> list[str]:
    events = list(dict.fromkeys(name.strip() for group in groups for name in group.split(",")))
    if not events or any(name not in (HEAD, STATE) for name in events):
        raise click.UsageError(f"GitCode polling supports only {HEAD} and {STATE}.")
    return events


def _record(identity: str, resource: str, events: list[str], created: datetime) -> dict:
    return {
        "id": identity,
        "resourceUrl": resource,
        "eventTypes": events,
        "createdAt": created.isoformat(),
        "expiresAt": (created + timedelta(hours=24)).isoformat(),
        "eventsUrl": None,
        "url": None,
    }


def _load(path: Path, now: datetime) -> list[dict]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size > _MAX_SIZE
        or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077))
    ):
        raise click.ClickException("Refusing unsafe local subscription storage.")
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(records, list):
            raise ValueError
        active = []
        seen = set()
        for row in records:
            identity, resource, events = row["id"], row["resourceUrl"], row["eventTypes"]
            if not re.fullmatch(r"local-[a-f0-9]{32}", identity) or identity in seen:
                raise ValueError
            seen.add(identity)
            target(resource)
            if not isinstance(events, list) or events != event_types(events):
                raise ValueError
            created = datetime.fromisoformat(row["createdAt"])
            if created.tzinfo != timezone.utc or row != _record(identity, resource, events, created):
                raise ValueError
            if created + timedelta(hours=24) > now:
                active.append(row)
        return active
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError, click.UsageError):
        raise click.ClickException("Invalid local subscription file.") from None


@contextmanager
def _store(*, write: bool = False):
    directory = config.CONFIG_DIR
    path = directory / "event-subscriptions.json"
    lock = directory / ".event-subscriptions.lock"
    try:
        if directory.parent.is_symlink() or directory.is_symlink():
            raise click.ClickException("Refusing linked local subscription directory.")
        if write:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix" and directory.exists():
            info = directory.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise click.ClickException("Refusing unsafe local subscription directory.")
        if not write:
            yield _load(path, datetime.now(timezone.utc))
            return
        try:
            lock.mkdir(mode=0o700)
        except FileExistsError:
            raise click.ClickException("Local subscription storage is locked.") from None
        try:
            rows = _load(path, datetime.now(timezone.utc))
            yield rows
            payload = json.dumps(rows).encode("ascii")
            if len(payload) > _MAX_SIZE:
                raise click.ClickException("Too many local subscriptions.")
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=".events-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp, path)
            finally:
                Path(tmp).unlink(missing_ok=True)
        finally:
            lock.rmdir()
    except OSError:
        raise click.ClickException("Cannot access local subscription storage.") from None


def create(resource: str, events: list[str]) -> dict:
    owner, repo, number = target(resource)
    events = event_types(events)
    url = f"https://gitcode.com/{owner}/{repo}/pull/{number}"
    with _store(write=True) as rows:
        for row in rows:
            if row["resourceUrl"] == url and set(row["eventTypes"]) == set(events):
                return row
        row = _record(f"local-{uuid4().hex}", url, events, datetime.now(timezone.utc))
        rows.insert(0, row)
        return row


def subscriptions(limit: int) -> list[dict]:
    with _store() as rows:
        return rows[:limit]


def lookup(identity: str, *, delete: bool = False) -> dict:
    if not re.fullmatch(r"local-[a-f0-9]{32}", identity):
        raise click.UsageError("Expected a local subscription ID from gc event subscription create.")
    with _store(write=delete) as rows:
        for row in rows:
            if row["id"] == identity:
                if delete:
                    rows.remove(row)
                return row
        raise click.ClickException("Local subscription not found or expired.")
