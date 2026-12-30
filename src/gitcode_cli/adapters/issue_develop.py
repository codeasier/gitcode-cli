"""Create a GitCode branch once and optionally check out its verified commit."""

from __future__ import annotations

import re
from pathlib import Path

import click

from .. import pr_git
from ..errors import GCError
from ..repo import is_single_ref
from ..services import IssueService, RepoService


def linked_branches(rows: object) -> list[str]:
    if (
        not isinstance(rows, list)
        or not all(isinstance(ref, str) and is_single_ref(ref) for ref in rows)
        or len(set(rows)) != len(rows)
    ):
        raise GCError("Unrecognized GitCode linked-branch response; no branch list was accepted.")
    return rows


def _link(service: IssueService, owner: str, repo: str, number: str, branch: str, before: list[str]) -> None:
    # PUT replaces the complete list. There is no conditional update, so
    # never retry or attempt a rollback against a potentially newer snapshot.
    current = linked_branches(service.list_linked_branches(owner, repo, number))
    if set(current) != set(before):
        raise GCError("Linked branches changed during creation; no replacement sent.")
    if branch in current:
        return
    expected = [*current, branch]
    response = service.set_linked_branches(owner, repo, number, expected)
    after = linked_branches(service.list_linked_branches(owner, repo, number))
    if set(linked_branches(response)) != set(expected) or set(after) != set(expected):
        raise GCError("Linked branches differ from the intended set after replacement.")


def _branch_name(value: object) -> str:
    if not isinstance(value, str) or not is_single_ref(value) or value in {"HEAD", "@"} or value.startswith("refs/"):
        raise click.UsageError("Expected a literal short branch name for --base or --name.")
    return value


def _commit(row: object, name: str) -> str:
    commit = row.get("commit") if isinstance(row, dict) and row.get("name") == name else None
    if not isinstance(commit, dict):
        raise GCError("GitCode did not confirm the requested branch.")
    # Branch detail examples use commit.id; branch creation returns commit.sha.
    hashes = [commit[key] for key in ("sha", "id") if key in commit]
    if not hashes or any(not isinstance(h, str) or not re.fullmatch("[0-9a-fA-F]{40}", h) for h in hashes):
        raise GCError("Missing or invalid branch commit SHA.")
    if len({h.lower() for h in hashes}) != 1:
        raise GCError("Conflicting branch commit identities.")
    return hashes[0].lower()


def _preflight(source: pr_git.PRHead, worktree: str | None) -> None:
    if worktree is not None:
        target = Path(worktree)
        if not worktree.strip() or target.exists() or target.is_symlink() or not target.parent.is_dir():
            raise click.UsageError("--worktree requires a new path in an existing directory.")
    if not pr_git._remote_matches(source, "origin"):
        raise GCError("Local origin does not match the branch repository.")
    if pr_git._git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        raise GCError("Checkout requires a local Git working tree.")
    if not worktree and pr_git._git("status", "--porcelain").stdout:
        raise GCError("Clean the working tree before requesting --checkout.")
    ref = f"refs/heads/{source.branch}"
    if pr_git._git("show-ref", "--verify", "--quiet", ref, check=False).returncode != 1:
        raise GCError("Cannot confirm that the local branch name is available.")


def _checkout(source: pr_git.PRHead, worktree: str | None) -> None:
    # Use the same rewrite-resistant, command-scoped remote as PR checkout.
    pr_git._git_source(source, "fetch", f"refs/heads/{source.branch}", "--no-tags", "--no-recurse-submodules")
    if pr_git._git("rev-parse", "--verify", "FETCH_HEAD^{commit}").stdout.strip().lower() != source.sha:
        raise GCError("The remote branch changed during fetch.")
    if worktree:
        pr_git._git("worktree", "add", "-b", source.branch, "--", str(Path(worktree).absolute()), source.sha)
    else:
        pr_git._git("checkout", "-b", source.branch, source.sha, "--")
    if pr_git._git("-C", worktree or ".", "rev-parse", "HEAD").stdout.strip().lower() != source.sha:
        raise GCError("The local checkout does not match the new branch.")


def create_issue_branch(
    service: RepoService,
    owner: str,
    repo: str,
    number: str,
    *,
    base: str | None,
    name: str | None,
    checkout: bool,
    worktree: str | None,
    links: IssueService | None = None,
) -> str:
    branch = _branch_name(name if name is not None else f"issue-{number}")
    if base is None:
        metadata = service.get(owner, repo)
        base = metadata.get("default_branch") if isinstance(metadata, dict) else None
    start = _branch_name(base)
    if branch == start:
        raise click.UsageError("Choose a new branch name different from the base.")
    sha = _commit(service.get_branch(owner, repo, start), start)
    source = pr_git.PRHead(f"https://gitcode.com/{owner}/{repo}.git", branch, sha)
    if checkout or worktree is not None:
        _preflight(source, worktree)
    before = linked_branches(links.list_linked_branches(owner, repo, number)) if links else []
    target = f"{owner}/{repo}:{branch}"
    try:
        created = service.create_branch(owner, repo, branch_name=branch, refs=start)
        if _commit(created, branch) != sha:
            raise GCError("The base changed during branch creation.")
    except GCError as exc:
        raise GCError(f"Cannot confirm creation of {target}. Inspect the remote before retrying. {exc}") from exc
    if links:
        try:
            _link(links, owner, repo, number, branch, before)
        except GCError as exc:
            raise GCError(
                f"Created {target} remotely; issue #{number} links unconfirmed. "
                f"Check for concurrent changes before retrying. No rollback or checkout attempted. {exc}"
            ) from exc
    if checkout or worktree is not None:
        try:
            _checkout(source, worktree)
        except GCError as exc:
            raise GCError(f"Created {target} remotely; local checkout failed. No rollback attempted. {exc}") from exc
    return branch
