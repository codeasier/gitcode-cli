"""Local filters over documented GitCode search fields, applied before --limit."""

from __future__ import annotations

import operator
import re
from datetime import date

import click

from ..repo import resolve_repo


def values(items):
    parts = {part.strip().casefold() for item in items for part in item.split(",")}
    if "" in parts:
        raise click.UsageError("Search filter values cannot be empty.")
    return parts


def repositories(items):
    return {"/".join(resolve_repo(part)) for part in values(items)}


def _comparison(raw, convert):
    try:
        if ".." in raw:
            left, right = raw.split("..")
            low = None if left == "*" else convert(left)
            high = None if right == "*" else convert(right)
            if low is None and high is None or low is not None and high is not None and low > high:
                raise ValueError
            return lambda value: (low is None or value >= low) and (high is None or value <= high)
        match = re.fullmatch(r"(>=|<=|>|<|=)?(.+)", raw)
        if not match:
            raise ValueError
        target = convert(match[2])
        compare = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt, "=": operator.eq}
        return lambda value: compare[match[1] or "="](value, target)
    except ValueError:
        raise click.UsageError("Expected a value, comparison or inclusive range (e.g. >=5 or 2025-01-01..*).") from None


def _count(text):
    if not re.fullmatch("[0-9]+", text):
        raise ValueError
    return int(text)


def _date(text):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError
    return date.fromisoformat(text)


def _labels(row):
    labels = row.get("labels")
    if labels is None:
        return set()
    if not isinstance(labels, list):
        return None
    names = set()
    for item in labels:
        name = item.get("name") if isinstance(item, dict) else item
        if not isinstance(name, str):
            return None
        names.add(name.casefold())
    return names


def _scope(row, owners, repos):
    if not (owners or repos):
        return True
    path = row.get("fullName") or (row.get("repository") or {}).get("nameWithOwner")
    if not isinstance(path, str) or "/" not in path:
        return False
    path = path.casefold()
    return (not owners or path.rsplit("/", 1)[0] in owners) and (not repos or path in repos)


def _pull(item, row, options):
    if options.get("author"):
        author = item.get("author")
        login = author.get("username") if isinstance(author, dict) else None
        if not isinstance(login, str) or login.casefold() != options["author"].casefold():
            return False
    for key, field in (("head", "headRefName"), ("base", "baseRefName")):
        if options.get(key) and row[field] != options[key]:
            return False
    if options.get("merged") and row["state"] != "MERGED":
        return False
    if options.get("state"):
        states = {"OPEN"} if options["state"] == "open" else {"MERGED", "CLOSED"}
        return row["state"] in states
    return True


def _ranges(row, counts, dates):
    for field, compare in counts.items():
        if type(row[field]) is not int or not compare(row[field]):
            return False
    for field, compare in dates.items():
        try:
            if not isinstance(row[field], str) or not compare(_date(row[field][:10])):
                return False
        except ValueError:
            return False
    return True


def local_filter(
    project,
    resource,
    query,
    *,
    owner=(),
    repo=(),
    label=(),
    no_label=False,
    visibility=(),
    license=(),
    match=(),
    **options,
):
    """Compile input before any request. Unknown fields cannot satisfy a filter."""
    owners, repos, labels = values(owner), repositories(repo), values(label)
    visibilities, licenses = values(visibility), values(license)
    fields = values(match)
    allowed = {"name", "description"} if resource == "repositories" else {"title", "body"}
    if fields and not query:
        raise click.UsageError("--match requires a search keyword.")
    if fields - allowed:
        raise click.UsageError("Supported --match fields: " + ", ".join(sorted(allowed)))
    if no_label and labels:
        raise click.UsageError("Use only one of --label and --no-label.")
    if visibilities - {"public", "private", "internal"}:
        raise click.UsageError("Expected --visibility public, private or internal.")
    if (options.get("author") or "").startswith("@"):
        raise click.UsageError("Use an explicit GitCode login for --author.")
    if any(isinstance(value, str) and not value.strip() for value in options.values()):
        raise click.UsageError("Search filter values cannot be empty.")
    counts = {
        field: _comparison(options[key], _count)
        for key, field in (("stars", "stargazersCount"), ("forks", "forksCount"), ("comments", "commentsCount"))
        if options.get(key) is not None
    }
    dates = {
        key + "At": _comparison(options[key], _date) for key in ("created", "updated") if options.get(key) is not None
    }
    if not (owners or repos or labels or no_label or visibilities or licenses or fields or any(options.values())):
        return None

    def matches(item):
        row = project(item)
        if fields and not any(isinstance(row[key], str) and query.casefold() in row[key].casefold() for key in fields):
            return False
        if labels or no_label:
            names = _labels(row) if "labels" in item else None
            if names is None or (no_label and names) or not labels <= names:
                return False
        if licenses and (not isinstance(row["license"], str) or row["license"].casefold() not in licenses):
            return False
        if visibilities and row["visibility"] not in visibilities:
            return False
        if options.get("archived") and row["isArchived"] is not True:
            return False
        return _scope(row, owners, repos) and _pull(item, row, options) and _ranges(row, counts, dates)

    return matches
