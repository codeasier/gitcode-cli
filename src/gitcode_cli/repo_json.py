"""Project one GitCode repository response without additional API calls."""

from __future__ import annotations

from typing import Any

from .adapters.repos import repository_topics
from .json_projection import json_number, repo_is_archived, repo_name_with_owner


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _flag(row: dict, *keys: str) -> bool | None:
    # GitCode documents integer flags, but examples also use JSON booleans.
    values = [row[key] for key in keys if row.get(key) is not None]
    if not values or any(type(v) not in (bool, int) or v not in (0, 1) or v != values[0] for v in values):
        return None
    return bool(values[0])


def _visibility(row: dict) -> tuple[str | None, bool | None]:
    possible = {"public", "private", "internal"}
    label = row.get("visibility")
    if label is not None:
        if not isinstance(label, str) or label.lower() not in possible:
            return None, None
        possible = {label.lower()}
    for key in ("public", "private", "internal"):
        if row.get(key) is None:
            continue
        value = _flag(row, key)
        if value is None:
            return None, None
        if value:
            possible.intersection_update({key})
        else:
            possible.discard(key)
    if not possible:
        return None, None
    if len(possible) == 1:
        visibility = possible.pop()
        return visibility.upper(), visibility == "private"
    return None, False if "private" not in possible else None


def _owner(row: dict) -> dict | None:
    owner = row.get("owner") or row.get("namespace")
    if isinstance(owner, str):
        owner = {"login": owner}
    if not isinstance(owner, dict) or not owner:
        return None
    login = _text(owner.get("login")) or _text(owner.get("username")) or _text(owner.get("path"))
    return {
        "id": owner.get("id"),
        "is_bot": _flag(owner, "is_bot"),
        "login": login,
        "name": _text(owner.get("name")) or login,
    }


def _organization(row: dict) -> bool | None:
    namespace = row.get("namespace")
    if not isinstance(namespace, dict):
        return None
    kind = _text(namespace.get("type")) or _text(namespace.get("kind"))
    if kind:
        return {"user": False, "group": True, "organization": True, "enterprise": True}.get(kind.lower())
    return None


def _permissions(row: dict) -> tuple[bool | None, str | None]:
    permissions = row.get("permission", row.get("permissions"))
    if not isinstance(permissions, dict):
        return None, None
    admin = _flag(permissions, "admin")
    # A positive pull bit alone does not exclude stronger permissions.
    for bit, role in (("admin", "ADMIN"), ("push", "WRITE"), ("pull", "READ")):
        value = _flag(permissions, bit)
        if value is None:
            break
        if value:
            return admin, role
    return admin, None


def _license_info(value: object) -> dict | None:
    if isinstance(value, dict):
        fields = {
            "name": _text(value.get("name")),
            "key": _text(value.get("key")),
            "spdxId": _text(value.get("spdx_id")),
        }
        return {key: val for key, val in fields.items() if val} or None
    # GitCode license strings can be provider-specific template names.
    return {"name": value} if _text(value) else None


def _parent(row: dict) -> dict | None:
    parent = row.get("parent")
    nested = repo_name_with_owner(parent) if isinstance(parent, dict) else None
    flat = repo_name_with_owner({"full_name": row.get("parentfull_name")})
    if (nested and flat and nested != flat) or _flag(row, "fork") is False:
        return None
    name = nested or flat
    return {"nameWithOwner": name} if name else None


def project_repository(item: dict) -> dict[str, Any]:
    visibility, private = _visibility(item)
    admin, permission = _permissions(item)
    watched = _flag(item, "watched")
    watchers = json_number(item.get("watchers_count"))
    forks = json_number(item.get("forks_count"))
    branch = _text(item.get("default_branch"))
    language = _text(item.get("language"))
    labels = repository_topics(item)
    settings = item.get("merge_request_setting")
    settings = settings if isinstance(settings, dict) else item
    disable_squash = _flag(settings, "disable_squash_merge")
    # The English detail and list examples both use "start" / "close".
    archived = repo_is_archived(item, from_list=True)
    return {
        "id": item.get("id"),
        "name": item.get("name"),
        "nameWithOwner": repo_name_with_owner(item),
        "description": item.get("description"),
        "isPrivate": private,
        "visibility": visibility,
        "defaultBranch": branch,
        "homepage": item.get("homepage"),
        "isFork": _flag(item, "fork"),
        "isArchived": archived,
        "stargazers": item.get("stargazers_count"),
        "forks": forks,
        "openIssues": json_number(item.get("open_issues_count")),
        "license": item.get("license"),
        "owner": _owner(item),
        "url": item.get("html_url") or item.get("web_url"),
        "createdAt": item.get("created_at"),
        "updatedAt": item.get("updated_at"),
        "pushedAt": item.get("pushed_at"),
        "defaultBranchRef": {"name": branch} if branch else None,
        "homepageUrl": item.get("homepage"),
        "forkCount": forks,
        "primaryLanguage": {"name": language} if language else None,
        "repositoryTopics": [{"name": label} for label in labels] if labels is not None else None,
        "sshUrl": item.get("ssh_url_to_repo") or item.get("ssh_url"),
        "hasIssuesEnabled": _flag(item, "has_issues", "has_issue"),
        "hasWikiEnabled": _flag(item, "has_wiki"),
        "parent": _parent(item),
        "archivedAt": _text(item.get("archived_at")) if archived is not False else None,
        "deleteBranchOnMerge": _flag(settings, "delete_source_branch_when_merged"),
        "hasDiscussionsEnabled": _flag(item, "has_discussion"),
        "isEmpty": _flag(item, "empty_repo"),
        "isInOrganization": _organization(item),
        "isMirror": _flag(item, "mirror", "is_mirror"),
        "isTemplate": _flag(item, "is_template"),
        "licenseInfo": _license_info(item.get("license")),
        "squashMergeAllowed": None if disable_squash is None else not disable_squash,
        "viewerCanAdminister": admin,
        "viewerHasStarred": _flag(item, "starred"),
        "viewerPermission": permission,
        "viewerSubscription": None if watched is None else ("SUBSCRIBED" if watched else "UNSUBSCRIBED"),
        "watchers": {"totalCount": watchers} if watchers is not None else None,
    }


# Keep --help, bare --json and the two projections in lockstep.
REPOSITORY_FIELDS = list(project_repository({}))
