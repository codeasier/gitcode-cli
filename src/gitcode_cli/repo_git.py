"""Local Git operations for repository creation, cloning and forking."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import click

from .config import get_setting
from .repo import validate_gitcode_repo


def git(directory: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        # Command output and remote URLs can contain credentials.
        raise click.ClickException(f"git {args[0]} failed. Check the local repository and its remotes.") from None
    return result.stdout.strip()


def remote_name(name: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name) or ".." in name or name.endswith((".", ".lock")):
        raise click.UsageError("Invalid Git remote name.")
    return name


def clone_url(owner: str, name: str) -> str:
    for part in owner.split("/"):
        validate_gitcode_repo(None, part, name)
    if get_setting("git_protocol") == "ssh":
        return f"git@gitcode.com:{owner}/{name}.git"
    return f"https://gitcode.com/{owner}/{name}.git"


def prepare_source(directory: Path, remote: str, push: bool) -> bool:
    remote_name(remote)
    if any(os.environ.get(key) for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")):
        raise click.UsageError("Unset Git directory overrides before using --source.")
    bare = git(directory, "rev-parse", "--is-bare-repository") == "true"
    root = git(directory, "rev-parse", "--absolute-git-dir" if bare else "--show-toplevel")
    if Path(root).resolve() != directory:
        raise click.UsageError("--source must point to the Git working tree root.")
    if git(directory, "rev-parse", "--show-object-format") != "sha1":
        raise click.UsageError("Only SHA-1 Git source repositories are supported.")
    if remote in git(directory, "remote").splitlines():
        raise click.UsageError("The requested remote already exists; choose another --remote.")
    if push and not bare:
        git(directory, "symbolic-ref", "--quiet", "HEAD")
        git(directory, "rev-parse", "--verify", "HEAD^{commit}")
    return bare


def attach_source(directory: Path, remote: str, url: str, push: bool, bare: bool) -> None:
    git(directory, "remote", "add", remote, url)
    if not push:
        return
    if git(directory, "remote", "get-url", "--push", "--all", remote).splitlines() != [url]:
        raise click.ClickException("The effective push URL differs from the created repository. No push attempted.")
    if bare:
        git(directory, "push", "--mirror", remote)
    else:
        git(directory, "push", "--set-upstream", remote, "HEAD")


def prepare_fork_remote(remote: str) -> bool:
    remote_name(remote)
    names = git(Path.cwd(), "remote").splitlines()
    if remote not in names:
        return False
    if remote != "origin" or "upstream" in names:
        raise click.UsageError("Remote already exists; choose a free --remote-name.")
    return True


def attach_fork(remote: str, url: str, rename_origin: bool) -> None:
    directory = Path.cwd()
    if rename_origin:
        git(directory, "remote", "rename", "origin", "upstream")
    try:
        git(directory, "remote", "add", remote, url)
    except click.ClickException:
        if rename_origin:
            git(directory, "remote", "rename", "upstream", "origin")
        raise
