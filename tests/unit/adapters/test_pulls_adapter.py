from __future__ import annotations

from unittest.mock import MagicMock, call

import click
import pytest

from gitcode_cli.adapters.pulls import PullRequestAdapter
from gitcode_cli.errors import APIError


@pytest.fixture
def service():
    return MagicMock()


@pytest.fixture
def milestone_service():
    service = MagicMock()
    service.list_milestones.return_value = [{"number": 1, "title": "v1"}]
    return service


@pytest.fixture
def adapter(service, milestone_service):
    service.get.return_value = {"number": 42, "milestone": {"number": 1}}
    return PullRequestAdapter(service, milestone_service=milestone_service)


class TestPullRequestAdapter:
    @pytest.mark.parametrize("rows", [None, {"items": []}, [None], [{}] * 101])
    def test_status_groups_reject_unverified_pages(self, service, rows):
        users = MagicMock()
        users.current.return_value = {"login": "me"}
        service.list.return_value = rows
        with pytest.raises(APIError, match="status group"):
            PullRequestAdapter(service, users).status_groups("o", "r", None)

    def test_status_groups_ambiguous_head_has_no_current_pr(self, service):
        users = MagicMock()
        users.current.return_value = {"login": "me"}
        service.list.side_effect = [
            [{"number": n, "head": {"ref": "topic"}} for n in (1, 2)],
            [{"number": 3}],
            [],
        ]
        assert PullRequestAdapter(service, users).status_groups("o", "r", "topic") == (None, [{"number": 3}], [])

    @pytest.mark.parametrize("current", [None, {"id": False}, {"login": " "}, {}])
    def test_comment_history_rejects_malformed_current_user(self, service, current):
        users = MagicMock()
        users.current.return_value = current
        with pytest.raises(click.ClickException):
            PullRequestAdapter(service, users).last_owned_comment("o", "r", 5)
        service.list_comments.assert_not_called()

    @pytest.mark.parametrize(
        "comments",
        [
            None,
            [None],
            [{"comment_type": "unknown"}],
            [{"comment_type": "pr_comment", "user": {"login": "me"}}],
            *[
                [{"comment_type": "pr_comment", "user": {"id": 1}, "id": key, "created_at": date}]
                for key, date in [(True, None), (0, None), (1, None), (1, "2025-01-01T00:00:00")]
            ],
        ],
    )
    def test_comment_history_refuses_ambiguous_order_or_ownership(self, service, comments):
        users = MagicMock()
        users.current.return_value = {"id": 1}
        service.list_comments.return_value = comments
        with pytest.raises(click.ClickException):
            PullRequestAdapter(service, users).last_owned_comment("o", "r", 5)

    def test_comment_history_requires_user_service(self, adapter):
        with pytest.raises(click.ClickException):
            adapter.last_owned_comment("o", "r", 5)

    def test_list_prs_normalizes_labels(self, adapter, service):
        service.list.return_value = [{"number": 1}]

        result = adapter.list_prs(
            "owner",
            "repo",
            state="open",
            author="alice",
            base="main",
            assignee="bob",
            draft=True,
            head="feature",
            labels=("bug", "docs"),
            search=None,
            limit=1,
        )

        service.list.assert_called_once_with(
            "owner",
            "repo",
            state="open",
            author="alice",
            base="main",
            assignee="bob",
            draft=True,
            head="feature",
            labels="bug,docs",
            page=1,
            per_page=1,
        )
        assert result == [{"number": 1}]

    def test_list_prs_paginates_until_limit(self, adapter, service):
        service.list.side_effect = [
            [{"number": number} for number in range(1, 6)],
            [{"number": number} for number in range(6, 11)],
        ]

        result = adapter.list_prs(
            "owner",
            "repo",
            state="open",
            author=None,
            base=None,
            assignee=None,
            draft=None,
            head=None,
            labels=None,
            search=None,
            limit=5,
        )

        assert service.list.call_args_list == [
            call(
                "owner",
                "repo",
                state="open",
                author=None,
                base=None,
                assignee=None,
                draft=None,
                head=None,
                labels=None,
                page=1,
                per_page=5,
            ),
        ]
        assert result == [{"number": number} for number in range(1, 6)]

    def test_list_prs_fetches_all_pages_for_unlimited_limit(self, adapter, service):
        service.list.side_effect = [
            [{"number": number} for number in range(1, 101)],
            [{"number": number} for number in range(101, 201)],
            [{"number": 201}],
        ]

        result = adapter.list_prs(
            "owner",
            "repo",
            state=None,
            author=None,
            base=None,
            assignee=None,
            draft=None,
            head=None,
            labels=None,
            search=None,
            limit=-1,
        )

        assert service.list.call_args_list == [
            call(
                "owner",
                "repo",
                state=None,
                author=None,
                base=None,
                assignee=None,
                draft=None,
                head=None,
                labels=None,
                page=1,
                per_page=100,
            ),
            call(
                "owner",
                "repo",
                state=None,
                author=None,
                base=None,
                assignee=None,
                draft=None,
                head=None,
                labels=None,
                page=2,
                per_page=100,
            ),
            call(
                "owner",
                "repo",
                state=None,
                author=None,
                base=None,
                assignee=None,
                draft=None,
                head=None,
                labels=None,
                page=3,
                per_page=100,
            ),
        ]
        assert result == [{"number": number} for number in range(1, 202)]

    def test_create_pr_dry_run_returns_normalized_payload_without_service_call(self, adapter, service):
        result = adapter.create_pr(
            "owner",
            "repo",
            title="Test",
            body="Body",
            base="main",
            head="feature",
            draft=False,
            milestone="v1",
            labels=("bug", "docs"),
            reviewers=("alice", "bob"),
            assignees=("carol", "dave"),
            dry_run=True,
        )

        service.create.assert_not_called()
        assert result.item == {
            "title": "Test",
            "body": "Body",
            "base": "main",
            "head": "feature",
            "draft": False,
            "labels": "bug,docs",
            "people_operations": {"assignees": ("carol", "dave"), "approval_reviewers": ("alice", "bob")},
            "milestone_number": 1,
        }

    def test_merge_pr_maps_supported_gh_flags_to_gitcode_payload(self, adapter, service):
        service.merge.return_value = {"merged": True, "message": "Merged"}

        adapter.merge_pr(
            "owner",
            "repo",
            42,
            merge_method="squash",
            body="Merge body",
            subject="Merge subject",
            admin=True,
        )

        service.merge.assert_called_once_with(
            "owner",
            "repo",
            42,
            merge_method="merge",
            squash=True,
            squash_commit_message="Merge subject\n\nMerge body",
            description="Merge body",
            title="Merge subject",
            force_merge=True,
        )

    def test_review_pr_approve_calls_review_api(self, adapter, service):
        service.review.return_value = {"state": "APPROVED"}

        result = adapter.review_pr(
            "owner",
            "repo",
            42,
            approve=True,
            body="LGTM",
            comment=False,
            request_changes=False,
            force=False,
        )

        service.review.assert_called_once_with("owner", "repo", 42, force=False)
        assert result.degraded is False
        assert result.item == {"state": "APPROVED"}

    def test_review_pr_comment_uses_comment_api(self, adapter, service):
        service.comment.return_value = {"id": 7}

        result = adapter.review_pr(
            "owner",
            "repo",
            42,
            approve=False,
            body="needs tests",
            comment=True,
            request_changes=False,
            force=False,
        )

        service.comment.assert_called_once_with("owner", "repo", 42, body="needs tests")
        service.review.assert_not_called()
        assert result.degraded is False
        assert result.item == {"id": 7}

    def test_review_pr_request_changes_does_not_mutate(self, adapter, service):
        with pytest.raises(click.ClickException, match="No comment or review was posted"):
            adapter.review_pr(
                "owner", "repo", 42, approve=False, body="please fix", comment=False, request_changes=True, force=False
            )
        service.comment.assert_not_called()
        service.review.assert_not_called()

    def test_status_returns_approximation_message(self, adapter, service):
        service.list.return_value = [{"number": 1, "state": "open", "title": "Test"}]

        result = adapter.status("owner", "repo")

        assert result.approximated is True
        assert result.message == "GitCode API approximation -- repository view, use --scope for personal status"
        assert result.items == [{"number": 1, "state": "open", "title": "Test"}]

    def test_edit_pr_maps_add_remove_fields(self, adapter, service):
        service.update.return_value = {"number": 42}
        service.get.side_effect = [
            {
                "number": 42,
                "id": 1042,
                "assignees": [{"id": 3, "login": "carol"}],
                "approval_reviewers": [{"id": 4, "login": "dave"}],
                "labels": [{"id": 10, "name": "wip"}, {"id": 11, "name": "keep"}],
            },
            {
                "number": 42,
                "id": 1042,
                "assignees": [{"id": 1, "login": "alice"}],
                "approval_reviewers": [{"id": 2, "login": "bob"}],
                "labels": [{"id": 12, "name": "bug"}, {"id": 11, "name": "keep"}],
                "milestone": {"number": 1},
            },
        ]

        adapter.edit_pr(
            "owner",
            "repo",
            42,
            title="New title",
            body="Body",
            add_assignee="alice",
            add_label="bug",
            add_reviewer="bob",
            remove_assignee="carol",
            remove_label="wip",
            remove_reviewer="dave",
            milestone="v1",
            remove_milestone=False,
        )

        service.update.assert_called_once_with(
            "owner",
            "repo",
            42,
            title="New title",
            body="Body",
            milestone_number=1,
        )
        service.add_assignees.assert_called_once_with("owner", "repo", 42, "alice")
        service.remove_assignees.assert_called_once_with("owner", "repo", 42, "carol")
        service.add_reviewers.assert_called_once_with("owner", "repo", 42, "bob")
        service.remove_reviewers.assert_called_once_with("owner", "repo", 42, "dave")
        service.add_labels.assert_called_once_with("owner", "repo", 42, ["bug"])
        service.remove_label.assert_called_once_with("owner", "repo", 42, "wip")
        assert service.get.call_count == 2
