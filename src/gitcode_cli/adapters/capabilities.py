from __future__ import annotations

import click

from .releases import RELEASE_CAPABILITIES

CAPABILITY_MESSAGES = {
    **RELEASE_CAPABILITIES,
    "ALIAS_SHELL": "Shell aliases are disabled. Use an argv alias or install a trusted local extension.",
    "SKILL_REPLACE": "--force and --upstream are unsupported; use a fresh destination.",
    "SKILL_FIX": "--fix cannot safely rewrite arbitrary YAML. Remove install metadata manually.",
    "PR_MAINTAINER_EDIT": "GitCode cannot guarantee --no-maintainer-edit on PR creation. No PR was created.",
    "PR_LIST_APP": "GitCode does not provide a verified PR --app filter. Use --author with a login.",
    "PR_DISCUSSION_LOCK": "GitCode has no verified API to lock or unlock PR conversations. No change was made.",
    "PR_UPDATE_REBASE": "GitCode PR branch updates never rewrite published history. Omit --rebase to merge.",
    "ISSUE_CLOSE_REASON": (
        "gc currently does not support 'issue close --reason': no verified GitCode API contract for closing reasons. "
        "No request was sent; omit --reason to close without recording a reason."
    ),
    "ISSUE_COMMENT_LAST_NOT_FOUND": "No editable issue comment from the current user was found.",
    "ISSUE_COMMENT_OWNERSHIP_UNVERIFIABLE": (
        "Unable to verify the current user's issue comments on GitCode; refusing to edit or delete comments safely."
    ),
    "ISSUE_CREATE_IF_NONE_REQUIRES_EDIT_LAST": "--create-if-none can only be used together with --edit-last.",
    "ISSUE_LIST_APP": "GitCode issue API does not support --app filtering.",
    "ISSUE_STATUS_GH_SEMANTICS": (
        "Open issues assigned to or created by you in this repository. Mentions are unavailable (JSON: null)."
    ),
    "PR_MERGE_AUTHOR_EMAIL": "GitCode merge API does not support --author-email.",
    "PR_COMMENT_OWNERSHIP_UNVERIFIABLE": (
        "Unable to verify the current user's pull request comments on GitCode; refusing to edit or delete comments."
    ),
    "PR_MERGE_MATCH_HEAD_COMMIT": (
        "The GitCode merge API has no verified atomic expected-head check. No merge was attempted."
    ),
    "PR_MERGE_DISABLE_AUTO": "No verified per-PR auto-merge disable API on GitCode. No change was made.",
    "PR_MERGE_AUTO": "GitCode merge API does not support --auto.",
    "PR_EDIT_BASE": (
        "GitCode's pull request update API does not support changing the base branch; "
        "-B/--base cannot be used with 'gc pr edit'."
    ),
    "PR_EDIT_REMOVE_MILESTONE": (
        "gc currently does not support 'pr edit --remove-milestone': "
        "no verified GitCode API contract for clearing a PR milestone. "
        "No request was sent; omit --remove-milestone to edit other fields."
    ),
    "PR_REVIEW_REQUEST_CHANGES": (
        "GitCode has no verified request-changes review API. No comment or review was posted. "
        "Use --comment to post ordinary feedback."
    ),
    "PR_STATUS_GH_SEMANTICS": ("GitCode API approximation -- repository view, use --scope for personal status"),
    "REPO_CREATE_INTERNAL": "GitCode repositories are either public or private; --internal is not supported.",
    "REPO_FORK_DEFAULT_BRANCH_ONLY": (
        "GitCode fork API always copies every branch from the upstream repository; "
        "--default-branch-only is not supported."
    ),
}


def capability_message(feature: str) -> str:
    return CAPABILITY_MESSAGES[feature]


def unsupported(feature: str) -> click.ClickException:
    return click.ClickException(capability_message(feature))
