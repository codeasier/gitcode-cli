"""Same-repository PR writes in a disposable bare repository, with no checkout."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from ._redact import redact
from .errors import GCError
from .pr_update_plan import _api_urls, _read_side
from .repo import parse_repo_with_host, validate_gitcode_repo
from .repo_read import bounded_json, validate_target
from .services import PullRequestService

_ZERO = "0" * 40

# A plain push by itself can recreate a deleted branch or advance a branch
# reset to an ancestor. Check the exact receive-pack advertisement too. Git
# sends this old OID in the update transaction; the server checks it under lock.
_GUARD = """#!/bin/sh
IFS=' ' read -r local_ref new remote_ref old || exit 1
test "$new" = "$GC_NEW" && test "$remote_ref" = "$GC_REF" && test "$old" = "$GC_OLD" || exit 1
if read -r extra; then exit 1; fi
exit 0
"""


@dataclass(frozen=True)
class Target:
    owner: str
    repo: str
    number: int

    @property
    def url(self) -> str:
        return f"git@gitcode.com:{self.owner}/{self.repo}.git"

    @property
    def path(self) -> str:
        return f"/repos/{self.owner}/{self.repo}/pulls/{self.number}"


def target_for(explicit: str | None, configured: str | None, number: int) -> Target:
    targets = []
    for name in (explicit, configured):
        if name is not None:
            owner, repo = validate_gitcode_repo(*parse_repo_with_host(name))
            validate_target(owner, repo, None)
            if repo.lower().endswith(".git"):
                raise GCError("Use an unambiguous repository slug without .git.")
            targets.append(Target(owner, repo, number))
    if not targets or targets[0] != targets[-1]:
        raise GCError("Specify one explicit GitCode target with -R OWNER/REPO.")
    return targets[0]


@dataclass(frozen=True)
class Snapshot:
    identity: int
    head: str
    head_oid: str
    base: str
    base_oid: str


def _snapshot(target: Target, token: str, state: str, merge: str | None = None) -> Snapshot:
    owner, repo, number = target.owner, target.repo, target.number
    item = bounded_json("PR detail", target.path, {}, token, (owner, repo, str(number)))
    if (
        not isinstance(item, dict)
        or type(item.get("id")) is not int
        or item["id"] <= 0
        or type(item.get("number")) is not int
        or item["number"] != number
        or item.get("iid", number) != number
        or item.get("state") != state
        or ("url" in item and item["url"] not in _api_urls(target.path))
        or (
            "html_url" in item
            and item["html_url"]
            not in {
                f"https://gitcode.com/{owner}/{repo}/{kind}/{number}" for kind in ("pull", "pulls", "merge_requests")
            }
        )
        or (merge and item.get("merge_commit_sha", merge) != merge)
    ):
        raise GCError("Cannot verify the requested PR identity, state or merge commit.")
    head = _read_side(item.get("head"), owner, repo)
    base = _read_side(item.get("base"), owner, repo)
    if (
        head.ref.casefold() == base.ref.casefold()
        or item.get("source_branch", head.ref) != head.ref
        or item.get("target_branch", base.ref) != base.ref
        or any(redact(value, token) != value for value in (head.ref, base.ref))
        or head.repository_id != base.repository_id
        or head.namespace_id != base.namespace_id
        or head.repository_id is None
        or item.get("from_forked_project", False) is not False
    ):
        raise GCError("Require distinct branches with identical, verified repository IDs.")
    return Snapshot(item["id"], head.ref, head.oid, base.ref, base.oid)


class _Git:
    def __init__(self, directory: Path, url: str):
        self.directory = directory
        self.url = url
        self.env = {
            key: os.environ[key] for key in ("PATH", "HOME", "SSH_AUTH_SOCK", "SYSTEMROOT") if key in os.environ
        }
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_ATTR_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
            GIT_ALLOW_PROTOCOL="ssh",
            GIT_SSH_COMMAND="ssh -F none -o BatchMode=yes -o StrictHostKeyChecking=yes",
            LC_ALL="C",
        )
        self.run("init", "--bare", "--template=", ".")

    def run(self, *args: str, message: str | None = None) -> str:
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=self.directory,
                env=self.env,
                check=True,
                input=(message or "").encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=180,
            )
            return result.stdout.decode().strip()
        except (OSError, subprocess.SubprocessError, UnicodeError):
            raise GCError(
                f"Isolated git {args[0]} failed. Check SSH access, Git version and merge conflicts."
            ) from None

    def check_remote(self, snap: Snapshot, head_oid: str, extra: str | None = None, oid: str | None = None) -> None:
        head, base = f"refs/heads/{snap.head}", f"refs/heads/{snap.base}"
        refs = [head, base]
        expected = {f"{head_oid}\t{head}", f"{snap.base_oid}\t{base}"}
        if extra:
            refs.append(extra)
            if oid:
                expected.add(f"{oid}\t{extra}")
        lines = self.run("ls-remote", "--symref", "--", self.url, "HEAD", *refs).splitlines()
        default = [line for line in lines if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD")]
        if len(default) != 1 or default[0][5:-5].casefold() in {head.casefold(), (extra or "").casefold()}:
            raise GCError("Cannot verify a safe non-default source branch.")
        if {line for line in lines if not line.endswith("\tHEAD")} != expected:
            raise GCError("Remote branch identity changed, is missing, or the proposed branch already exists.")

    def fetch(self, snap: Snapshot) -> None:
        self.check_remote(snap, snap.head_oid)
        self.run(
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            "--",
            self.url,
            f"refs/heads/{snap.head}:refs/gc/head",
            f"refs/heads/{snap.base}:refs/gc/base",
        )
        for name, oid in (("head", snap.head_oid), ("base", snap.base_oid)):
            if self.run("rev-parse", "--verify", f"refs/gc/{name}^{{commit}}") != oid:
                raise GCError("Fetched commit differs from the PR snapshot.")

    def commit(self, tree: str, parents: list[str], message: str) -> str:
        for key in ("NAME", "EMAIL"):
            value = os.environ.get(f"GIT_AUTHOR_{key}")
            if not value:
                # Read just the identity, without applying any global Git settings.
                value = self.run(
                    "config", "--no-includes", "--file", str(Path.home() / ".gitconfig"), "--get", f"user.{key.lower()}"
                )
            if not value.strip() or not value.isprintable() or any(char in value for char in "<>"):
                raise GCError("Set a valid Git author name and email.")
            self.env[f"GIT_AUTHOR_{key}"] = self.env[f"GIT_COMMITTER_{key}"] = value
        args = [arg for parent in parents for arg in ("-p", parent)]
        return self.run("commit-tree", tree, *args, message=message)

    def update(self, snap: Snapshot) -> str:
        common = self.run("merge-base", snap.head_oid, snap.base_oid)
        if common == snap.base_oid:
            return snap.head_oid
        if common == snap.head_oid:
            return snap.base_oid
        tree = self.run("merge-tree", "--write-tree", snap.head_oid, snap.base_oid)
        return self.commit(tree, [snap.head_oid, snap.base_oid], f"Merge {snap.base} into {snap.head}\n")

    def revert(self, snap: Snapshot, merge: str) -> str:
        parents = self.run("rev-list", "--parents", "-1", merge).split()
        if (
            len(parents) != 3
            or parents[0] != merge
            or parents[2] != snap.head_oid
            or merge not in self.run("rev-list", "--first-parent", "--max-count=1000", snap.base_oid).splitlines()
        ):
            raise GCError("Expected a two-parent merge on the base first-parent history with the PR head as parent 2.")
        # Apply the inverse of parent1..merge onto today's base without ever
        # materializing repository files or running worktree filters.
        tree = self.run("merge-tree", "--write-tree", f"--merge-base={merge}", snap.base_oid, parents[1])
        if tree == self.run("rev-parse", f"{snap.base_oid}^{{tree}}"):
            raise GCError("Revert would produce an empty commit.")
        return self.commit(tree, [snap.base_oid], f"Revert merge {merge}\n")

    def push(self, ref: str, old: str, new: str) -> None:
        if old != _ZERO:
            self.run("merge-base", "--is-ancestor", old, new)
        hook = self.directory / "hooks" / "pre-push"
        hook.parent.mkdir()
        hook.write_bytes(_GUARD.encode("ascii"))
        hook.chmod(0o700)
        if not os.access(hook, os.X_OK):
            raise GCError("The temporary repository cannot enforce the branch identity guard.")
        self.env.update(GC_REF=ref, GC_OLD=old, GC_NEW=new)
        report = self.run(
            "push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no", "--", self.url, f"{new}:{ref}"
        )
        # A concurrent creation at the very same OID can return exit 0 with
        # '=' (up-to-date), without a ref transaction or pre-push input.
        flag = "*" if old == _ZERO else " "
        if not any(line.startswith(f"{flag}\t{new}:{ref}\t") for line in report.splitlines()):
            raise GCError("Git did not confirm the requested ref transaction.")


def change_branch(
    target: Target,
    token: str,
    service: PullRequestService,
    *,
    merge: str | None = None,
    title: str | None = None,
    body: str | None = None,
    draft: bool = False,
) -> str:
    if not token:
        raise GCError("GitCode authentication is required for PR branch changes.")
    if merge is not None and (not re.fullmatch("[a-fA-F0-9]{40}", merge) or merge == _ZERO):
        raise GCError("Specify the full merge commit SHA.")
    merge = merge.lower() if merge else None
    state = "merged" if merge else "open"
    snap = _snapshot(target, token, state, merge)
    with TemporaryDirectory(prefix="gc-pr-") as tmp:
        git = _Git(Path(tmp), target.url)
        git.fetch(snap)
        new = git.revert(snap, merge) if merge else git.update(snap)
        branch = f"revert-{target.number}-{secrets.token_hex(8)}" if merge else snap.head
        ref = f"refs/heads/{branch}"
        if _snapshot(target, token, state, merge) != snap:
            raise GCError("PR changed before push. No update attempted.")
        git.check_remote(snap, snap.head_oid, ref if merge else None)
        if new == snap.head_oid:
            return "PR branch already includes the base."
        try:
            git.push(ref, _ZERO if merge else snap.head_oid, new)
            git.check_remote(snap, snap.head_oid if merge else new, ref if merge else None, new)
        except (GCError, OSError):
            raise GCError(
                f"Push not confirmed. Inspect {ref} for {new} before retrying. No automatic rollback."
            ) from None
        if not merge:
            return f"Updated {ref} to {new}."
        return _create_revert(target, token, service, snap, merge, branch, new, title, body, draft)


def _create_revert(target, token, service, snap, merge, branch, new, title, body, draft) -> str:
    try:
        if _snapshot(target, token, "merged", merge) != snap:
            raise GCError("Source PR changed.")
        created = service.create(
            target.owner,
            target.repo,
            head=branch,
            base=snap.base,
            draft=draft,
            title=title or f"Revert PR #{target.number}",
            body=body if body is not None else f"Reverts #{target.number} ({merge}).",
        )
        number = created.get("number") if isinstance(created, dict) else None
        if type(number) is not int or number <= 0 or number == target.number:
            raise GCError("Missing revert PR number.")
        result = _snapshot(Target(target.owner, target.repo, number), token, "open")
        if (result.head, result.head_oid, result.base, result.base_oid) != (branch, new, snap.base, snap.base_oid):
            raise GCError("Revert PR identity mismatch.")
    except (GCError, ValueError, OSError):
        raise GCError(
            f"Branch {branch} pushed at {new}; revert PR not confirmed. Inspect open PRs before retrying. "
            "No automatic deletion or retry."
        ) from None
    return f"Created revert PR #{number} from {branch}."
