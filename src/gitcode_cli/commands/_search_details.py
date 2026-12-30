"""Filters that require repository detail or fields absent from the global indexes."""

from __future__ import annotations

import re

import click

from ..adapters.repos import repository_topics
from ..errors import APIError
from ..json_projection import project_issue, project_pr, repo_is_archived
from ..repo import resolve_repo
from ._search_filters import _comparison, _count, _date, values


def _topics(details, filters):
    required = values(filters.pop("topic"))
    raw = filters.pop("number_topics")
    count = _comparison(raw, _count) if raw is not None else None
    if not required and not count:
        return None

    def matches(item):
        names = repository_topics(item)
        if names is None:
            names = repository_topics(details.get(item.get("full_name"), "repositories"))
        if names is None:
            raise APIError("Cannot verify GitCode repository project labels.")
        return required <= {name.casefold() for name in names} and (not count or count(len(names)))

    return matches


def _assigned(row, options):
    if not options.get("assignee") and not options.get("no_assignee"):
        return True
    if "assignees" not in row and "assignee" not in row:
        raise APIError("Cannot verify assignees from GitCode detail.")
    actors = row.get("assignees")
    if actors is None:
        actors = [row["assignee"]] if row.get("assignee") is not None else []
    if not isinstance(actors, list) or not all(isinstance(a, dict) and isinstance(a.get("login"), str) for a in actors):
        raise APIError("Malformed GitCode assignees.")
    return (
        not actors
        if options.get("no_assignee")
        else any(a["login"].casefold() == options["assignee"].casefold() for a in actors)
    )


def _milestone(row, options):
    if not options.get("milestone") and not options.get("no_milestone"):
        return True
    if "milestone" not in row:
        raise APIError("Cannot verify the milestone from GitCode detail.")
    milestone = row["milestone"]
    if options.get("no_milestone"):
        return milestone is None
    return isinstance(milestone, dict) and milestone.get("title") == options["milestone"]


def _detail_matches(row, options, dates, resource):
    if options.get("author"):
        user = row.get("user") or row.get("author")
        login = user.get("login") if isinstance(user, dict) else None
        if not isinstance(login, str) or login.casefold() != options["author"].casefold():
            return False
    if options.get("draft"):
        draft = project_pr(row)["draft"]
        if draft is None:
            raise APIError("Cannot verify the draft marker from GitCode detail.")
        if not draft:
            return False
    closed = row.get("closed_at") or row.get("closed__at")
    if resource == "issues":
        closed = closed or row.get("finished_at")
    for key, compare in dates.items():
        value = closed if key == "closed" else row.get("merged_at")
        if not value:
            return False
        try:
            if not compare(_date(str(value)[:10])):
                return False
        except ValueError:
            raise APIError("Invalid GitCode detail date.") from None
    return _assigned(row, options) and _milestone(row, options)


def _repository_matches(row, options):
    if options.get("archived") and repo_is_archived(row, from_list=True) is not True:
        return False
    if options.get("language"):
        language = row.get("language")
        if not isinstance(language, str) or language.casefold() != options["language"].casefold():
            return False
    if options["visibility"]:
        flags = {key for key in ("private", "public", "internal") if row.get(key) is True}
        if len(flags) != 1:
            raise APIError("Cannot verify repository visibility.")
        return bool(flags & options["visibility"])
    return True


def _participation(details, path, resource, number, row, options):
    commenter = options.get("commenter")
    involves = options.get("involves")
    if not commenter and not involves:
        return True
    mentioned = mention_filter(involves) if involves else lambda _: False
    comment_hit = not commenter
    involved = not involves
    unknown = False
    if involves:
        creator = row.get("user") or row.get("author")
        login = creator.get("login") if isinstance(creator, dict) else None
        involved = (isinstance(login, str) and login.casefold() == involves.casefold()) or mentioned(row)
        unknown = not login or ("assignee" not in row and "assignees" not in row)
        if not involved and ("assignee" in row or "assignees" in row):
            involved = _assigned(row, {"assignee": involves})
        if involved and comment_hit:
            return True
    for comment in details.comments(path, resource, number):
        user = comment.get("user")
        login = user.get("login") if isinstance(user, dict) else None
        if not isinstance(login, str) or not login:
            raise APIError("Cannot verify comment author login.")
        if commenter and login.casefold() == commenter.casefold():
            comment_hit = True
        if involves and (login.casefold() == involves.casefold() or mentioned(comment)):
            involved = True
        if involved and comment_hit:
            return True
    if comment_hit and not involved and unknown:
        raise APIError("Cannot exclude involvement: missing creator or assignee information.")
    return False


def _scoped(details, resource, targets, options, listed):
    if not targets:
        raise click.UsageError("Detail filters require an explicit --repo OWNER/REPO.")
    if options.get("assignee") and options.get("no_assignee"):
        raise click.UsageError("--assignee conflicts with --no-assignee.")
    if options.get("milestone") and options.get("no_milestone"):
        raise click.UsageError("--milestone conflicts with --no-milestone.")
    if any(isinstance(v, str) and not v.strip() for v in options.values()):
        raise click.UsageError("Detail filters cannot be empty.")
    if any((options.get(k) or "").startswith("@") for k in ("author", "assignee")):
        raise click.UsageError("Supply an explicit GitCode login.")
    for key in ("commenter", "involves"):
        if options.get(key) and not re.fullmatch(r"[\w.-]+", options[key]):
            raise click.UsageError(f"Use --{key} LOGIN without @.")
    dates = {key: _comparison(options[key], _date) for key in ("closed", "merged_at") if options.get(key)}
    options["visibility"] = values(options.get("visibility", ()))
    if options["visibility"] - {"private", "public", "internal"}:
        raise click.UsageError("Expected public, private or internal visibility.")
    repo_filters = {"language", "visibility", "archived"}
    check_repo = any(options.get(k) for k in repo_filters)
    check_detail = any(v for k, v in options.items() if k not in repo_filters and k != "commenter")
    allowed = {}
    paths = {}
    for value in targets:
        for raw in value.split(","):
            if not raw.strip():
                raise click.UsageError("Empty --repo.")
            path = "/".join(resolve_repo(raw.strip()))
            paths[path.casefold()] = path

    def matches(item):
        if resource == "issues":
            repo = item.get("repository")
            path = repo.get("full_name") if isinstance(repo, dict) else None
            number = item.get("number")
        else:
            path, number = item.get("path_with_namespace"), item.get("iid")
        if not isinstance(path, str) or path.casefold() not in paths:
            return False
        path = paths[path.casefold()]
        if check_repo:
            if path not in allowed:
                allowed[path] = _repository_matches(details.get(path, "repositories"), options)
            if not allowed[path]:
                return False
        if not check_detail:
            item["_detail"] = {}
            return _participation(details, path, resource, number, item, options)
        detail = item if listed else details.get(path, resource, number)
        if not _detail_matches(detail, options, dates, resource):
            return False
        if not _participation(details, path, resource, number, detail, options):
            return False
        projected = project_pr(detail) if resource == "pulls" else project_issue(detail)
        item["_detail"] = {
            "author": projected.get("author"),
            "closedAt": projected.get("closedAt") or detail.get("finished_at") or detail.get("closed__at"),
            "isDraft": projected.get("draft"),
        }
        return True

    return matches


def detail_filter(details, resource, filters, targets, *, listed=False):
    if resource == "repositories":
        return _topics(details, filters)
    keys = [
        "commenter",
        "involves",
        "assignee",
        "no_assignee",
        "milestone",
        "no_milestone",
        "draft",
        "merged_at",
        "closed",
        "language",
        "visibility",
        "archived",
    ]
    if resource == "issues":
        keys.append("author")
    options = {key: filters.pop(key) for key in keys if key in filters}
    requested = any(isinstance(value, str) or value for value in options.values())
    return _scoped(details, resource, targets, options, listed) if requested else None


def mention_filter(login):
    if not re.fullmatch(r"[\w.-]+", login):
        raise click.UsageError("Use --mentions LOGIN without @.")
    pattern = re.compile(rf"(?<![\w.-])@{re.escape(login)}(?![\w-]|\.\w)", re.IGNORECASE)
    return lambda row: any(
        isinstance(row.get(k), str) and pattern.search(row[k]) for k in ("title", "body", "description")
    )
