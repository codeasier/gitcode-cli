"""Explicit, bounded parent registration. Ordinary clone is deliberately separate."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from shutil import which
from typing import Any

from ._redact import redact
from .errors import GCError
from .repo_read import bounded_json_response, validate_target

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,62}")
_CONFIG_ERROR = "Cannot verify the native Git configuration for a fixed-host named-upstream clone."
_IDENTITY_ERROR = "Cannot verify one distinct, direct GitCode fork parent."
_GIT_ENV = {
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_PAGER",
    "GIT_TERMINAL_PROMPT",
    "GIT_SSL_CAINFO",
    "GIT_SSL_CAPATH",
}
_AUTH_ENV = {"GC_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
# Keep trust settings in force; refuse unknown configuration rather than bypass it.
_CONFIG = {
    "user.name",
    "user.email",
    "init.defaultbranch",
    "safe.directory",
    "http.sslcainfo",
    "http.sslcapath",
    "http.proxy",
    "https.proxy",
    "core.editor",
    "core.repositoryformatversion",
    "core.filemode",
    "core.bare",
    "core.logallrefupdates",
}


def _target(value: Any) -> str:
    if not isinstance(value, str) or value.count("/") != 1:
        raise GCError(_IDENTITY_ERROR)
    owner, name = value.split("/")
    validate_target(owner, name, None)
    if name.lower().endswith(".git") or any(v.endswith(".") for v in (owner, name)):
        raise GCError(_IDENTITY_ERROR)
    return value


def _detail(name: str, token: str) -> dict:
    value, _, _ = bounded_json_response("Repository detail", "/repos/" + name, {}, token, (name,), strict_json=True)
    if not isinstance(value, dict) or type(value.get("id")) is not int or value["id"] <= 0:
        raise GCError(_IDENTITY_ERROR)
    if _target(value.get("full_name")).lower() != name.lower():
        raise GCError(_IDENTITY_ERROR)
    return value


def _identities(target: str, token: str) -> tuple[str, str]:
    child = _detail(target, token)
    hint = child.get("parent")
    if child.get("fork") is not True or not isinstance(hint, dict):
        raise GCError(_IDENTITY_ERROR)
    parent = _target(hint.get("full_name"))
    if (
        child.get("parentfull_name") != parent
        or type(hint.get("id")) is not int
        or hint["id"] <= 0
        or hint["id"] == child["id"]
        or parent.lower() == child["full_name"].lower()
    ):
        raise GCError(_IDENTITY_ERROR)
    # Do not dereference hint.url: it can even name the child on a real fork.
    other = _detail(parent, token)
    if (
        other["full_name"] != parent
        or other["id"] != hint["id"]
        or any(redact(name, token) != name for name in (child["full_name"], parent))
    ):
        raise GCError(_IDENTITY_ERROR)
    return child["full_name"], parent


def _env() -> dict[str, str]:
    if any(k.upper().startswith("GIT_") and k.upper() not in _GIT_ENV for k in os.environ):
        raise GCError(_CONFIG_ERROR)
    # The working directory becomes a freshly cloned repository. Never resolve
    # executables or global configuration relative to its untrusted contents.
    if (
        "SSH_ASKPASS" in os.environ
        or not all(os.path.isabs(v) for v in os.get_exec_path())
        or any(
            k in os.environ and not os.path.isabs(os.environ[k])
            for k in ("HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")
        )
    ):
        raise GCError(_CONFIG_ERROR)
    return {k: v for k, v in os.environ.items() if k.upper() not in _AUTH_ENV}


def _git_executable(dest: Path, env: dict[str, str]) -> Path:
    # Select once in the caller's trusted context and pin the canonical binary
    # before Git encounters any files from the newly cloned repository.
    failure = "Cannot verify a native Git executable outside the clone destination."
    selected = which("git", path=os.pathsep.join(os.get_exec_path(env)))
    if not selected or not Path(selected).is_absolute():
        raise GCError(failure)
    try:
        git = Path(selected).resolve(strict=True)
        if not git.is_relative_to(dest) and git.is_file() and os.access(git, os.X_OK):
            return git
    except (OSError, RuntimeError):
        pass
    raise GCError(failure)


def _git(git: Path, cwd: Path, env: dict[str, str], *args: str, clone: bool = False) -> bytes:
    try:
        result = subprocess.run(
            [str(git), *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL if clone else subprocess.PIPE,
            timeout=600 if clone else 15,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise GCError("Named-upstream clone could not complete its native Git step.") from None
    return result.stdout or b""


def _preflight(git: Path, parent: Path, dest: Path, env: dict[str, str]) -> None:
    # The checkout must never supply a binary/config chosen by the caller.
    # Resolve prospective global config paths, including a dangling symlink.
    home = Path.home()
    config_home = Path(env.get("XDG_CONFIG_HOME", str(home / ".config")))
    paths = [*os.get_exec_path(env), str(home / ".gitconfig"), str(config_home / "git" / "config")]
    paths.extend(env[k] for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM") if k in env)
    if os.pathsep in str(parent) or any(Path(item).resolve().is_relative_to(dest) for item in paths):
        raise GCError(_CONFIG_ERROR)
    try:
        keys = _git(
            git,
            parent,
            env,
            "--git-dir=" + str(dest / ".git"),
            "config",
            "--null",
            "--includes",
            "--name-only",
            "--list",
        )
    except GCError:
        raise GCError(_CONFIG_ERROR) from None
    if any(key.decode("ascii", "replace").lower() not in _CONFIG for key in keys.split(b"\0") if key):
        # In particular deny even presently inactive includeIf, rewrite, inherited
        # remote, helper, filter, clone default, template and alternate transport.
        raise GCError(_CONFIG_ERROR)


def _verify(git: Path, cwd: Path, env: dict[str, str], remote: str, url: str) -> None:
    for flag in ((), ("--push",)):
        if _git(git, cwd, env, "remote", "get-url", "--all", *flag, "--", remote) != (url + "\n").encode():
            raise GCError(_CONFIG_ERROR)


def named_clone(repository: str, directory: str | None, remote: str, token: str) -> None:
    if os.name != "posix" or not _NAME.fullmatch(remote) or remote.lower() in {"origin", "head"}:
        raise GCError("Named-upstream clone requires POSIX and a distinct literal remote name (not origin or HEAD).")
    target = _target(repository.removeprefix("gitcode.com/"))
    if not token:
        raise GCError("Named-upstream repository lookup requires GitCode authentication.")
    if directory is not None and (not directory or not directory.isprintable() or ".." in Path(directory).parts):
        raise GCError("Expected a new printable destination path without parent traversal.")
    dest = Path(directory or target.split("/")[1])
    if not dest.name or not dest.name.isprintable() or dest.name in {".", ".."} or dest.name.startswith("-"):
        raise GCError("Expected a new clone directory in an existing trusted parent directory.")
    env = _env()
    try:
        parent_dir = dest.parent.resolve(strict=True)
        dest = parent_dir / dest.name
        if not parent_dir.is_dir() or os.path.lexists(dest):
            raise GCError("Named-upstream clone requires a new destination; existing paths are never reused.")
        env = {**env, "GIT_CEILING_DIRECTORIES": str(parent_dir), "GIT_TERMINAL_PROMPT": "0"}
        git = _git_executable(dest, env)
        _preflight(git, parent_dir, dest, env)
        child, parent = _identities(target, token)
        # Reserve the actual final name and never overwrite another caller's path.
        # No staged rename: Git always sees the same directory for setup and clone.
        dest.mkdir(mode=0o700)
    except (OSError, RuntimeError):
        raise GCError("Unable to reserve the new clone directory.") from None
    # Prevent discovery of an outer worktree during clone. Never forward gc's API
    # credential to Git; Git obtains no caller-supplied flags in this mode.
    fork_url, parent_url = (f"https://gitcode.com/{name}.git" for name in (child, parent))
    try:
        _git(
            git,
            dest,
            env,
            "-c",
            "http.followRedirects=false",
            "clone",
            "--template=",
            "--origin",
            "origin",
            "--no-recurse-submodules",
            "--",
            fork_url,
            ".",
            clone=True,
        )
        _verify(git, dest, env, "origin", fork_url)
        if _git(git, dest, env, "remote") != b"origin\n":
            raise GCError(_CONFIG_ERROR)
        _git(git, dest, env, "remote", "add", "--", remote, parent_url)
        _verify(git, dest, env, remote, parent_url)
    except GCError as exc:
        # Never remove a destination on failure; it may contain user work. Even
        # Git's failed checkout may leave a valid repository without a worktree.
        raise GCError(f"{exc} The reserved destination was left for inspection.") from None
