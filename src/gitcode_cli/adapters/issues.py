from __future__ import annotations

import re
from typing import Any

import click

from ..client import GitCodeClient
from ..config import valid_login
from ..errors import APIError, GCError
from ..services import IssueService, UserService
from ..services.issue_status import status as repository_issue_status
from ._current_user import resolve_me
from .base import AdapterActionResult
from .capabilities import capability_message, unsupported
from .issue_actions import IssueUploads, verify_issue


def _normalize_multi_values(values: tuple[str, ...] | None) -> str | None:
    if not values:
        return None
    return ",".join(values)


def _normalize_labels(labels: tuple[str, ...] | None) -> tuple[str, ...] | None:
    if not labels:
        return None
    normalized = tuple(dict.fromkeys(part.strip() for label in labels for part in label.split(",") if part.strip()))
    return normalized or None


def issue_type_name(item: dict) -> str | None:
    detail = item.get("issue_type_detail")
    title = detail.get("title") if isinstance(detail, dict) else None
    value = title or item.get("issue_type")
    return value if isinstance(value, str) and value else None


def reaction_groups(service: IssueService, owner: str, repo: str, number: str) -> list[dict]:
    types = {
        "like": "THUMBS_UP",
        "dislike": "THUMBS_DOWN",
        "smile": "LAUGH",
        "party": "HOORAY",
        "confused": "CONFUSED",
        "love": "HEART",
        "rocket": "ROCKET",
        "eyes": "EYES",
    }
    counts = dict.fromkeys(types.values(), 0)
    for row in service.list_reactions(owner, repo, number):
        name = row.get("emoji_name")
        if not isinstance(name, str) or name not in types:
            raise APIError("Unrecognized issue reaction; no partial totals were printed.")
        counts[types[name]] += 1
    return [{"content": key, "users": {"totalCount": count}} for key, count in counts.items()]


def validate_mention(value: str | None) -> None:
    if value is not None and not valid_login(value.removeprefix("@")):
        raise click.UsageError("--mention expects a GitCode login or @me.")


def _mention_pattern(value: str | None) -> re.Pattern[str] | None:
    if value is None:
        return None
    login = value.removeprefix("@")
    validate_mention(value)
    return re.compile(rf"(?<![\w.@+-])@{re.escape(login)}(?![\w-]|\.[\w-])", re.IGNORECASE)


def _mentions(item: dict, pattern: re.Pattern[str] | None) -> bool:
    return pattern is None or any(
        isinstance(text, str) and pattern.search(text)
        for text in (item.get("title"), item.get("body") or item.get("description"))
    )


def _apply_search(params: dict, search: str | None) -> set[str]:
    """Translate known repository qualifiers and return the filters that require local checks."""
    local: set[str] = set()
    words = []
    tokens = (search or "").split()
    for word in tokens:
        if word in {"sort:created-asc", "sort:created-desc", "sort:updated-asc", "sort:updated-desc"}:
            params["sort"], params["direction"] = word[5:].split("-")
        elif word == "no:milestone":
            if params["milestone"] not in (None, "none"):
                raise click.UsageError("no:milestone conflicts with --milestone.")
            params["milestone"] = "none"
        elif word in {"no:assignee", "no:label"}:
            local.add(word)
        else:
            words.append(word)
    if len(words) != len(tokens):
        params["search"] = " ".join(words) or None
    return local


def _assignee_values(value: str | tuple[str, ...] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    names = _normalize_labels((value,) if isinstance(value, str) else value)
    if not names or any(name.startswith("@") and name != "@me" for name in names):
        raise click.UsageError("Specify GitCode logins or @me as assignees.")
    return names


def _extract_label_names(issue: dict[str, Any] | None) -> list[str]:
    labels = issue.get("labels") if isinstance(issue, dict) else None
    if not labels:
        return []
    if isinstance(labels, str):
        return [part.strip() for part in labels.split(",") if part.strip()]

    names: list[str] = []
    if isinstance(labels, list):
        for label in labels:
            if isinstance(label, dict):
                name = label.get("name") or label.get("title")
                if name:
                    names.append(str(name))
            elif label:
                names.append(str(label))
    return names


def _extract_assignee_names(issue: dict[str, Any] | None) -> list[str]:
    assignees = issue.get("assignees") if isinstance(issue, dict) else None
    if isinstance(assignees, str):
        return [part.strip() for part in assignees.split(",") if part.strip()]
    if isinstance(assignees, list):
        names: list[str] = []
        for assignee in assignees:
            if isinstance(assignee, dict):
                name = _extract_login(assignee)
                if name:
                    names.append(name)
            elif assignee:
                names.append(str(assignee))
        return names

    assignee = issue.get("assignee") if isinstance(issue, dict) else None
    if isinstance(assignee, str):
        return [part.strip() for part in assignee.split(",") if part.strip()]
    if isinstance(assignee, dict):
        name = _extract_login(assignee)
        return [name] if name else []
    return []


def _label_names_for_removal(issue: Any) -> list[str]:
    """Do not mistake an incomplete response for an Issue with no labels."""
    if not isinstance(issue, dict) or not isinstance(issue.get("labels"), (list, str)):
        raise ValueError("Issue response has missing or malformed labels")
    labels = issue["labels"]
    if isinstance(labels, str):
        return [name.strip() for name in labels.split(",") if name.strip()]
    names: list[str] = []
    for label in labels:
        name = (label.get("name") or label.get("title")) if isinstance(label, dict) else label
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Issue response has a malformed label name")
        names.append(name.strip())
    return names


def _matches_all_labels(issue: dict[str, Any], labels: tuple[str, ...] | None) -> bool:
    if not labels or len(labels) < 2:
        return True
    actual = {label.lower() for label in _extract_label_names(issue)}
    return all(label.lower() in actual for label in labels)


def _extract_login(data: dict[str, Any] | None) -> str | None:
    if not isinstance(data, dict):
        return None
    for key in ("login", "username", "name"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    user = data.get("user")
    if isinstance(user, dict):
        return _extract_login(user)
    author = data.get("author")
    if isinstance(author, dict):
        return _extract_login(author)
    return None


def _as_list(items: Any) -> list[Any]:
    return items if isinstance(items, list) else []


def _extract_label_options(items: list[Any]) -> set[str]:
    names: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, str) and name.strip():
            names.add(name.strip())
    return names


def _resolve_milestone_number(items: list[Any], milestone: str | None) -> int | None:
    if milestone is None:
        return None
    value = milestone.strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    matches: list[int] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        number = item.get("number")
        if title != value:
            continue
        if isinstance(number, int):
            matches.append(number)
        elif isinstance(number, str) and number.isdigit():
            matches.append(int(number))
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise click.ClickException(f"could not resolve milestone: '{value}' matched multiple milestones")
    raise click.ClickException(f"could not resolve milestone: '{value}' not found")


class IssueAdapter:
    def __init__(self, service: IssueService, user_service: UserService | None = None):
        self.service = service
        self.user_service = user_service

    def _list_all_labels(self, owner: str, repo: str) -> list[Any]:
        items: list[Any] = []
        page = 1
        while True:
            page_items = _as_list(self.service.list_labels(owner, repo, page=page, per_page=100))
            items.extend(page_items)
            if len(page_items) < 100:
                return items
            page += 1

    def _list_all_milestones(self, owner: str, repo: str) -> list[Any]:
        items: list[Any] = []
        page = 1
        while True:
            page_items = _as_list(self.service.list_milestones(owner, repo, state="all", page=page, per_page=100))
            items.extend(page_items)
            if len(page_items) < 100:
                return items
            page += 1

    def list_issues(
        self,
        owner: str,
        repo: str,
        *,
        state: str | None,
        labels: tuple[str, ...] | None,
        author: str | None,
        assignee: str | None,
        milestone: str | None,
        mention: str | None,
        search: str | None,
        limit: int | None,
        issue_type: str | None = None,
    ) -> Any:
        labels = _normalize_labels(labels)
        validate_mention(mention)
        author, assignee, mention = resolve_me(self.user_service, author, assignee, mention)
        pattern = _mention_pattern(mention)
        params = {
            "state": state,
            "labels": _normalize_multi_values(labels),
            "creator": author,
            "mention": None,
            "assignee": assignee,
            "milestone": milestone,
            "search": search,
        }
        local = _apply_search(params, search)
        per_page = 100 if limit is None else min(limit, 100)
        items: list[Any] = []
        page = 1
        previous = None
        while True:
            page_items = _as_list(self.service.list(owner, repo, **params, page=page, per_page=per_page))
            if not page_items:
                break
            if page_items == previous:
                raise APIError("Repeated issue list page; results are incomplete.")
            previous = page_items
            items.extend(
                item
                for item in page_items
                if _matches_all_labels(item, labels)
                and _mentions(item, pattern)
                and (issue_type is None or (issue_type_name(item) or "").casefold() == issue_type.casefold())
                and ("no:assignee" not in local or not (item.get("assignee") or item.get("assignees")))
                and ("no:label" not in local or not item.get("labels"))
            )
            if len(page_items) < per_page or (limit is not None and len(items) >= limit):
                break
            page += 1
        if limit is not None:
            return items[:limit]
        return items

    def create_issue(
        self,
        owner: str,
        repo: str,
        *,
        title: str,
        body: str | None,
        assignee: str | None,
        labels: tuple[str, ...] | None,
        milestone: str | None,
        issue_type: str | None = None,
        template_path: str | None = None,
        uploads: IssueUploads | None = None,
    ) -> dict[str, Any] | None:
        names = resolve_me(self.user_service, *_assignee_values(assignee))
        assignee = ",".join(dict.fromkeys(name for name in names if name)) or None
        normalized_labels = _normalize_labels(labels)
        if normalized_labels:
            available_labels = _extract_label_options(self._list_all_labels(owner, repo))
            for label in normalized_labels:
                if label not in available_labels:
                    raise click.ClickException(f"could not add label: '{label}' not found")
        milestone_number = None
        if milestone is not None:
            milestones = []
            if not milestone.strip().isdigit():
                milestones = self._list_all_milestones(owner, repo)
            milestone_number = _resolve_milestone_number(milestones, milestone)
        if uploads:
            uploads.verify_repository()
            body = uploads.append(body)
        return self.service.create(
            owner,
            repo,
            title=title,
            body=body,
            assignee=assignee,
            labels=_normalize_multi_values(normalized_labels),
            milestone=milestone_number,
            **({"issue_type": issue_type} if issue_type is not None else {}),
            **({"template_path": template_path} if template_path is not None else {}),
        )

    def close_issue(
        self,
        owner: str,
        repo: str,
        number: str,
        *,
        comment: str | None,
        reason: str | None,
    ) -> AdapterActionResult:
        if reason is not None:
            raise unsupported("ISSUE_CLOSE_REASON")
        current = self.service.get(owner, repo, number)
        if current and str(current.get("state")).lower() in {"closed", "close"}:
            if comment:
                self.service.comment(owner, repo, number, comment)
                return AdapterActionResult(item=current, message="already_closed_commented")
            return AdapterActionResult(item=current, message="already_closed")
        payload: dict[str, Any] = {"state": "close", "title": self._current_title(current)}
        if comment:
            self.service.comment(owner, repo, number, comment)
        item = self.service.update(owner, repo, number, **payload)
        return AdapterActionResult(item=item, message="closed")

    def comment_issue(self, owner: str, repo: str, number: str, *, body: str) -> dict[str, Any] | None:
        return self.service.comment(owner, repo, number, body)

    def manage_comment_history(
        self,
        owner: str,
        repo: str,
        number: str,
        *,
        body: str | None,
        delete_last: bool,
        create_if_none: bool,
        uploads: IssueUploads | None = None,
    ) -> AdapterActionResult:
        comment = self._find_last_owned_comment(owner, repo, number)
        if delete_last:
            if comment is None:
                raise click.ClickException(capability_message("ISSUE_COMMENT_LAST_NOT_FOUND"))
            self.service.delete_comment(owner, repo, comment["id"])
            return AdapterActionResult(item=comment, message="deleted")
        if comment is None and not create_if_none:
            raise click.ClickException(capability_message("ISSUE_COMMENT_LAST_NOT_FOUND"))
        if uploads:
            body = uploads.append(body, comment)
        if comment is None:
            item = self.service.comment(owner, repo, number, body or "")
            return AdapterActionResult(item=item, message="created")
        item = self.service.update_comment(owner, repo, comment["id"], body or "")
        return AdapterActionResult(item=item, message="edited")

    def _find_last_owned_comment(self, owner: str, repo: str, number: str) -> dict[str, Any] | None:
        if self.user_service is None:
            raise click.ClickException(capability_message("ISSUE_COMMENT_OWNERSHIP_UNVERIFIABLE"))
        try:
            current_user = self.user_service.current()
        except APIError as exc:
            raise click.ClickException(capability_message("ISSUE_COMMENT_OWNERSHIP_UNVERIFIABLE")) from exc
        current_login = current_user.get("login") if isinstance(current_user, dict) else None
        if not isinstance(current_login, str) or not current_login.strip():
            raise click.ClickException(capability_message("ISSUE_COMMENT_OWNERSHIP_UNVERIFIABLE"))
        comments = self.service.list_all_comments(owner, repo, number)
        owned = []
        for comment in comments:
            actor = comment.get("user") or comment.get("author")
            login = actor.get("login") if isinstance(actor, dict) else None
            identity = str(comment.get("id"))
            if not login or not identity.isascii() or not identity.isdecimal():
                raise click.ClickException(capability_message("ISSUE_COMMENT_OWNERSHIP_UNVERIFIABLE"))
            if login == current_login:
                owned.append(comment)
        return max(owned, key=lambda item: int(item["id"]), default=None)

    def reopen_issue(self, owner: str, repo: str, number: str, *, comment: str | None = None) -> AdapterActionResult:
        current = self.service.get(owner, repo, number)
        if current and str(current.get("state")).lower() in {"open", "opened"}:
            return AdapterActionResult(item=current, message="already_open")
        item = self.service.update(owner, repo, number, state="reopen", title=self._current_title(current))
        if comment:
            self.service.comment(owner, repo, number, comment)
        return AdapterActionResult(item=item, message="reopened")

    def delete_issue(self, owner: str, repo: str, number: str) -> AdapterActionResult:
        item = self.service.delete(owner, repo, number)
        return AdapterActionResult(item=item, message="deleted")

    def edit_issue(
        self,
        owner: str,
        repo: str,
        number: str,
        *,
        title: str | None,
        body: str | None,
        add_assignee: str | tuple[str, ...] | None,
        add_labels: tuple[str, ...] | None,
        remove_assignee: str | tuple[str, ...] | None,
        remove_labels: tuple[str, ...] | None,
        milestone: int | str | None,
        remove_milestone: bool,
        issue_type: str | None = None,
        uploads: IssueUploads | None = None,
    ) -> dict[str, Any] | None:
        additions = _assignee_values(add_assignee)
        removals = _assignee_values(remove_assignee)
        names = resolve_me(self.user_service, *additions, *removals)
        add_labels = _normalize_labels(add_labels)
        remove_labels = _normalize_labels(remove_labels)
        if isinstance(milestone, str):
            milestones = [] if milestone.strip().isdigit() else self._list_all_milestones(owner, repo)
            milestone = _resolve_milestone_number(milestones, milestone)
        current = (
            self.service.get(owner, repo, number)
            if title is None or names or add_labels or remove_labels or uploads
            else None
        )
        fields = {"title": title, "body": body, "issue_type": issue_type}
        data: dict[str, Any] = {k: v for k, v in fields.items() if v is not None}
        empty_label_edit: tuple[dict[str, Any] | None, set[str]] | None = None

        if names:
            # Keep the scalar SDK replacement convention; CLI additions are repeatable.
            existing_names = [] if isinstance(add_assignee, str) and not removals else _extract_assignee_names(current)
            removed_names = set(names[len(additions) :])
            merged_names = dict.fromkeys([*existing_names, *names[: len(additions)]])
            data["assignee"] = ",".join(name for name in merged_names if name and name not in removed_names)

        if add_labels or remove_labels:
            existing = _extract_label_names(current)
            if any("," in name for name in existing):
                raise click.ClickException("Cannot safely remove labels: require individual names without commas.")
            removed = {label.strip() for label in remove_labels or () if label.strip()}
            merged: list[str] = []
            seen: set[str] = set()
            for label in [*existing, *list(add_labels or ())]:
                normalized = label.strip()
                if normalized and normalized not in removed and normalized not in seen:
                    seen.add(normalized)
                    merged.append(normalized)
            if merged:
                data["labels"] = ",".join(merged)
            else:
                empty_label_edit = (current, removed)

        if milestone is not None or remove_milestone:
            data["milestone"] = 0 if remove_milestone else milestone
        if uploads:
            self._attach_edit(uploads, number, current, data, remove_labels)
        if empty_label_edit is not None:
            current, removed = empty_label_edit
            return self._edit_without_labels(owner, repo, number, current=current, removed=removed, data=data)
        if "title" not in data:
            data["title"] = self._current_title(current)
        return self.service.update(owner, repo, number, **data)

    def _attach_edit(
        self,
        uploads: IssueUploads,
        number: str,
        current: dict | None,
        data: dict,
        remove_labels: tuple[str, ...] | None,
    ) -> None:
        verify_issue(current, uploads.owner, uploads.repo, number)
        if "labels" in data and not isinstance((current or {}).get("labels"), (str, list)):
            raise click.ClickException("Cannot verify existing labels before upload.")
        if "title" not in data:
            data["title"] = self._current_title(current)
        if remove_labels:
            try:
                _label_names_for_removal(current)
            except ValueError as exc:
                raise click.ClickException("Cannot verify labels before upload.") from exc
            if any(label in {".", ".."} for label in remove_labels):
                raise click.UsageError("Invalid label for removal.")
        data["body"] = uploads.append(data.get("body"), current)

    @staticmethod
    def _current_title(current: Any) -> str:
        title = current.get("title") if isinstance(current, dict) else None
        if not isinstance(title, str) or not title.strip():
            raise APIError("Unable to obtain the current Issue title required for update; no update sent.")
        return title

    def _edit_without_labels(
        self,
        owner: str,
        repo: str,
        number: str,
        *,
        current: dict[str, Any] | None,
        removed: set[str],
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        # GitCode ignores labels="". Delete only the named labels present in the
        # snapshot instead; never replace concurrent or unrelated labels with [].
        try:
            names = _label_names_for_removal(current)
            pending = list(dict.fromkeys(name for name in names if name in removed))
            if any("," in name or name in {".", ".."} for name in pending):
                raise ValueError("Label removal requires individual names other than '.' or '..'")
        except ValueError as exc:
            raise click.ClickException(f"Cannot safely remove labels: {exc}") from exc

        if data and "title" not in data:
            data["title"] = self._current_title(current)
        fields_updated = False
        deleted = 0
        stage = "field update"
        item = current
        try:
            if data:
                item = self.service.update(owner, repo, number, **data)
                fields_updated = True
            stage = "label deletion"
            for name in pending:
                self.service.remove_label(owner, repo, number, name)
                deleted += 1
            if not pending:
                return item
            stage = "readback"
            item = self.service.get(owner, repo, number)
            if removed.intersection(_label_names_for_removal(item)):
                raise ValueError("requested labels are still present")
        except (GCError, ValueError) as exc:
            raise click.ClickException(
                f"Issue edit not fully confirmed: field update completed={fields_updated}; "
                f"{deleted} label deletion request(s) succeeded; {stage} failed: {exc}. "
                "Some mutations may have taken effect. Inspect the Issue before retrying; "
                "no automatic retry or rollback was attempted."
            ) from exc
        return item

    def status(self, owner: str, repo: str) -> AdapterActionResult:
        client = self.service.client
        implementation = getattr(type(client), "read_issue_status_page", None)
        # A subclass that overrides the general SDK policy must explicitly opt
        # into the dedicated page contract before we can use its transport.
        if not callable(implementation) or (
            type(client) is not GitCodeClient and implementation is GitCodeClient.read_issue_status_page
        ):
            raise APIError("The injected client does not implement the bounded issue status page contract.")
        return AdapterActionResult(
            item=repository_issue_status(owner, repo, client.token, read_page=client.read_issue_status_page),
            message=capability_message("ISSUE_STATUS_GH_SEMANTICS"),
            approximated=True,
        )

    def develop(self, owner: str, repo: str, number: str, *, base: str | None, name: str | None) -> AdapterActionResult:  # noqa: ARG002
        return AdapterActionResult(
            message=f"Opening issue #{number} in the browser instead.",
            warning="Note: 'issue develop' does not create a local branch on GitCode.",
        )
