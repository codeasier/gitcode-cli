from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime, timezone
from functools import partial
from itertools import islice
from typing import Any
from urllib.parse import quote

import click

from ..cli_compat import get_body_from_options
from ..errors import APIError
from ..formatters import format_issue_detail, format_issue_list, output_result
from ..helptext import GCSectionCommand, GCSectionGroup, set_gc_help
from ..repo import resolve_repo
from ..services.discussions import MAX_REPLY_PAGE, DiscussionService, valid_comment_id
from ..utils import confirm, open_in_browser, safe_echo
from ._community_pages import page_rows

_LIST_FIELDS = (
    "number",
    "id",
    "title",
    "category",
    "author",
    "labels",
    "createdAt",
    "updatedAt",
    "closed",
    "answered",
    "locked",
    "url",
)
_VIEW_FIELDS = (*_LIST_FIELDS, "body", "state")
_REPLY_FIELDS = ("id", "author", "body", "createdAt", "hidden", "deleted")
_REPO = click.option("-R", "--repo", "repo_name", help="GitCode repository in [HOST/]OWNER/REPO format.")
_BODY = click.option("-b", "--body", help="Markdown text.")
_BODY_FILE = click.option("-F", "--body-file", help="UTF-8 file containing Markdown, or '-' for stdin.")
_LIMIT = click.option("-L", "--limit", type=click.IntRange(min=1), default=30, show_default=True)
_NUMBER = click.argument("number", metavar="NUMBER_OR_URL")
_JSON = click.option("--json", "json_fields", help="Print the named JSON fields, separated by commas.")
_JQ = click.option("-q", "--jq", help="Filter JSON output with jq.")
_TEMPLATE = click.option("-t", "--template", help="Format JSON output with a template.")


def _target(ctx: click.Context, repo_name: str | None, number: str) -> tuple[str | None, int]:
    match = re.fullmatch(r"https://gitcode\.com/([\w.-]+)/([\w.-]+)/discussions?/([1-9][0-9]{0,17})/?", number)
    if match:
        owner, repo, number = match.groups()
        target = f"{owner}/{repo}"
        resolve_repo(target)
        for explicit in (repo_name, ctx.obj["app"].repo):
            if explicit is not None and (not explicit or resolve_repo(explicit) != (owner, repo)):
                raise click.UsageError("Discussion URL conflicts with --repo.")
        return target, int(number)
    if not re.fullmatch(r"[1-9][0-9]{0,17}", number):
        raise click.UsageError("Provide a positive discussion number or a GitCode discussion URL.")
    return repo_name, int(number)


def _repository(ctx: click.Context, repo_name: str | None) -> tuple[str, str]:
    app = ctx.obj["app"]
    target = repo_name if repo_name is not None else app.repo
    if target == "":
        raise click.UsageError("Provide a nonempty GitCode repository with -R OWNER/REPO.")
    return resolve_repo(target)


def _service(ctx: click.Context, repo_name: str | None) -> DiscussionService:
    owner, repo = _repository(ctx, repo_name)
    return DiscussionService(ctx.obj["app"].client(), owner, repo)


def _web_url(owner: str, repo: str) -> str:
    return f"https://gitcode.com/{quote(owner, safe='')}/{quote(repo, safe='')}/discussions"


def _after(rows: Iterator[dict], cursor: str | None, key: str) -> Iterator[dict]:
    if cursor is not None:
        for row in rows:
            if str(row[key]) == cursor:
                break
        else:
            raise click.UsageError("The --after identifier was not found in the selected results.")
    yield from rows


def _nonblank(value: str | None, label: str) -> str:
    if value is None or not value.strip():
        raise click.UsageError(f"Provide a nonblank {label}.")
    return value


def _body(body: str | None, body_file: str | None) -> str:
    return _nonblank(get_body_from_options(body, body_file, False), "--body or --body-file")


def _validate_fields(fields: str | None, valid: tuple[str, ...]) -> None:
    if fields is not None and any(field.strip() not in valid for field in fields.split(",")):
        raise click.UsageError("Supported JSON fields: " + ", ".join(valid))


def _flag(value: Any) -> bool | None:
    if isinstance(value, (int, str)) and value in (0, 1, "0", "1"):
        return value in (1, "1")
    return None


def _project(row: dict) -> dict:
    closed = _flag(row.get("is_closed"))
    if closed is None:
        raise APIError("Missing or invalid discussion state in response.")
    if type(row.get("number")) is not int or row["number"] < 1:
        raise APIError("Missing or invalid discussion number in response.")
    for field in ("author", "category"):
        if row.get(field) is not None and not isinstance(row[field], dict):
            raise APIError("Invalid discussion author or category in response.")
    return {
        **{key: row.get(key) for key in ("id", "number", "author", "title", "category", "labels")},
        "closed": closed,
        "state": "CLOSED" if closed else "OPEN",
        "answered": _flag(row.get("is_answered")),
        "locked": _flag(row.get("is_lock")),
        "createdAt": row.get("created_at"),
        "updatedAt": row.get("updated_at"),
        "body": row.get("md_content"),
    }


def _updated(row: dict) -> datetime:
    try:
        # Normalize offsets before comparing; sorting ISO text across timezones gives incorrect results.
        dt = datetime.fromisoformat(str(row["updatedAt"]).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise APIError("Missing or invalid discussion update timestamp; cannot sort by updated.") from None


def _matching(
    rows: Iterator[dict], state: str, category: str | None, author: str | None, answered: bool | None, labels: set[str]
) -> Iterator[dict]:
    for raw in rows:
        row = _project(raw)
        if state != "all" and row["state"].lower() != state:
            continue
        if author and (row["author"] or {}).get("login") != author:
            continue
        if category and (row["category"] or {}).get("name") != category:
            continue
        if answered is not None:
            if row["answered"] is None:
                raise APIError("Invalid discussion answer state.")
            if row["answered"] != answered:
                continue
        if labels:
            items = row["labels"]
            if not isinstance(items, list) or any(
                not isinstance(item, dict) or not _valid_id(item.get("name")) for item in items
            ):
                raise APIError("Invalid discussion labels.")
            if not labels.issubset({item["name"] for item in items}):
                continue
        yield row


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip() and value.isprintable()


def _unconfirmed_write() -> APIError:
    return APIError("GitCode did not confirm the write. Verify the remote state before retrying.")


def _confirm_discussion(
    result: Any, *, title: str | None, body: str | None, category: str | None, expected: int | None = None
) -> int:
    if not isinstance(result, dict) or not _valid_id(result.get("id")):
        raise _unconfirmed_write()
    number = result.get("number")
    if type(number) is not int or number < 1 or (expected is not None and number != expected):
        raise _unconfirmed_write()
    returned_category = result.get("category")
    if (
        (title is not None and result.get("title") != title)
        or (body is not None and result.get("md_content") != body)
        or (
            category is not None
            and (not isinstance(returned_category, dict) or returned_category.get("name") != category)
        )
    ):
        raise _unconfirmed_write()
    return number


def _discussion_id(service: DiscussionService, number: int) -> str:
    # The discussion number is repository-local; comment responses use the
    # opaque discuss_id instead. Map it once before changing remote state.
    result = service.get(number)
    if isinstance(result, dict) and type(result.get("number")) is int and result["number"] == number:
        identity = result.get("id")
        if isinstance(identity, str) and _valid_id(identity):
            return identity
    raise APIError("Unable to verify the target discussion; no comment was submitted.")


def _confirm_comment(result: Any, *, discussion_id: str, body: str, reply_to: str | None = None) -> str:
    if not isinstance(result, dict):
        raise _unconfirmed_write()
    identity = result.get("id")
    if (
        not isinstance(identity, str)
        or not _valid_id(identity)
        or result.get("discuss_id") != discussion_id
        or result.get("md_content") != body
        or type(result.get("type")) is not int
        or result["type"] != (2 if reply_to else 1)
        or (reply_to is not None and (result.get("parent_id") != reply_to or identity == reply_to))
        or (reply_to is None and result.get("parent_id", "") != "")
    ):
        raise _unconfirmed_write()
    return identity


def _checked_comments(rows: Iterator[dict]) -> Iterator[dict]:
    for row in rows:
        author, body = row.get("author"), row.get("md_content")
        if (
            not _valid_id(row.get("id"))
            or (author is not None and not isinstance(author, dict))
            or (body is not None and not isinstance(body, str))
        ):
            raise APIError("Invalid discussion comment in GitCode response.")
        yield row


def _project_replies(raw: Any, comment_id: str, per_page: int) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > per_page:
        raise APIError("Invalid GitCode reply page.")
    seen = {comment_id}
    replies = []
    for row in raw:
        identity = row.get("id") if isinstance(row, dict) else None
        if not isinstance(identity, str) or not valid_comment_id(identity) or identity in seen:
            raise APIError("Missing, repeated or unexpected reply ID in GitCode response.")
        # The documented list schema does not echo the parent. If a server
        # includes the write schema's parent_id anyway, never accept a conflict.
        if "parent_id" in row and row["parent_id"] != comment_id:
            raise APIError("GitCode returned a reply for a different parent comment.")
        # The write schema distinguishes top-level comments (1) from replies
        # (2). A GET need not supply this discriminator, but must not contradict it.
        if "type" in row and (type(row["type"]) is not int or row["type"] != 2):
            raise APIError("GitCode returned a non-reply or invalid comment type.")
        hidden, deleted = row.get("is_hide"), row.get("is_deleted")
        if type(hidden) is not int or hidden not in (0, 1) or type(deleted) is not int or deleted not in (0, 1):
            raise APIError("Invalid visibility flags in GitCode reply.")
        author = body = None
        if not (hidden or deleted):
            profile, body = row.get("author"), row.get("md_content")
            author = profile.get("login") if isinstance(profile, dict) else None
            if not _valid_id(author) or not isinstance(body, str):
                raise APIError("Missing or invalid author or Markdown in GitCode reply.")
            try:
                body.encode("utf-8")
            except UnicodeEncodeError:
                raise APIError("Invalid Unicode in GitCode reply Markdown.") from None
        created = row.get("created_at")
        if not _valid_id(created):
            raise APIError("Missing or invalid creation time in GitCode reply.")
        seen.add(identity)
        replies.append(
            {
                "id": identity,
                "author": author,
                "body": body,
                "createdAt": created,
                "hidden": bool(hidden),
                "deleted": bool(deleted),
            }
        )
    return replies


def _display_replies(replies: list[dict]) -> None:
    for row in replies:
        if row["hidden"] or row["deleted"]:
            state = "deleted" if row["deleted"] else "hidden"
            safe_echo(f"{row['id']} [{state}]")
            continue
        safe_echo(f"{row['id']} {row['author']} ({row['createdAt']})")
        # Keep multiline Markdown legible without executing terminal controls.
        text = "".join(ch if ch.isprintable() or ch in "\n\t" else ascii(ch)[1:-1] for ch in row["body"])
        for line in text.split("\n"):
            safe_echo(f"  {line}")


@click.group("discussion", cls=GCSectionGroup, help="Work with GitCode repository discussions.")
def discussion_group() -> None:
    pass


@discussion_group.command(
    "list",
    help="List repository discussions; by default show the most recently updated open ones.",
)
@_REPO
@_LIMIT
@click.option("-s", "--state", type=click.Choice(["open", "closed", "all"]), default="open", show_default=True)
@click.option("-S", "--search", help="Search title and description on GitCode.")
@click.option("-c", "--category", help="Exact GitCode category name.")
@click.option("-A", "--author", help="Exact GitCode author login.")
@click.option("--answered/--no-answered", default=None, help="Filter by answer state (also --answered=false).")
@click.option("-l", "--label", multiple=True, help="Require all named labels; repeat or separate with commas.")
@click.option("--after", help="Start after this GitCode discussion number in the filtered, sorted list.")
@click.option("-w", "--web", is_flag=True, help="Open the unfiltered GitCode discussion list.")
@click.option("--sort", type=click.Choice(["created", "updated"]), default="updated", show_default=True)
@click.option("--order", type=click.Choice(["asc", "desc"]), default="desc", show_default=True)
@_JSON
@_JQ
@_TEMPLATE
@click.pass_context
def list_discussions(
    ctx,
    repo_name,
    limit,
    state,
    search,
    category,
    author,
    answered,
    label,
    after,
    web,
    sort,
    order,
    json_fields,
    jq,
    template,
):
    _validate_fields(json_fields, _LIST_FIELDS)
    labels = {_nonblank(name.strip(), "--label") for group in label for name in group.split(",")}
    if after is not None and not re.fullmatch(r"[1-9][0-9]{0,17}", after):
        raise click.UsageError("--after requires a positive GitCode discussion number.")
    if web and (after or json_fields or jq or template):
        raise click.UsageError("--web cannot be combined with --after or output formatting.")
    owner, repo = _repository(ctx, repo_name)
    url = _web_url(owner, repo)
    if web:
        safe_echo("Opening the unfiltered GitCode discussion list.", err=True)
        open_in_browser(url)
        return
    service = DiscussionService(ctx.obj["app"].client(), owner, repo)
    params = {"sort": "created", "direction": order}
    if search:
        params["search"] = search
    # v5 cannot sort by update time. Scan fully (or fail), then apply the limit, never sort a truncated prefix.
    size = (
        100
        if sort == "updated" or state != "all" or author or category or labels or answered is not None or after
        else min(limit, 100)
    )
    rows = page_rows(partial(service.list_page, **params), size, identity="number")
    matches = _matching(rows, state, category, author, answered, labels)
    if sort == "updated":
        matches = iter(sorted(matches, key=_updated, reverse=order == "desc"))
    result = list(islice(_after(matches, after, "number"), limit))
    for row in result:
        row["url"] = f"{url}/{row['number']}"
    output_result(
        result, json_fields, jq, template, lambda items: safe_echo(format_issue_list(items)) if items else None
    )


discussion_group.add_command(list_discussions, "ls")
set_gc_help(list_discussions, gc_json_fields=list(_LIST_FIELDS))


@discussion_group.command("view", help="Show a discussion by number or GitCode discussion URL.")
@_NUMBER
@_REPO
@click.option("-c", "--comments", is_flag=True, help="Include top-level comments (not nested replies).")
@click.option("--after", help="Include top-level comments after this GitCode comment ID.")
@click.option("-w", "--web", is_flag=True, help="Open the discussion in a browser.")
@_LIMIT
@click.option("--order", type=click.Choice(["oldest", "newest"]), default="newest", show_default=True)
@_JSON
@_JQ
@_TEMPLATE
@click.pass_context
def view_discussion(ctx, number, repo_name, comments, after, web, limit, order, json_fields, jq, template):
    repo_name, number = _target(ctx, repo_name, number)
    if after is not None and not valid_comment_id(after):
        raise click.UsageError("--after requires a literal GitCode comment ID.")
    comments = comments or after is not None or (json_fields and "comments" in map(str.strip, json_fields.split(",")))
    _validate_fields(json_fields, (*_VIEW_FIELDS, "comments") if comments else _VIEW_FIELDS)
    if web and (after or json_fields or jq or template):
        raise click.UsageError("--web cannot be combined with --after or output formatting.")
    owner, repo = _repository(ctx, repo_name)
    url = f"{_web_url(owner, repo)}/{number}"
    if web:
        open_in_browser(url)
        return
    service = DiscussionService(ctx.obj["app"].client(), owner, repo)
    raw = service.get(number)
    if not isinstance(raw, dict) or raw.get("number") != number:
        raise APIError("GitCode did not return the requested discussion number.")
    row = _project(raw)
    row["url"] = url
    if comments:
        fetch = partial(service.comments_page, number, order="time_asc" if order == "oldest" else "time_desc")
        checked = _checked_comments(page_rows(fetch, 100 if after else min(limit, 100)))
        row["comments"] = list(islice(_after(checked, after, "id"), limit))

    def display(item: dict) -> None:
        safe_echo(format_issue_detail(item))
        for entry in item.get("comments", []):
            safe_echo(f"\n{(entry.get('author') or {}).get('login', '')}: {entry.get('md_content') or ''}")

    output_result(row, json_fields, jq, template, display)


set_gc_help(view_discussion, gc_json_fields=[*_VIEW_FIELDS, "comments"])


@discussion_group.command("replies", help="List one page of replies to an explicit repository discussion comment.")
@click.argument("number", type=click.IntRange(min=1))
@click.argument("comment_id")
@_REPO
@click.option("--page", type=click.IntRange(min=1), default=1, show_default=True)
@click.option("--per-page", type=click.IntRange(1, MAX_REPLY_PAGE), default=20, show_default=True)
@_JSON
@click.pass_context
def list_replies(ctx, number, comment_id, repo_name, page, per_page, json_fields):
    _validate_fields(json_fields, _REPLY_FIELDS)
    if not valid_comment_id(comment_id):
        raise click.UsageError("Provide the literal GitCode comment ID, not a URL or encoded path.")
    service = _service(ctx, repo_name)
    replies = _project_replies(
        service.replies_page(number, comment_id, page=page, per_page=per_page), comment_id, per_page
    )
    if json_fields is None:
        _display_replies(replies)
    else:
        # Escape terminal controls (including C1 and bidi) on the wire,
        # without rewriting the Markdown that a JSON consumer will decode.
        fields = [field.strip() for field in json_fields.split(",")]
        selected = [{field: row[field] for field in fields} for row in replies]
        safe_echo(json.dumps(selected, ensure_ascii=True, indent=2))


set_gc_help(list_replies, gc_json_fields=list(_REPLY_FIELDS))


class _DiscussionWrite(GCSectionCommand):
    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        try:
            return super().parse_args(ctx, args)
        except click.NoSuchOption as exc:
            if exc.option_name in {"-l", "--label", "--add-label", "--remove-label"}:
                raise click.UsageError(
                    "GitCode v5 cannot write discussion labels. Use the GitCode website to manage labels; "
                    "no changes were submitted."
                ) from None
            raise


@discussion_group.command("create", cls=_DiscussionWrite, help="Create a discussion in an existing GitCode category.")
@_REPO
@click.option("-t", "--title", required=True)
@click.option("-c", "--category", required=True, help="Existing category name (not a slug).")
@_BODY
@_BODY_FILE
@click.pass_context
def create_discussion(ctx, repo_name, title, category, body, body_file):
    text = _body(body, body_file)
    title, category = _nonblank(title, "--title"), _nonblank(category, "--category")
    result = _service(ctx, repo_name).create(title, text, category)
    confirmed = _confirm_discussion(result, title=title, body=text, category=category)
    safe_echo(f"Created discussion #{confirmed}")


@discussion_group.command("edit", cls=_DiscussionWrite, help="Update only the supplied title, body or category.")
@_NUMBER
@_REPO
@click.option("-t", "--title")
@click.option("-c", "--category")
@_BODY
@_BODY_FILE
@click.pass_context
def edit_discussion(ctx, number, repo_name, title, category, body, body_file):
    repo_name, number = _target(ctx, repo_name, number)
    text = _body(body, body_file) if body is not None or body_file is not None else None
    if title is not None:
        _nonblank(title, "--title")
    if category is not None:
        _nonblank(category, "--category")
    if title is None and category is None and text is None:
        raise click.UsageError("Provide --title, --category, --body or --body-file.")
    result = _service(ctx, repo_name).edit(number, title, text, category)
    confirmed = _confirm_discussion(result, title=title, body=text, category=category, expected=number)
    safe_echo(f"Updated discussion #{confirmed}")


@discussion_group.command(
    "comment",
    help="Comment on a discussion, or reply to, edit or delete a verified top-level "
    "comment with --comment-id or a URL ending in #discussioncomment-ID.",
)
@_NUMBER
@_REPO
@_BODY
@_BODY_FILE
@click.option("--comment-id", help="GitCode top-level comment ID in this discussion.")
@click.option("--edit", is_flag=True, help="Replace the selected comment's Markdown.")
@click.option("--delete", is_flag=True, help="Delete the selected comment.")
@click.option("--yes", is_flag=True, help="Skip the delete confirmation.")
@click.pass_context
def comment_discussion(ctx, number, repo_name, body, body_file, comment_id, edit, delete, yes):
    if "#discussioncomment-" in number:
        if comment_id is not None or not number.startswith("https://"):
            raise click.UsageError("Use one comment target: a comment URL or NUMBER --comment-id ID.")
        number, comment_id = number.split("#discussioncomment-", 1)
    repo_name, number = _target(ctx, repo_name, number)
    if comment_id is not None and not valid_comment_id(comment_id):
        raise click.UsageError("Provide a literal GitCode comment ID.")
    if (edit or delete) and not comment_id:
        raise click.UsageError("A comment URL or --comment-id is required for --edit or --delete.")
    if yes and not delete:
        raise click.UsageError("--yes requires --delete.")
    if delete and comment_id:
        if edit or body is not None or body_file is not None:
            raise click.UsageError("--delete cannot be combined with --edit, --body or --body-file.")
        owner, repo = _repository(ctx, repo_name)
        if not yes:
            confirm(f"Delete comment {comment_id} on {owner}/{repo} discussion #{number}?", abort=True)
        service = DiscussionService(ctx.obj["app"].client(), owner, repo)
        if service.delete_comment(number, comment_id) != "":
            raise _unconfirmed_write()
        safe_echo(f"Deleted comment {comment_id} on discussion #{number}")
        return
    text = _body(body, body_file)
    service = _service(ctx, repo_name)
    parent_id = _discussion_id(service, number)
    if edit and comment_id:
        result = service.edit_comment(number, comment_id, text)
        if _confirm_comment(result, discussion_id=parent_id, body=text) != comment_id:
            raise _unconfirmed_write()
        safe_echo(f"Updated comment {comment_id} on discussion #{number}")
        return
    if comment_id:
        result = service.reply(number, comment_id, text)
        confirmed = _confirm_comment(result, discussion_id=parent_id, body=text, reply_to=comment_id)
        safe_echo(f"Created reply {confirmed} on discussion #{number}")
        return
    result = service.comment(number, text)
    confirmed = _confirm_comment(result, discussion_id=parent_id, body=text)
    safe_echo(f"Created comment {confirmed} on discussion #{number}")
