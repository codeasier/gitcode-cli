# GitHub CLI 2.108.0 compatibility audit

Snapshot: 2026-12-30. The comparison uses the [official gh 2.108.0 release](https://github.com/cli/cli/releases/tag/v2.108.0)
and the GitCode CLI checkout based on `124895d`. For examples and write restrictions,
see the [command guide](en/gh-compatibility.md#command-guide) or [中文指南](zh-CN/gh-compatibility.md).

## What changed

| Public surface | Before | After | Upstream |
| --- | ---: | ---: | ---: |
| Command paths, including groups | 84 | 170 | 243 |
| Options, counted separately on each command | 360 | 816 | 1,197 |

Of the 170 paths, 24 are groups. Among the 146 leaf commands, the registry marks
**130 implemented**, including limited alternatives, 11 pending and 5 unsupported.
Among the 816 matching options, 727 are marked implemented, 51 pending and 38 unsupported.
An implemented option can be constrained to a particular target, operation or output mode.
For example, `pr review --attach` works for comments. It cannot submit a changes-requested review.

The [command and option gaps](../tests/fixtures/gh-cli-compat/gh_gaps.json)
record 73 absent paths as `null` and 60 missing options or aliases on otherwise present paths
as lists. `repo clone` reserves `-u` for Git upload-pack; use the explicit long
option `--upstream-remote-name` to register a verified parent. Another 321 options belong to absent paths. For the full inventory,
see the [native snapshot](../tests/fixtures/gh-cli-compat/gh_surface.json).
`gc compat report --stdout` explains individual decisions and includes gc-specific entries.
The `gh` dispatcher has a separate allowlist. Use direct `gc` commands for the examples here.

Native help lists 753 JSON field occurrences across 45 paths. On the 33 paths
also present in gc, 458 of 656 field names appear in both help texts.
The [field gaps](../tests/fixtures/gh-cli-compat/gh_field_gaps.json) include unavailable
Issue artifacts. For example, `repo view` advertises 37 of 67 upstream names and
`pr view` advertises 33 of 46. Inspect [JSON output conventions](en/json-output.md)
before scripting: a field can be `null`, have a different shape or require extra requests.

## How to interpret a match

The collector runs native `gh help reference` and per-path help with a temporary
home. It counts the paths in that reference, excludes the common `--help` switch
and counts inherited options wherever displayed. A short and long spelling form
one option. The comparison checks public gc help, parser aliases and whether the
option takes a value. It also compares names in `JSON FIELDS`. The root help,
help topics and examples have separate tests. The older 2.89.0 fixtures remain
for regression coverage.

These checks do not establish identical defaults, validation, exit codes, side
effects, text layout, data freshness or JSON semantics. In particular:

| Area | Behavior to account for |
| --- | --- |
| Authentication and API | `auth login --web` opens PAT settings; `auth refresh` verifies a manually supplied replacement for the same account. The old PAT remains valid until revoked. REST support is scoped to GitCode. `auth status` never prints the token. |
| Issues and PRs | `issue develop` with creation flags creates a branch. Same-repository association replaces a rechecked list; concurrent writes can race. Cross-repository branches remain unlinked. Attachment uploads and organization board changes can survive a later failure. |
| Git operations | `pr update-branch` uses SSH and a temporary bare repository for a fast-forward or merge. `pr revert` requires a verified two-parent merge and an explicit merge SHA. Both can push branches. Rebase with forced history replacement is refused. |
| Search and events | [Code and commit scans](en/global-search.md) require a single repository. Results are bounded. Event subscriptions poll a PR locally, expire after 24 hours and can miss intermediate changes. |
| Actions, rules and projects | Native runs and branch protections have different states and identifiers. Absent required-check evidence cannot certify a passing gate. Organization Kanban boards use `iid`; observed fields can omit empty columns. |
| Local tools | Aliases expand arguments without shell evaluation. Remote extension downloads are review copies. Only install local code or agent instructions you trust. PowerShell completion covers command and option names. |
| Releases | Source archives are distinct from uploaded assets. A missing release URL can require opening the release list. Deletion of a release and provenance verification remain unavailable. |

No verified equivalent was found for the full agent-task, Copilot, Codespaces,
attestation, Gist, GPG key, Actions cache/secret/variable, repository autolink or
deploy-key groups. Some workflow controls and board mutations are also absent.
Visible guards include Issue artifacts, locking, pinning, transfer and dependency
changes. See [refused mutations](en/unverified-mutations.md) before adapting automation.

## Evidence and reproduction

Sources: [gh manual](https://cli.github.com/manual/), [GitCode API index](https://docs.gitcode.com/docs/apis/),
[AtomGit API index](https://atomgit-api-doc.atomgit.com/),
[attachment upload](https://atomgit-api-doc.atomgit.com/1.repositories/24.upload_file.html),
[branch associations](https://atomgit-api-doc.atomgit.com/3.issues/78.set_the_branch_associated_with_the_issue.html),
[organization boards](https://atomgit-api-doc.atomgit.com/16.dashboard/overview.html)
and [branch protection](https://atomgit-api-doc.atomgit.com/2.branch/50.get_protection_branch_rules_list.html).

Live checks used a newly created private repository only. They covered repository
metadata, branches and files, Issue and PR creation, comments with uploaded files,
labels, close/reopen, branch-link preservation, PR diff, release readback,
repository-scoped searches and selected JSON, jq and template results. Empty
run/workflow lists and missing required-check evidence exercised those cases only.
Upload throttling returned HTTP 429 before later successful uploads. The PAT
lacked `delete_projects`; the repository was deleted through its settings page
and a subsequent authenticated lookup returned HTTP 404. Account-key changes,
organization writes, live SSH pushes for PR recovery and real workflow execution
were outside this smoke test.

From an editable development install, use a checksum-verified native gh binary
for the optional first step. It replaces the snapshot. The comparisons print
differences to stdout so changes can be reviewed before updating fixtures.

```sh
python tests/fixtures/gh-cli-compat/capture.py /absolute/path/to/gh
python tests/fixtures/gh-cli-compat/compare.py
python tests/fixtures/gh-cli-compat/compare.py --fields
python -m pytest tests/unit/compat tests/unit/test_root_compat.py tests/e2e/help_compat --no-cov
python -m pytest tests
```
