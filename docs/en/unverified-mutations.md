# Mutation flags without a verified contract

These two options still fail before any request, including when other write options are supplied:

- `gc issue close --reason ...`: the [documented Issue update body](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-issues-number/) has no closing-reason field. Sending `state_reason` is not evidence that the provider records it.
- `gc pr edit --remove-milestone`: the [documented PR update body](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-repo-pulls-number/) exposes an integer `milestone_number`, but provides no verified clearing convention. `gc` does not guess `0`, `null`, or an empty string.

Both CLI and adapter enforce these checks. Combining either option with comments, duplicate notices, title edits, labels, people or milestone changes cannot cause a partial edit. The options remain visible in help and marked unsupported in the registry.

Omit `--reason` to close without recording a reason. `--duplicate-of` posts a comment first, so a later close failure can leave that comment. Omit `--remove-milestone` to edit other PR fields; setting a positive milestone number or resolving a title remains supported with readback. `issue edit --remove-milestone` applies to issues only.

## Attachments and board links

Use `--project TITLE` on issue/PR creation or `--add-project TITLE` and `--remove-project TITLE` on edit. All titles are resolved in the repository owner’s organization before uploads. Supply each exact title once; duplicate titles across visible open and closed boards are ambiguous. Board links are applied after the issue/PR write, additions before removals. Failure stops later operations without rollback.

Repeat `--attach FILE` for up to **10 nonempty regular files, 20 MiB each and 50 MiB total**. Symlinks are refused. Check file contents and repository visibility first. The CLI snapshots the batch, uploads in order and appends verified Markdown links. Edits append to the existing body unless you supply a replacement. Uploads may remain even if a later upload or write fails.

- Issues: create, edit one issue, or comment. Creation with attachments excludes `--recover` and `--template`. `comment --edit-last` can append to existing text. Neither browser submission nor comment deletion supports uploads.
- PRs: uploads and board changes require `-R OWNER/REPO` on create, and a PR URL or a number with `-R` afterward. Create excludes `--web` and `--dry-run` with these options. Comment uploads require a new ordinary comment. Review uploads require `--comment` without `--force`.

Inspect uploads, the issue or PR, and board membership before retrying. [Branch creation, linking and SSH pushes](gh-compatibility.md#command-guide) can also leave remote changes after a failure. Offline checks with synthetic credentials do not establish live provider acceptance.
