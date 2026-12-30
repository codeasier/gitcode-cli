"""GitHub-style release workflows on GitCode's documented v5 API."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from contextlib import contextmanager
from glob import glob, has_magic
from pathlib import Path
from tempfile import TemporaryFile
from typing import BinaryIO, cast
from urllib.parse import quote, urlsplit

import click

from .. import release_assets as binary
from .. import release_files as local
from .. import repo_read
from ..adapters.capabilities import unsupported
from ..adapters.releases import prepare_release
from ..client import BASE_URL
from ..errors import GCError
from ..formatters import output_result
from ..helptext import GCSectionGroup, set_gc_help
from ..repo import is_single_ref, resolve_repo
from ..services.releases import ReleaseService, release_record, tag_segment
from ..utils import confirm, open_in_browser, safe_echo

repo_option = click.option("-R", "--repo", "repo_name", help="Select [HOST/]OWNER/REPO.")
title_option = click.option("-t", "--title", help="Release name.")
notes_option = click.option("-n", "--notes", help="Release description.")
file_option = click.option(
    "-F", "--notes-file", type=click.File("r", encoding="utf-8"), help="Read notes; '-' uses stdin."
)
pre_option = click.option("-p", "--prerelease", is_flag=True, help="Mark as a prerelease.")
latest_option = click.option("--latest", is_flag=True, help="Set latest status. GitCode cannot explicitly unset it.")
discussion_option = click.option("--discussion-category", help="Unavailable: GitCode cannot start release discussions.")
verify_option = click.option("--verify-tag", is_flag=True, help="Require an exact remote tag before writing.")
json_option = click.option("--json", "fields", help="Comma-separated fields.")
jq_option = click.option("-q", "--jq", help="Filter JSON output with jq.")
template_option = click.option("--template", "-t", help="Format JSON output using a template.")
FIELDS = [
    "apiUrl",
    "assets",
    "author",
    "body",
    "createdAt",
    "databaseId",
    "id",
    "isDraft",
    "isImmutable",
    "isLatest",
    "isPrerelease",
    "name",
    "publishedAt",
    "tagName",
    "targetCommitish",
    "tarballUrl",
    "uploadUrl",
    "url",
    "zipballUrl",
]

_SOURCE_ARCHIVE_SUFFIXES = ("zip", "tar.gz", "tar.bz2", "tar")
_ARCHIVE_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}"
_ARCHIVE_REPO = re.compile(rf"https://gitcode\.com/({_ARCHIVE_SEGMENT})/({_ARCHIVE_SEGMENT})")


@contextmanager
def _service(ctx, repo_name):
    app = ctx.obj["app"]
    owner, repo = resolve_repo(repo_name or ctx.meta.get("release_repo") or app.repo)
    client = app.client()
    try:
        yield ReleaseService(client, owner, repo), f"https://gitcode.com/{quote(owner, safe='')}/{quote(repo, safe='')}"
    finally:
        client.close()


def _web(base: str, row: dict) -> str | None:
    # The v5 schema need not include a release page. Never invent a per-tag URL.
    value = row.get("html_url")
    if not isinstance(value, str) or not value.startswith((base + "/releases/", base + "/-/releases/")):
        return None
    if urlsplit(value).query or urlsplit(value).fragment or any(c.isspace() or c == "\\" for c in value):
        return None
    if any(part in (".", "..") for part in urlsplit(value).path.split("/")):
        return None
    return value


def _project(row: dict, base: str, *, include_assets: bool = True) -> dict:
    status = row.get("release_status")
    author = row.get("author")
    assets = None
    archives: dict[str, str] = {}
    tag = tag_segment(row["tag_name"])
    if include_assets and isinstance(row.get("assets"), list):
        assets = []
        for name, asset in binary.asset_map(row).items():
            if not _is_projected_archive(asset, base, row["tag_name"]):
                assets.append({k: asset[k] for k in ("id", "name", "size", "digest") if k in asset})
                continue
            # Only project canonical public routes; never output transfer tickets.
            url = asset.get("browser_download_url")
            filename = quote(name, safe="")
            if isinstance(url, str) and url == f"{base}/-/archive/{tag}/{filename}":
                if name.endswith(".zip"):
                    archives["zipballUrl"] = url
                elif name.endswith(".tar.gz"):
                    archives["tarballUrl"] = url
    return {
        "apiUrl": f"{BASE_URL}repos{urlsplit(base).path}/releases/tags/{tag}",
        "databaseId": row.get("id") if type(row.get("id")) is int else None,
        "id": None,
        "isDraft": row.get("draft", False) or status == "draft",
        "isImmutable": row.get("immutable"),
        "publishedAt": row.get("published_at", row.get("created_at")),
        "tarballUrl": archives.get("tarballUrl"),
        "uploadUrl": None,
        "zipballUrl": archives.get("zipballUrl"),
        "tagName": row["tag_name"],
        "name": row.get("name"),
        "body": row.get("body"),
        "author": {"login": author.get("login")} if isinstance(author, dict) else None,
        "createdAt": row.get("created_at"),
        "isLatest": True if status in ("latest", "lasted") else (False if status == "pre" else None),
        "isPrerelease": row.get("prerelease"),
        "targetCommitish": row.get("target_commitish"),
        "url": _web(base, row),
        "assets": assets,
    }


def _is_projected_archive(asset: dict, base: str, tag: str) -> bool:
    """Classify observed Release metadata, without allowing a transfer."""
    identity = _ARCHIVE_REPO.fullmatch(base)
    if identity and re.fullmatch(_ARCHIVE_SEGMENT, tag) and is_single_ref(tag):
        owner, repo = identity.groups()
        name = asset["name"]  # validated, unique name from asset_map
        url = asset.get("browser_download_url")
        if asset.get("type") == "source" and any(
            name == f"{tag}.{suffix}" and url == f"https://raw.gitcode.com/{owner}/{repo}/archive/refs/heads/{name}"
            for suffix in _SOURCE_ARCHIVE_SUFFIXES
        ):
            # GitCode returns this generated row in tag Release metadata. The
            # URL's heads namespace does not prove an immutable tag reference.
            # Omit from ordinary attachment listings, but never output this URL
            # as zipballUrl/tarballUrl or feed it into a download path here.
            return True
        if asset.get("type") == "attach" and binary.matches_gitcode_attachment_route(
            url, owner=owner, repo=repo, tag=tag, name=name
        ):
            return False
    return binary.is_archive(asset)


def _check_fields(fields):
    if fields and any(s.strip() not in FIELDS for s in fields.split(",")):
        raise click.UsageError("Available JSON fields: " + ", ".join(FIELDS))


def _needs_assets(fields, *, default: bool) -> bool:
    if not fields:
        return default
    return any(field.strip() in {"assets", "zipballUrl", "tarballUrl"} for field in fields.split(","))


@click.group("release", cls=GCSectionGroup, help="Manage GitCode releases and release attachments.")
@repo_option
@click.pass_context
def release_group(ctx, repo_name) -> None:
    if repo_name is not None:
        ctx.meta["release_repo"] = repo_name


@release_group.command("delete", help="Unavailable: GitCode has no standalone release deletion. Tags are preserved.")
@click.argument("tag")
@repo_option
@click.option("--cleanup-tag", is_flag=True, help="Unavailable, including with --yes.")
@click.option("-y", "--yes", is_flag=True, help="Skip confirmation where supported.")
def release_delete(**_kwargs):
    raise unsupported("RELEASE_DELETE")


def _verification_options(fn):
    fn = click.option("--format", type=click.Choice(["json"]), help="Attestation output format.")(fn)
    return repo_option(jq_option(template_option(fn)))


@release_group.command("verify", help="Unavailable: GitCode does not supply signed release attestations.")
@click.argument("tag", required=False)
@_verification_options
def release_verify(**_kwargs):
    raise unsupported("RELEASE_VERIFY")


@release_group.command(
    "verify-asset", help="Signed attestations unavailable. See check-digest for checksum comparison."
)
@click.argument("tag_or_file")
@click.argument("file_path", required=False)
@_verification_options
def release_verify_asset(**_kwargs):
    raise unsupported("RELEASE_VERIFY_ASSET")


@release_group.command(
    "check-digest", help="Compare a local file to an uploaded attachment’s SHA-256 (not a signature)."
)
@click.argument("tag")
@click.argument("file", type=click.Path(path_type=Path))
@repo_option
@click.pass_context
def release_check_digest(ctx, tag: str, file: Path, repo_name: str | None) -> None:
    app = ctx.obj["app"]
    targets = [value for value in (repo_name, ctx.meta.get("release_repo"), app.repo) if value is not None]
    explicit = targets[0] if targets else None
    if not explicit:
        raise click.UsageError("Use -R OWNER/REPO to select the repository explicitly.")
    owner, repo = resolve_repo(explicit)
    if any(not value or resolve_repo(value) != (owner, repo) for value in targets[1:]):
        raise click.UsageError("The command and global --repo values disagree.")
    repo_read.validate_target(owner, repo, tag)
    name = binary.safe_name(file.name)
    endpoint = f"/repos/{owner}/{repo}/releases/tags/{tag_segment(tag)}"
    data = repo_read.bounded_json("Release metadata", endpoint, {}, app.token, (owner, repo, tag))
    size, digest = binary.named_checksum(release_record(data, tag), name, owner=owner, repo=repo, tag=tag)
    local.check_local_digest(file, size, digest)
    safe_echo("SHA-256 matches GitCode attachment metadata. This is not a publisher signature.")


@release_group.command("list", help="List releases in API order (descending by default).")
@repo_option
@click.option("-L", "--limit", type=click.IntRange(min=1, max=10000), default=30, show_default=True)
@click.option("-O", "--order", type=click.Choice(["asc", "desc"]), default="desc")
@click.option("--exclude-pre-releases", is_flag=True, help="Skip prereleases before applying the limit.")
@click.option("--exclude-drafts", is_flag=True, help="Skip drafts. GitCode v5 normally lists published releases only.")
@json_option
@jq_option
@template_option
@click.pass_context
def release_list(ctx, repo_name, limit, order, exclude_pre_releases, exclude_drafts, fields, jq, template):
    _check_fields(fields)
    with _service(ctx, repo_name) as (svc, base):
        include_assets = _needs_assets(fields, default=bool(jq or template))
        rows = [
            _project(r, base, include_assets=include_assets)
            for r in svc.list(limit, order, exclude_pre_releases, exclude_drafts)
        ]
    output_result(rows, fields, jq, template, _print_list)


def _print_list(rows):
    for row in rows:
        state = (
            "Draft" if row["isDraft"] else "Pre-release" if row["isPrerelease"] else "Latest" if row["isLatest"] else ""
        )
        safe_echo(f"{row['name'] or row['tagName']}\t{state}\t{row['tagName']}\t{row['publishedAt'] or ''}")


@release_group.command(
    "view",
    help=(
        "Show a release by tag, or GitCode's latest release if omitted. Unavailable JSON fields and "
        "temporary URLs are null. Published time defaults to creation time for GitCode releases."
    ),
)
@click.argument("tag", required=False)
@repo_option
@click.option("-w", "--web", is_flag=True, help="Open the release page or repository releases list.")
@json_option
@jq_option
@template_option
@click.pass_context
def release_view(ctx, tag, repo_name, web, fields, jq, template):
    _check_fields(fields)
    if web and (fields or jq or template):
        raise click.UsageError("--web cannot be combined with output formatting")
    with _service(ctx, repo_name) as (svc, base):
        row = _project(svc.get(tag), base, include_assets=_needs_assets(fields, default=not web))
    if web:
        if not row["url"]:
            safe_echo("No individual release page returned; opening the repository releases list.", err=True)
        open_in_browser(row["url"] or base + "/releases")
    else:
        output_result(row, fields, jq, template, _print_view)


def _print_view(row):
    for label, value in (
        ("title", row["name"] or row["tagName"]),
        ("tag", row["tagName"]),
        ("draft", row["isDraft"]),
        ("prerelease", row["isPrerelease"]),
        ("author", (row["author"] or {}).get("login")),
        ("created", row["createdAt"]),
        ("published", row["publishedAt"]),
        ("url", row["url"]),
    ):
        if value is not None:
            safe_echo(f"{label}:\t{str(value).lower() if isinstance(value, bool) else value}")
    for asset in row["assets"] or []:
        safe_echo(f"asset:\t{asset['name']}")
    safe_echo("---\n" + (row["body"] or ""))


def _changes(title, notes, notes_file, prerelease, latest) -> dict:
    if prerelease and latest:
        raise click.UsageError("--prerelease and --latest are mutually exclusive on GitCode")
    if notes is not None and notes_file is not None:
        raise click.UsageError("--notes and --notes-file are mutually exclusive")
    data = {}
    if title is not None:
        data["name"] = title
    if notes is not None or notes_file is not None:
        try:
            data["body"] = notes if notes is not None else notes_file.read()
        except (UnicodeError, OSError):
            raise click.ClickException("Unable to read release notes as UTF-8.") from None
    if prerelease or latest:
        data["release_status"] = "pre" if prerelease else "latest"
    return data


def _attachment_id(item) -> int:
    if not item or binary.is_archive(item) or type(item.get("id")) is not int or item["id"] < 1:
        raise GCError("No unambiguous uploaded asset ID for this name.")
    return item["id"]


def _remove(svc, tag, name, ident):
    svc.delete_asset(tag, ident)
    if name in binary.asset_map(svc.get(tag)):
        raise GCError("Asset removal not confirmed; inspect the release before retrying.")


def _upload_all(svc, release, paths, clobber=False):
    tag = release["tag_name"]
    current = {binary.filename_key(name): row for name, row in binary.asset_map(release).items()}
    existing = {}
    for item in paths:
        row = current.get(binary.filename_key(item.name))
        if row is not None:
            if row["name"] != item.name:
                raise GCError("Upload filename collides with an existing asset after normalization.")
            if not clobber:
                raise GCError("An asset already has this name; use --clobber to delete and re-upload it.")
            existing[item.name] = _attachment_id(row)
    for item in paths:
        if item.name in existing:
            # No API for an atomic replacement. Delete the observed ID, never a tag or archive.
            _remove(svc, tag, item.name, existing[item.name])
            safe_echo(f"Deleted old asset {item.name}; replacement is not yet uploaded.", err=True)
        ticket = svc.ticket(tag, item.name)
        binary.reject_reflected_credential(ticket.get("url"), svc.client.token)
        if isinstance(ticket.get("headers"), dict):
            for value in ticket["headers"].values():
                binary.reject_reflected_credential(value, svc.client.token)
        sent = binary.upload(item.stream, item.size, ticket)
        # A successful object-store PUT alone does not prove callback registration.
        registered = binary.asset_map(svc.get(tag)).get(item.name)
        if registered is None:
            raise GCError("Upload accepted but asset registration is not confirmed; inspect before retrying.")
        binary.check_registration(registered, sent)
        safe_echo(f"Uploaded {item.name}", err=True)


def _files(files):
    paths = []
    for value in files:
        matches = sorted(glob(value)) if has_magic(value) and not Path(value).exists() else [value]
        if not matches:
            raise click.UsageError("No files matched the upload pattern.")
        for name in matches:
            if "#" in name and not Path(name).exists():
                raise click.UsageError("GitCode does not support #display-label uploads.")
            paths.append(Path(name))
    return tuple(paths)


@release_group.command(
    "create",
    help=(
        "Publish immediately, then upload optional files or glob matches (POSIX, no display labels). "
        "A missing tag uses --target or the default branch. Generated notes use GitCode commit subjects "
        "since the most recent release, or all commits for a first release. The title defaults to the tag."
    ),
)
@click.argument("tag")
@click.argument("files", nargs=-1)
@repo_option
@title_option
@notes_option
@file_option
@pre_option
@latest_option
@click.option("--target", help="Branch or commit for a missing tag.")
@verify_option
@discussion_option
@click.option("-d", "--draft", is_flag=True, help="Unavailable: GitCode publishes immediately.")
@click.option("--generate-notes", is_flag=True, help="Append commit summaries after any supplied notes.")
@click.option("--notes-start-tag", help="Start generated notes after this remote tag.")
@click.option("--notes-from-tag", is_flag=True, help="Use the remote tag annotation or its commit message.")
@click.option(
    "--fail-on-no-commits", is_flag=True, help="Require changes since the last release, except for the first."
)
@click.pass_context
def release_create(
    ctx,
    tag,
    files,
    repo_name,
    title,
    notes,
    notes_file,
    prerelease,
    latest,
    target,
    verify_tag,
    discussion_category,
    draft,
    generate_notes,
    notes_start_tag,
    notes_from_tag,
    fail_on_no_commits,
):
    if draft:
        raise unsupported("RELEASE_DRAFT")
    if discussion_category is not None:
        raise unsupported("RELEASE_DISCUSSION")
    if notes_start_tag is not None and not generate_notes:
        raise click.UsageError("--notes-start-tag requires --generate-notes.")
    if notes_from_tag and (generate_notes or notes is not None or notes_file is not None):
        raise click.UsageError("--notes-from-tag cannot be combined with another notes source.")
    if target is not None:
        tag_segment(target)
    data = _changes(title, notes, notes_file, prerelease, latest)
    data.setdefault("name", tag)
    data.setdefault("body", "")
    if target:
        data["target_commitish"] = target
    with local.uploads(_files(files)) as paths, _service(ctx, repo_name) as (svc, base):
        prepare_release(
            svc,
            tag,
            data,
            verify_tag=verify_tag,
            from_tag=notes_from_tag,
            generate=generate_notes,
            start=notes_start_tag,
            fail_empty=fail_on_no_commits,
        )
        record = svc.create(tag, data)
        safe_echo(_web(base, record) or "Published release " + record["tag_name"])
        if paths:
            # No rollback: users must know when the release itself was created.
            _upload_all(svc, record, paths)


@release_group.command("edit", help="Edit title, notes or GitCode release status without changing the tag.")
@click.argument("tag")
@repo_option
@title_option
@notes_option
@file_option
@pre_option
@latest_option
@verify_option
@discussion_option
@click.option("--draft", is_flag=True, help="Unavailable: GitCode has no draft releases.")
@click.option("--tag", "new_tag", help="Only the unchanged release tag is accepted.")
@click.option("--target", help="Unavailable: GitCode cannot change a published tag target.")
@click.pass_context
def release_edit(
    ctx,
    tag,
    repo_name,
    title,
    notes,
    notes_file,
    prerelease,
    latest,
    verify_tag,
    discussion_category,
    draft,
    new_tag,
    target,
):
    if draft:
        raise unsupported("RELEASE_DRAFT")
    if discussion_category is not None:
        raise unsupported("RELEASE_DISCUSSION")
    if (new_tag is not None and new_tag != tag) or target is not None:
        raise unsupported("RELEASE_RETAG")
    changes = _changes(title, notes, notes_file, prerelease, latest)
    if not changes:
        raise click.UsageError("Specify a title, notes or release status to edit.")
    with _service(ctx, repo_name) as (svc, base):
        if verify_tag:
            svc.require_tag(tag)
        existing = svc.get(tag)
        for key in ("name", "body"):
            if key not in changes:
                if not isinstance(existing.get(key), str):
                    raise GCError("Incomplete release metadata; refusing to overwrite a missing field.")
                changes[key] = existing[key]
        updated = svc.edit(tag, changes)
        safe_echo(_web(base, updated) or "Updated release " + updated["tag_name"])


@release_group.command("upload", help="Upload files or glob matches to a release (POSIX, no display labels).")
@click.argument("tag")
@click.argument("files", nargs=-1, required=True)
@repo_option
@click.option(
    "--clobber", is_flag=True, help="Delete existing assets before uploading; a failure may lose the old file."
)
@click.pass_context
def release_upload(ctx, tag, files, repo_name, clobber):
    with local.uploads(_files(files)) as paths, _service(ctx, repo_name) as (svc, _):
        _upload_all(svc, svc.get(tag), paths, clobber)


@release_group.command("delete-asset", help="Remove one release attachment by exact name (never deletes its tag).")
@click.argument("tag")
@click.argument("asset_name")
@repo_option
@click.option("-y", "--yes", is_flag=True, help="Skip confirmation.")
@click.pass_context
def release_delete_asset(ctx, tag, asset_name, repo_name, yes):
    with _service(ctx, repo_name) as (svc, _):
        item = binary.asset_map(svc.get(tag)).get(binary.safe_name(asset_name))
        ident = _attachment_id(item)
        if not yes:
            confirm(f"Delete {asset_name} from release {tag}?", abort=True)
        _remove(svc, tag, asset_name, ident)


def _download_files(rows, directory, output, clobber, skip_existing, *, secret: str):
    if output is not None and len(rows) != 1:
        raise click.UsageError("--output requires exactly one matching asset.")
    try:
        if output == "-":
            # Click 8.5 exposes this helper via dynamic attribute lookup.
            get_binary_stream = getattr(click, "get_binary_stream", None)
            if not callable(get_binary_stream):
                raise GCError("Cannot verify a binary stdout stream; use --output FILE instead.")
            unsafe_stdout = "Refusing to write binary release data to a terminal; redirect stdout."
            try:
                stream = cast(Callable[[str], BinaryIO], get_binary_stream)("stdout")
                isatty = getattr(stream, "isatty", None)
                can_write = callable(getattr(stream, "write", None))
                is_redirected = callable(isatty) and isatty() is False and can_write
            except (AttributeError, OSError, RuntimeError, TypeError):
                raise GCError(unsafe_stdout) from None
            if not is_redirected:
                raise GCError(unsafe_stdout)
            with TemporaryFile() as temp:
                binary.download(rows[0], temp, secret=secret)
                temp.seek(0)
                shutil.copyfileobj(temp, stream)
            return
        path = Path(output).parent if output else directory
        names = [binary.safe_name(Path(output).name if output else row["name"]) for row in rows]
        with local.directory(path, create=True, writable=True) as parent:
            pairs = []
            for row, name in zip(rows, names):
                present = local.exists(parent, name)
                if present and not (skip_existing or clobber):
                    raise GCError("Destination already exists; use --skip-existing or --clobber.")
                if not (present and skip_existing):
                    pairs.append((row, name))
            for row, name in pairs:
                local.save(row, path, parent, name, clobber=clobber, secret=secret)
                safe_echo(f"Downloaded {path / name}", err=True)
    except OSError:
        raise GCError("Unable to install release asset; existing completed files were preserved.") from None


@release_group.command(
    "download", help="Download attachments to files on POSIX or to redirected stdout; use --archive for source code."
)
@click.argument("tag", required=False)
@repo_option
@click.option("-p", "--pattern", multiple=True, help="Match attachment names (repeatable).")
@click.option("-A", "--archive", type=click.Choice(["zip", "tar.gz"]))
@click.option("-D", "--dir", "directory", type=click.Path(file_okay=False, path_type=Path), default=".")
@click.option("-O", "--output", help="Write a single asset to this file, or '-' for stdout.")
@click.option("--clobber", is_flag=True, help="Overwrite existing files.")
@click.option("--skip-existing", is_flag=True, help="Skip existing files.")
@click.option("--allow-escape-sequences", is_flag=True, help="Preserve raw bytes on redirected stdout only.")
@click.pass_context
def release_download(
    ctx, tag, repo_name, pattern, archive, directory, output, clobber, skip_existing, allow_escape_sequences
):
    if allow_escape_sequences and output != "-":
        raise click.UsageError("--allow-escape-sequences requires redirected --output -.")
    if not tag and not (pattern or archive):
        raise click.UsageError("Latest release requires --pattern or --archive.")
    if (pattern and archive) or (clobber and skip_existing) or (output and directory != Path(".")):
        raise click.UsageError("Conflicting download options.")
    with _service(ctx, repo_name) as (svc, _):
        record = svc.get(tag)
        selected = binary.select_assets(record, pattern, archive)
        temporary = binary.asset_map(svc.download_metadata(record["tag_name"]))
        checked = []
        secret = svc.client.token
        for row in selected:
            item = temporary.get(row["name"])
            if (
                not item
                or binary.is_archive(item) != binary.is_archive(row)
                or (
                    row.get("id") is not None
                    and (type(item.get("id")) is not type(row["id"]) or item.get("id") != row["id"])
                )
                or any(row.get(k) is not None and item.get(k) not in (None, row[k]) for k in ("size", "digest"))
            ):
                raise GCError("Release assets changed; retry with fresh metadata.")
            integrity = {k: item[k] for k in ("size", "digest") if item.get(k) is not None}
            transfer_url = item.get("temp_download_url") or item.get("browser_download_url")
            binary.reject_reflected_credential(transfer_url, secret)
            checked.append({**row, **integrity, "browser_download_url": binary.asset_url(transfer_url)})
    _download_files(checked, directory, output, clobber, skip_existing, secret=secret)


release_group.add_command(release_list, name="ls")
release_group.add_command(release_create, name="new")
set_gc_help(
    release_group,
    gc_usage="gc release <command> [flags]",
    gc_command_sections=[
        ("GENERAL COMMANDS", ["create", "list"]),
        ("TARGETED COMMANDS", ["check-digest", "delete-asset", "download", "edit", "upload", "view"]),
        ("UNAVAILABLE ON GITCODE", ["delete", "verify", "verify-asset"]),
    ],
    gc_examples=[
        "gc release view -R owner/repo",
        "gc release download v1.2.3 -p '*.whl'",
    ],
)
set_gc_help(
    release_create,
    gc_aliases=["new"],
    gc_examples=[
        "gc release create v2 --generate-notes --notes-start-tag v1 --fail-on-no-commits",
        "gc release create v2 --verify-tag --notes-from-tag 'dist/*.whl'",
    ],
)
set_gc_help(release_list, gc_json_fields=FIELDS, gc_aliases=["ls"])
set_gc_help(release_view, gc_json_fields=FIELDS)
set_gc_help(release_verify_asset, gc_usage="gc release verify-asset [TAG] FILE_PATH [flags]")
