"""Additional checkout operations using the same pinned PR source as checkout_head."""

from __future__ import annotations

from pathlib import Path

import click

from . import pr_git
from .errors import GCError


def add_worktree(item: object, path: str, branch: str | None, detach: bool, force: bool) -> str:
    if not path.strip() or Path(path).exists() or Path(path).is_symlink():
        raise click.UsageError("--worktree requires a new, nonempty path.")
    source = pr_git.resolve_head(item)
    local = branch or source.branch
    pr_git._check_branch(local)
    ref = f"refs/heads/{local}"
    args = ["--detach"] if detach else ["-b", local]
    if not detach:
        existing = pr_git._git("rev-parse", "--verify", ref, check=False)
        if existing.returncode == 0:
            if force and not pr_git._matches_upstream(source, ref):
                raise GCError("Force checkout requires a branch tracking the verified PR source.")
            if not force and existing.stdout.strip().lower() != source.sha:
                raise GCError("Local branch already exists at another commit. Choose a new --branch.")
            args = ["-B", local] if force else []
    pr_git._git_source(source, "fetch", f"refs/heads/{source.branch}", "--no-tags")
    if pr_git._git("rev-parse", "--verify", "FETCH_HEAD^{commit}").stdout.strip().lower() != source.sha:
        raise GCError("PR branch changed during fetch. Refresh the PR before retrying checkout.")
    target = str(Path(path).absolute())
    pr_git._git("worktree", "add", *args, "--", target, source.sha if args else local)
    if pr_git._git("-C", target, "rev-parse", "HEAD").stdout.strip().lower() != source.sha:
        raise GCError("Worktree created, but its HEAD differs from the verified PR commit.")
    return local


def update_submodules(worktree: str | None) -> None:
    try:
        pr_git._git("-C", worktree or ".", "submodule", "update", "--init", "--recursive", "--checkout")
    except GCError:
        raise GCError("PR checked out, but submodule update failed. Inspect the checkout before retrying.") from None
