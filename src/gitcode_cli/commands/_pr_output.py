"""Project verified GitCode PR fields and load explicitly selected view collections."""

from __future__ import annotations

from ..errors import APIError
from ..json_projection import json_number, project_pr
from ._created_output import PR_FIELDS

SUMMARY_FIELDS = sorted(
    {
        *PR_FIELDS,
        "additions",
        "closed",
        "closedAt",
        "deletions",
        "fullDatabaseId",
        "headRepository",
        "headRepositoryOwner",
        "id",
        "isCrossRepository",
        "isDraft",
        "mergeable",
        "mergedBy",
    }
)
COLLECTIONS = {"changedFiles", "closingIssuesReferences", "comments", "commits", "files"}
VIEW_FIELDS = sorted([*SUMMARY_FIELDS, *COLLECTIONS])


def selected_collections(service, owner, repo, fields, rows, issue_projection):
    """Only fan out on explicit collection selections; share reads across status groups."""
    wanted = COLLECTIONS.intersection(fields)
    if not wanted:
        return
    numbers = {json_number(row.get("number")) for row in rows}
    if len(numbers) > 30 or None in numbers or 0 in numbers:
        raise APIError("Collection fields require at most 30 distinct, numbered PRs. Narrow the list or use pr view.")
    cache = {}
    for row in rows:
        number = json_number(row.get("number"))
        if number not in cache:
            result = {}
            view_collections(service, owner, repo, number, wanted, result)
            if "comments" in wanted:
                result["comments"] = service.list_comments(owner, repo, number) or []
            if "closingIssuesReferences" in wanted:
                issues = service.list_issues(owner, repo, number) or []
                result["closingIssuesReferences"] = [issue_projection(issue) for issue in issues]
            cache[number] = result
        row.update(cache[number])


def pr_url(owner: str, repo: str, number: int) -> str:
    return f"https://gitcode.com/{owner}/{repo}/merge_requests/{number}"


def creation_url(owner, repo, item):
    if not isinstance(item, dict):
        return "Created pull request"
    projected = project_pr(item)
    number = projected["number"]
    if projected["url"] and projected["url"].isprintable():
        return projected["url"]
    return pr_url(owner, repo, number) if number else "Created pull request"


def with_creation_url(owner, repo, item):
    if isinstance(item, dict) and json_number(item.get("number")) and not project_pr(item)["url"]:
        return {**item, "html_url": creation_url(owner, repo, item)}
    return item


def comment_url(owner, repo, number, item):
    url = pr_url(owner, repo, number)
    supplied = item.get("html_url") if isinstance(item, dict) else None
    if isinstance(supplied, str) and supplied.startswith(url + "#") and supplied.isprintable():
        return supplied
    return url


def _repository(item, side):
    ref = item.get(side)
    repo = ref.get("repo") if isinstance(ref, dict) else None
    return repo if isinstance(repo, dict) else {}


def _repository_fields(item):
    head, base = _repository(item, "head"), _repository(item, "base")
    full = head.get("full_path") or head.get("full_name")
    owner = head.get("owner")
    namespace = head.get("namespace")
    login = namespace.get("path") if isinstance(namespace, dict) else None
    if isinstance(full, str) and full.count("/") == 1:
        login = full.split("/")[0]
    if not login and isinstance(owner, dict):
        login = owner.get("login")
    name = head.get("path") or head.get("name")
    if not name and isinstance(full, str):
        name = full.rsplit("/", 1)[-1]
    source = json_number(head.get("id") or item.get("source_project_id"))
    target = json_number(base.get("id") or item.get("project_id"))
    cross = source != target if source and target else item.get("from_forked_project")
    return {
        "headRepository": {"name": name, "id": source} if name or source else None,
        "headRepositoryOwner": {"login": login} if isinstance(login, str) and login else None,
        "isCrossRepository": cross if type(cross) is bool else None,
    }


def summary(item):
    result = project_pr(item)
    state = result["state"]
    mergeable = item.get("mergeable")
    merged_by = item.get("merged_by")
    refs = item.get("diff_refs")
    if isinstance(refs, dict):
        for side in ("head", "base"):
            oid = refs.get(f"{side}_sha")
            if isinstance(oid, str) and oid:
                result[f"{side}RefOid"] = result.get(f"{side}RefOid") or oid
    result.update(
        _repository_fields(item),
        isDraft=result["draft"],
        fullDatabaseId=json_number(item.get("id")),
        closed={"OPEN": False, "CLOSED": True, "MERGED": True}.get(state),
        mergeable="MERGEABLE" if mergeable is True else "CONFLICTING" if mergeable is False else "UNKNOWN",
        additions=json_number(item.get("added_lines", item.get("additions"))),
        deletions=json_number(item.get("removed_lines", item.get("deletions"))),
        mergedBy={"login": merged_by["login"]} if isinstance(merged_by, dict) and merged_by.get("login") else None,
    )
    return result


def _commit(item):
    nested = item.get("commit")
    data = nested if isinstance(nested, dict) else item
    message = data.get("message")
    header, _, body = message.partition("\n") if isinstance(message, str) else (None, "", None)
    return {
        "oid": item.get("sha") or item.get("id"),
        "messageHeadline": header,
        "messageBody": body.lstrip("\n") if body else body,
    }


def view_collections(service, owner, repo, number, fields, result):
    if "commits" in fields:
        rows = service.list_commits(owner, repo, number)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise APIError("Cannot read pull request commits.")
        result["commits"] = [_commit(row) for row in rows]
    totals = {key for key in ("additions", "deletions") if key in fields and result.get(key) is None}
    if not (totals or fields.intersection({"files", "changedFiles"})):
        return
    rows = service.list_files(owner, repo, number)
    if not isinstance(rows, list):
        raise APIError("Cannot read changed files.")
    files = []
    for row in rows:
        path = (row.get("filename") or row.get("new_path") or row.get("path")) if isinstance(row, dict) else None
        if not isinstance(path, str) or not path:
            raise APIError("Changed file response has no filename.")
        files.append(
            {
                "path": path,
                "additions": json_number(row.get("additions")),
                "deletions": json_number(row.get("deletions")),
            }
        )
    result.update(files=files, changedFiles=len(files))
    for key in totals:
        if all(row[key] is not None for row in files):
            result[key] = sum(row[key] for row in files)
