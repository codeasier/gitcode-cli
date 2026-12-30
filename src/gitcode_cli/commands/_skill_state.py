"""Keep provenance outside untrusted project trees, keyed by absolute destination."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from dataclasses import asdict, dataclass
from pathlib import Path

import click

from .. import config
from . import _skill_files as files


def digest(bundle: dict[str, bytes]) -> str:
    rows = [(path, hashlib.sha256(data).hexdigest()) for path, data in sorted(bundle.items())]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


@dataclass(frozen=True)
class Source:
    repository: str
    local: bool
    identity: str | None
    commit: str | None
    pinned: bool


@dataclass(frozen=True)
class Record:
    source: Source
    path: str
    checksum: str

    def fields(self):
        src = self.source
        return {
            "sourceURL": Path(src.repository).as_uri() if src.local else "https://gitcode.com/" + src.repository,
            "version": src.commit or self.checksum,
            "pinned": src.pinned,
        }


def _key(dest: Path) -> str:
    return hashlib.sha256(os.fsencode(dest)).hexdigest() + ".json"


def _private(fd: int) -> None:
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise click.ClickException("Skill tracking directory must be private to its owner.")


def load(dest: Path) -> Record | None:
    try:
        with files.directory(config.CONFIG_DIR / "skill-sources") as fd:
            _private(fd)
            data = files.read_file(fd, _key(dest))
    except FileNotFoundError:
        return None
    try:
        item = json.loads(data)
        src = Source(**item.pop("source"))
        record = Record(source=src, **item)
        files.check_path(record.path)
        if (
            type(src.local) is not bool
            or type(src.pinned) is not bool
            or not isinstance(src.repository, str)
            or not src.repository.isprintable()
            or src.local != Path(src.repository).is_absolute()
            or Path(record.path).name != dest.name
            or not re.fullmatch("[a-f0-9]{64}", record.checksum)
            or (not src.local and not re.fullmatch("[a-fA-F0-9]{40}", src.commit or ""))
        ):
            raise ValueError
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
        raise click.ClickException("Invalid skill provenance record.") from exc
    return record


def prepare() -> None:
    with files.directory(config.CONFIG_DIR / "skill-sources", create=True) as fd:
        _private(fd)


def save(dest: Path, record: Record) -> None:
    with files.directory(config.CONFIG_DIR / "skill-sources", create=True) as fd:
        _private(fd)
        tmp = secrets.token_hex(16)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd), "w") as stream:
            json.dump(asdict(record), stream)
        os.replace(tmp, _key(dest), src_dir_fd=fd, dst_dir_fd=fd)


def verify(dest: Path, record: Record) -> None:
    paths = files.local_files(dest, True, installed=True)
    if len(paths) > files.MAX_FILES:
        raise click.ClickException("Too many installed files.")
    bundle = {}
    total = 0
    for path in paths:
        with files.directory((dest / path).parent) as fd:
            data = files.read_file(fd, Path(path).name)
        total += len(data)
        if total > files.MAX_TOTAL:
            raise click.ClickException("Installed files exceed size limit.")
        bundle[path] = data
    if digest(bundle) != record.checksum:
        raise click.ClickException("Installed skill has local changes; refusing to overwrite.")


def replace(dest: Path, old: Record, new: Record, bundle: dict[str, bytes]) -> None:
    """Stage in a fresh private sibling. Preserve the original for manual recovery."""
    root, name = dest.parent, dest.name
    backup = ".gc-" + secrets.token_hex(12)
    with files.directory(root) as parent:
        os.mkdir(backup, 0o700, dir_fd=parent)
        files.install(root / backup, {name: bundle})
        verify(dest, old)
        if load(dest) != old:
            raise click.ClickException("Skill provenance changed during update.")
        with files.directory(root / backup) as stage:
            os.rename(name, ".previous", src_dir_fd=parent, dst_dir_fd=stage)
            try:
                os.rename(name, name, src_dir_fd=stage, dst_dir_fd=parent)
                save(dest, new)
            except (OSError, click.ClickException):
                if not (root / backup / name).exists():
                    os.rename(name, name, src_dir_fd=parent, dst_dir_fd=stage)
                os.rename(".previous", name, src_dir_fd=stage, dst_dir_fd=parent)
                raise
    click.echo(f"Updated {name}. Previous copy: {root / backup / '.previous'}")
