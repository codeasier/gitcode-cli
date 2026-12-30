"""Prepare a GitCode release from remote tag and commit metadata before publication."""

from __future__ import annotations

import re

import click

from ..errors import APIError
from ..services.releases import ReleaseService

RELEASE_CAPABILITIES = {
    "RELEASE_DELETE": "GitCode has no standalone release deletion API. No release or tag was deleted.",
    "RELEASE_VERIFY": "GitCode does not provide signed release attestations. No verification was performed.",
    "RELEASE_VERIFY_ASSET": (
        "GitCode does not provide signed asset attestations. For a checksum comparison only, "
        "use gc release check-digest TAG FILE -R OWNER/REPO."
    ),
    "RELEASE_DRAFT": "GitCode publishes releases immediately. Draft releases are unavailable.",
    "RELEASE_DISCUSSION": "GitCode cannot start a discussion from a release.",
    "RELEASE_RETAG": "GitCode cannot change a release tag or its target. No change was made.",
}


def _sha(commit: object) -> str:
    sha = commit.get("sha") if isinstance(commit, dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", sha):
        raise APIError("Missing or invalid release commit SHA.")
    return sha


def _message(row: dict) -> str:
    commit = row.get("commit")
    message = commit.get("message") if isinstance(commit, dict) else None
    if not isinstance(message, str) or not message.strip():
        raise APIError("Missing commit message; no release was created.")
    return message.strip()


def _notes(commits: list[dict]) -> str:
    lines = ["## What's Changed"]
    seen = set()
    for row in commits:
        sha = _sha(row)
        if sha in seen:
            raise APIError("Repeated commit in release comparison.")
        seen.add(sha)
        lines.append(f"* {_message(row).splitlines()[0]} ({sha[:7]})")
    return "\n".join(lines) if commits else "No new commits."


def _tag_notes(svc: ReleaseService, current: dict) -> str:
    annotation = current.get("message")
    if annotation is not None and not isinstance(annotation, str):
        raise APIError("Invalid tag annotation.")
    if annotation and annotation.strip():
        return annotation.strip()
    sha = _sha(current.get("commit"))
    row = svc.commit(sha)
    if _sha(row) != sha:
        raise APIError("GitCode returned a different tagged commit.")
    return _message(row)


def _head(svc: ReleaseService, current: dict | None, data: dict) -> str:
    if current is not None:
        return _sha(current.get("commit"))
    target = data.get("target_commitish")
    head = _sha(svc.commit(target) if target else svc.default_head())
    # Pin an automatically created tag to the commit used for the notes.
    data["target_commitish"] = head
    return head


def prepare_release(
    svc: ReleaseService,
    tag: str,
    data: dict,
    *,
    verify_tag: bool,
    from_tag: bool,
    generate: bool,
    start: str | None,
    fail_empty: bool,
) -> None:
    current = svc.require_tag(tag) if verify_tag or from_tag else None
    if from_tag and current is not None:
        data["body"] = _tag_notes(svc, current)
    if not (generate or fail_empty):
        return

    previous = None
    if start is None or fail_empty:
        releases = svc.list(1, "desc", False, exclude_drafts=True)
        if releases:
            previous = releases[0]["tag_name"]
        elif not generate:
            return
    head = _head(svc, current or svc.find_tag(tag), data)

    def changes(name: str) -> list[dict]:
        base = _sha(svc.require_tag(name).get("commit"))
        return [] if base == head else svc.compare(base, head)

    commits = None
    if fail_empty and previous is not None:
        commits = changes(previous)
        if not commits:
            raise click.ClickException("No new commits since the last release; no release was created.")
        for row in commits:
            _sha(row)
    if generate:
        if start is not None and start != previous:
            commits = changes(start)
        elif commits is None:
            commits = changes(previous) if previous is not None else svc.history(head)
        notes = _notes(commits)
        data["body"] = "\n\n".join(filter(None, (data.get("body"), notes)))
