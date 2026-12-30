# Compatibility notes

[中文](../zh-CN/gh-compatibility.md) | English

`pygitcode` aims to feel familiar to `gh` users while adapting to GitCode API behavior.

## Command guide

Use `gc version`, `gc help reference` and `gc COMMAND --help` to check your installation. `gc compat list`, `gc compat stats` and `gc compat report --stdout` describe registered entries; the [gh 2.108.0 comparison and sources](../gh-2.108.0.md) cover the upstream surface. Help includes unavailable operations such as `issue artifact`. Use `gc` directly for the examples below; proxy routing is a separate decision.

| Task | Entry point and limits |
| --- | --- |
| Locate work | `gc status --org acme` filters a cross-repository snapshot locally, including up to 100 assigned issues and 100 unread notifications per type. Reading leaves notifications unread. `gc browse '!42' -R OWNER/REPO -n` prints a PR URL; use `42` for an issue. Paths without a ref may require a metadata request. |
| Inspect policy and boards | `gc ruleset list -R OWNER/REPO` lists repository branch protections; `view` takes an exact pattern and `check` an existing branch. `gc project list --owner acme --format json` uses [organization Kanban boards](community-commands.md), identified by `iid`. |
| Configure your shell | `gc config list` shows non-secret preferences; host values override globals. Trust any configured editor or browser. `gc alias set mine 'pr list --author @me'` defines an argument shortcut. `gc completion --help` lists shells; `gc preview prompter` uses sample data and saves nothing. `gc licenses` lists third-party licenses; `gc repo license list` and `gc repo gitignore list` use bundled subsets. |
| Manage keys | `gc ssh-key list` shows account authentication keys. Add only an OpenSSH **public** key; deletion uses its numeric ID. [PAT login and Git credential setup](auth-accounts.md) are separate. |
| Watch a PR | `gc event listen` polls every five seconds and emits synthetic CloudEvents after the initial snapshot. Changes between reads may be missed. `event subscription` stores local 24-hour presets. Start `gc event listen --subscription ID` yourself; no hosted webhook or background listener is created. |
| Review add-ons | `gc extension search` finds candidates. GitCode downloads remain non-executable review copies. `extension exec` runs trusted local scripts. `gc skill preview` displays content; inspect instructions before POSIX installation, even though copies lack executable bits. `skill update --all` prompts for each replacement. `skill publish --dry-run` validates locally; actual publication creates a release for an existing tag. |

`gc auth login --web` opens the PAT page and verifies a pasted token. `gc auth refresh` manually replaces the active saved PAT for the same login; it leaves the old PAT unrevoked. See [account safeguards](auth-accounts.md). `gc config set git_protocol ssh --host gitcode.com` affects clones and new remotes only. `prompt disabled` suppresses interactive prompts. Set `editor` or `browser` to an empty value to restore defaults.

`gc issue edit` applies multiple edits sequentially in one repository; earlier writes survive later failures. Failed issue submissions can leave private plaintext drafts in `~/.config/gc/issue-drafts`. Check for an existing issue before `issue create --recover`, then remove unneeded drafts. `pr create --recover` reads title and body. See [assignment](current-user.md), [JSON readback](json-output.md) and [refused writes and partial failures](unverified-mutations.md).

Issue and PR `create --project TITLE` and `edit --add-project TITLE` / `--remove-project TITLE` use exact organization Kanban titles. Repeat the flag for distinct boards. Titles must be unique even among closed boards. `--attach FILE` uploads files and appends Markdown links. **Uploads can survive a failed write; the issue or PR can survive a failed board update.** Check [upload limits and target requirements](unverified-mutations.md#attachments-and-board-links) before submitting.

`gc issue develop 42` opens the issue page. `--list` reads native links only. Any of `--base`, `--name`, `--branch-repo`, `--checkout` or `--worktree` **creates a remote branch** (default `issue-42` from the target repository’s default branch). Choose either a clean local checkout or a new worktree for local use. Cross-repository creation leaves the issue unlinked.

`gc co` aliases `pr checkout`. Use `--worktree PATH` for a new linked checkout. Review submodule URLs before `--recurse-submodules`, which runs after checkout. For a read-only comparison use `pr update-plan`. **Both `pr update-branch` and `pr revert` push changes** and require explicit `-R`, SSH and verified same-repository branches. The former fast-forwards or merges in a temporary bare repository, refusing rebase and default-branch updates. The latter requires `--merge-commit FULL_SHA`, an unchanged source branch, Git `merge-tree --merge-base` and a two-parent merge among the latest 1,000 first-parent commits of the recorded base. If PR creation fails, inspect the pushed branch before retrying.

For `event listen`, supply `--resource` and `--event` together or use a saved subscription. The default is one event; choose `--follow` for continuous polling. A local timeout exits 8. Deleting a local preset leaves running listeners active.

For targeted reads see [search limits](global-search.md), [REST fields and caching](gitcode-rest-cli.md), [file output safety](repo-read-file.md) and [directory pagination](repo-read-dir.md). Before retrying a workflow, check [run and check semantics](actions-evidence.md) and [artifact verification](actions-artifacts.md).

## Optional gh proxy

`gc setup gh-proxy` installs a managed `gh` shim in an isolated user directory; it does not register or overwrite a `gh` package console script. The recommended setup also configures the detected shell and OpenCode:

```bash
gc setup gh-proxy --configure
```

`--configure` writes a marked, idempotent `PATH` block to the detected zsh, bash, fish, or PowerShell profile. It also creates `gh-proxy-instructions.md`, registers it in the global OpenCode `instructions` array, and tells agents to verify and use `gh` before WebFetch, curl, or handwritten API requests. Restart OpenCode after configuration because it does not hot-reload instructions. Use `gitcode setup gh-proxy --configure` on PowerShell to avoid its built-in `gc` alias. Plain `gc setup gh-proxy` remains install-only for users who prefer manual configuration.

Routing priority is:

1. `GC_GH_TARGET=gitcode|github`
2. the host in explicit `-R HOST/OWNER/REPO` / `--repo`, or a native host selector on `gh api` / `gh auth`
3. the Issue/PR URL's host, or the repository positional's host for `repo view/clone/fork/edit/delete/sync` (option values are ignored)
4. the current repository's `origin` host
5. the native GitHub CLI when the target cannot be determined

`gitcode.com` and `ssh.gitcode.com` are recognized by default, including `ssh://git@ssh.gitcode.com:443/OWNER/REPO.git`. GitHub SSH endpoints such as `ssh://git@ssh.github.com:443/OWNER/REPO.git` route to the native `gh`. Set `GC_GITCODE_HOSTS` to a comma-separated list of additional GitCode deployment hosts. Set `GC_REAL_GH` to the native `gh` executable if automatic discovery cannot find it. The proxy excludes its own directory while searching, preserving arguments, standard streams, signals, and exit status on POSIX through process replacement.

GitCode routing fails closed: commands and flags known to be unsupported are rejected without calling either backend. Commands marked direct-only, such as `gc api` and `gc pr checks`, are never forwarded by the proxy. For recognized issue and PR selectors, a GitCode URL still selects this policy outside a GitCode checkout. `gc setup gh-proxy --uninstall` removes the shim and only the marked shell/OpenCode configuration managed by this command.

Conflicting explicit GitCode and GitHub targets are rejected before either backend runs. This includes a repository positional, Issue/PR URL, `--repo`, `--hostname` and `GC_GH_TARGET`. An explicit GitHub hostname can select native gh. Use direct `gc auth` for fixed-host selectors such as `status --hostname gitcode.com`; the proxy has a narrower flag list. Direct `gc` Issue/PR commands validate the effective URL, `-R`, or origin host before accessing the API; foreign hosts are never mapped to a same-named GitCode repository. A complete GitCode URL works outside a local checkout, including repository URLs with one optional trailing slash. The proxy does not translate native `GH_HOST` or `GH_REPO` into GitCode arguments. If either names a recognized GitCode host, an explicit compatible GitCode argument is required; otherwise use `gc` directly. Native GitHub values are left unchanged. `GC_GITCODE_HOSTS` changes proxy selection only; it does not change the CLI's fixed GitCode API endpoint or authorize foreign hosts.

In a GitCode repository, `gh --version` identifies the pygitcode proxy, GitCode target and `gc` backend. Text `gh auth status` shows local account selection and the proxy target without printing any token prefix. In a GitHub repository, both commands use native GitHub CLI output.

## Aligned capabilities

`gc issue view 42 -R OWNER/REPO --json number,comments` returns an array of visible comments, not the issue detail's integer counter. The [issue-scoped GitCode endpoint](https://docs.gitcode.com/en/docs/apis/get-api-v-5-repos-owner-repo-issues-number-comments/) is read until an empty page: at most ten data pages of 50 and one final probe. Each comment must identify the requested issue. An inaccessible, oversized, inconsistent or incomplete response produces no JSON; concurrent edits are not an atomic snapshot. The array retains GitCode's documented fields (numeric ID, body, user, target and timestamps) and adds `author.login`, `createdAt` and `updatedAt` when supplied; no GitHub-only viewer, reaction or moderation attributes are inferred. The structured path uses no credentials in URLs and also works without configuring a token when the provider permits anonymous access. Ordinary detail/text output and `issue list` are unchanged.

`gc issue list/view --json closed` derives a boolean from the Issue’s native state: closed is true, open/opened is false, and unknown or missing state is null. This adds no request and does not change unselected fields.

| Capability | Status in `gc` |
| --- | --- |
| Issue and PR list/view/create/comment/edit/close flows | Supported |
| Repository view/list/create/clone/fork/edit/rename/delete/sync flows | Supported |
| PR identifier inference from the current branch | Supported |
| `pr create --fill`, `--fill-first`, `--fill-verbose` | Supported |
| `--editor`, `--dry-run`, and `--web` where applicable | Supported |
| `--json`, `-q`, and `-t` output shaping | Supported |
| Command aliases such as `ls` → `list`, `new` → `create` | Supported |
| Multi-value options such as repeated `--label` | Supported |
| Edit helpers such as `--add-label` / `--remove-label` | Supported |
| `auth status --json hosts`, `--jq`, and `--template` | Supported; formatting options require `--json` |
| `pr reopen --comment` and `pr diff --name-only` | Supported |
| `pr checkout --detach` and `--force` | Supported using the verified PR source |
| `pr comment --edit-last`, `--create-if-none`, `--delete-last`, and `--yes` | Supported for the current user's ordinary PR comments |
| `pr diff --patch` | Supported; returns per-commit mail-format patches |

### Create an organization repository

`gc repo create ORG/NAME` requests a **private** repository unless you specify `--public`. The [organization endpoint](https://docs.gitcode.com/en/docs/apis/post-api-v-5-orgs-org-repos/) takes an integer `public` (0 private, 1 public); [personal creation](https://docs.gitcode.com/en/docs/apis/post-api-v-5-user-repos/) takes a Boolean `private`. The organization response must identify the requested repository and explicitly confirm its visibility before `gc` reports success or starts an explicitly requested clone. An opposite flag set to false is not enough, and any returned visibility flags must agree. An unconfirmed response may still have created a repository, so inspect it on GitCode before retrying or pushing.

`--source DIR` adds a remote (`origin` unless `--remote` is given); `--push` publishes the current branch or **mirrors all refs for a bare source**. Check what will be published first. `repo fork --remote` can rename a matching origin to upstream; `--remote-name` implies `--remote`. In `repo create/edit`, `-h` means homepage; use `--help` for help.

### Local accounts and structured authentication status

`gc auth status --json hosts` verifies the listed accounts through the GitCode API and returns a `hosts` map for `gitcode.com`. Use `--active` to verify only the effective account. See [local GitCode accounts](auth-accounts.md) for PAT login and switching. Tokens are never included in this output. Unavailable scopes and Git protocol are omitted. A missing token returns `{"hosts": {}}`; an API or network authentication failure returns an entry with `state: "error"` and exit code 0. Invalid configuration, JSON fields, jq expressions, or formatting options still fail. JSON output stays machine-readable when the gh proxy is active.

```bash
gc auth status --json hosts
gc auth status --json hosts --jq '.hosts["gitcode.com"][0].login'
gc pr diff 42 --name-only
gc pr reopen 42 --comment "Ready for another review"
gc pr checkout 42 --detach
gc pr checkout 42 --force
```

`--template` uses the CLI's existing Go-template subset. `pr diff --name-only` reads the complete changed-files collection in one request, including binary, renamed, and deleted files. The [changed-files endpoint](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-pulls-number-files/) has no documented pagination parameters. `pr reopen --comment` posts the comment after reopening; if commenting fails, the command exits unsuccessfully and reports that the PR was already reopened.

PR checkout fetches from the verified source repository rather than assuming `origin` contains the source branch. `--detach` checks out the verified immutable head SHA without creating or resetting a local branch. `--force` resets an existing branch only when its upstream identifies that source repository and branch, discarding its local commits and tracked working-tree changes. Missing, unrelated or ambiguous upstreams are refused; remote names need not be `origin`. Without `--force`, an existing branch must already point to the verified SHA. New branches are created at that SHA. If exactly one existing remote has the canonical HTTPS/SSH source URL and standard branch fetch mapping, its upstream is retained; a missing tracking ref is created with a compare-and-swap guard, never overwriting an existing ref. Otherwise no upstream is invented: configure an unambiguous source remote/upstream before using `--force` later. Custom ports, embedded HTTPS credentials and remote helpers are not accepted as proof of upstream identity. No temporary routing remote is saved. All modes require a full API head SHA and reject a head changed between the API read and fetch before changing the local checkout. URL pinning addresses Git configuration rewrites; it does not disable native HTTPS redirects or replace Git authentication.

### Exclude changed file names

```bash
gc pr diff 42 --name-only --exclude '*.yml' -e 'generated/*'
```

Direct `gc` filters the existing file list, in order, using the path it would print (the displayed name on a rename, not both names). Matches are case-sensitive, against the entire path or its basename, so a pattern without `/` can match a file at any depth. `*` can match zero or more characters within a component: `generated/*` excludes `generated/a.py` but keeps `generated/sub/a.py`. `**` does not recurse. `?` matches exactly one Unicode code point, never a slash: `src/?.ts` matches `src/图.ts` but not `src/ui.ts`.

Use one nonempty pattern per flag, with up to 32 patterns and at most 512 UTF-8 bytes per pattern. This is a subset of [gh v2.105.0](https://github.com/cli/cli/blob/v2.105.0/pkg/cmd/pr/diff/diff.go): escape literal glob characters with \*, \?, \[, and \] (for example, `pages/\[id\].tsx`). Bracket classes, other escapes, commas, double quotes and nonprintable characters are rejected before lookup. The GitCode-targeted `gh` proxy does not forward this flag. Plain diff and mail-format patch bodies cannot be filtered.

### PR comment history and patches

```bash
gc pr comment 42 --edit-last --body "Updated review summary"
gc pr comment 42 --edit-last --create-if-none --body-file summary.md
gc pr comment 42 --delete-last --yes
gc pr diff 42 --patch > review.patch
```

Comment history reads every page and selects the current user's newest **ordinary PR comment** by creation time, not update time or API response order. Stable user IDs take precedence over logins; display names are never used to establish ownership. Inline comments and discussion replies are excluded. If identity, comment type, pagination, or creation time cannot be established, the command fails before writing. `--create-if-none` requires `--edit-last` and creates only when a complete, valid history has no matching comment. `--yes` requires `--delete-last`; otherwise deletion prompts for confirmation with a default of no.

History flags cannot be combined with inline-comment, discussion, or web options. Editing accepts `--body`, `--body-file` (including `-` for stdin), or `--editor`; the editor starts with the selected comment's text. Without an explicit body source, interactive editing opens the editor; non-interactive use requires a body source. Cancelling the editor or submitting an empty body does not write anything.

Comment updates and deletion use GitCode's documented [edit](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-repo-pulls-comments-id) and [delete](https://docs.gitcode.com/docs/apis/delete-api-v-5-repos-owner-repo-pulls-comments-id) endpoints. `--patch` uses `GET /repos/{owner}/{repo}/pulls/{number}/patch`, observed to return a mail-format patch in a read-only probe against public `GitCode-official-team/GitCode-Docs` PR #1 on 2026-10-30. This patch endpoint is not listed in the public v5 reference; the CLI rejects non-patch responses and does not substitute an aggregate diff. `--patch` and `--name-only` are mutually exclusive. Redirect or pipe `--patch` output: it writes the returned text as UTF-8 bytes without stripping ANSI sequences, translating newlines, or adding a newline. Direct terminal output is rejected before writing any patch bytes so untrusted terminal control sequences cannot execute; ordinary `pr diff` remains the human-readable view.

### Clone without adding a fork parent

`gc repo clone --no-upstream owner/project work -- --depth 1` explicitly selects the existing direct-gc behavior: gc invokes native `git clone` without looking up the fork parent, fetching from it, or registering it. Omit `work` to use Git's default destination. Native Git transport, URL rewrites, branch tracking and exit status still apply. This is not a guarantee about where user-configured Git connects.

In this mode, place native options after `--`. For example, `-- -u PROGRAM` is Git's **upload-pack**, not a remote name. Plain direct clone keeps its existing native option passthrough. Direct `gc repo clone --upstream-remote-name team OWNER/FORK [DIRECTORY]` registers a named parent on POSIX, without fetching it or changing origin tracking. Use the long flag only, with a GitCode API token, a new destination in a trusted stable parent directory and no Git flags. Both metadata reads are fixed-host Bearer GETs; the fork and independently read parent's exact IDs and names must agree. Returned URLs are never followed. Native Git clones only the fork and does not receive the CLI token. This opt-in mode supports simple Git configuration only; it rejects rewrites, Git config includes, credential helpers, custom remotes/templates/hooks and unknown settings or Git environment controls rather than overriding them. A failed native clone or remote setup exits nonzero and may leave the new destination for inspection; it never reuses an existing path. No guarantee about future Git configuration changes. The GitCode-targeted gh proxy still refuses both upstream options.

## Default GitCode repository in a checkout

```sh
gc repo set-default upstream             # existing GitCode remote name
gc repo set-default owner/repo            # exact name as written in one GitCode remote
gc repo set-default --view
gc repo set-default --unset
```

This is a **partial, read-only** approximation of `gh repo set-default`. The local Git setting is shared across linked worktrees. Setting, viewing and unsetting it do not require authentication or network access, and leave fetch/push URLs and native `gh` configuration unchanged. The pin uses one canonical GitCode **fetch** URL declared directly in this repository’s local config. Remotes provided only by includes or other config scopes cannot be pinned. Use the remote name if multiple remotes match an owner/repo. There is no interactive picker or lookup of fork parents.

**Only direct `gc repo view`, `gc repo read-file`, and `gc repo read-dir` use this default.** A supplied repository argument or `-R` takes precedence; an empty selector is an error. With no pin these commands use origin. With a malformed pin, removed/repointed remote, ambiguous URL, or URL rewrite they stop instead of reading from origin. Set the default again, unset it, or select an explicit repository.

**Do not assume a subsequent write uses the repository you just viewed.** Issues, PRs (including creation, branch inference and checkout), releases, Actions, label/discussion commands, raw API calls and all repository-management commands retain their existing targeting. To write to the repository you viewed, specify it explicitly with `-R` where supported. The optional `gh` proxy does not consult this pin or forward GitCode `repo set-default` commands.

## GitCode differences and limitations

| Area | Difference in `gc` |
| --- | --- |
| Authentication | Legacy requests can carry an `access_token` query parameter. [Direct REST](gitcode-rest-cli.md), typed search and bounded status reads use Bearer headers. Keep credentials and request URLs out of logs. |
| Issue create/update API | GitCode issue create/update sends `repo` in the request body. Updates also require `title`; close/reopen and partial edits preserve the fetched title and refuse to write if it is unavailable. |
| Personal Issue status | Direct `gc issue status -R OWNER/REPO` reads only [repository issues](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-issues/) assigned to or created by the active account, verifying repository and actor IDs as well as names. It never reads the account-wide issue feed. Text marks mentions unavailable; `--json mentioned` returns `null`. Separately, `issue list --mention @me` matches literal mentions locally in titles and descriptions only, excluding comments. It cannot be combined with `--web`. The GitCode-targeted proxy refuses `gh issue status`. |
| PR status | `gc pr status -R OWNER/REPO -c` (`--conflict-status`) reads one [page](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-pulls/) of up to 20 open PRs (default 1; `--page 2` for the next). PRs may move between reads. Each [detail](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-pulls-number/) supplies only `mergeable_state.conflict_passed`: passed, failed or unknown for absent/non-boolean values. This cannot establish merge readiness. A failed detail or inconsistent identity aborts the report. Without `-c` there are no conflict detail reads. The proxy refuses `gh pr status`. |
| PR status JSON | `gc pr status --json number,title` approximates [gh’s personal status](https://cli.github.com/manual/gh_pr_status): `currentBranch` needs a unique open head match on the first page; `createdBy` and `needsReview` use the first 100 open PRs per query and GitCode reviewer semantics. With `-c` or `--scope`, JSON is a flat array. For authored PRs also see `gc pr list -s open -A @me --json number,title`. |
| Personal PR queues | `gc pr status --scope need_my_review` lists open PRs in that provider queue **across repositories**, even inside a checkout. Add `-R OWNER/REPO` to keep only that exact base repository. Choose one [GitCode scope](https://atomgit-api-doc.atomgit.com/10.users/185.list_authorized_users_pull_request_list.html): `created_by_me`, `assigned_to_me`, `need_my_approve` or `need_my_review`. The last two are distinct provider filters, not a local interpretation of assignees, approval decisions or merge readiness. This mode has no conflict checks, gh proxy or current-branch group. |
| PR squash | `--squash` sends `merge_method=merge` and the separate boolean `squash=true`, following the current GitCode contract. |
| PR checkout and branch deletion | Require a fully qualified source repository identity and full head SHA. Fetch uses the source repository's canonical HTTPS URL and verifies the fetched commit. Deletion uses an explicit SHA lease so concurrent pushes are preserved. Missing/contradictory source metadata is rejected; a bare repository name or `head.ref` alone is insufficient. Native Git HTTPS credentials must be available. URL rewrites that change the effective fetch/push URL are refused; accepted operations pin a command-scoped target without changing saved Git configuration. |
| Write outcomes | A merge must explicitly report `merged=true` (or integer `1`) before success or branch deletion. Redirects, accepted-but-pending responses, malformed JSON and unexpected empty responses are errors. If the outcome is uncertain, verify the remote state before retrying. A completed merge/close followed by refused branch deletion exits nonzero and reports that partial result. |
| PR inline comments | GitCode uses `path + position`, where `position` is an absolute file line. `--line` validates against the PR diff and passes the line through; `--position` bypasses diff validation. `--side` only selects the validation side and is not sent to GitCode, so LEFT anchoring is best-effort. Selecting a commit is unsupported. |
| PR review changes | `--approve` uses [native approval](https://docs.gitcode.com/en/docs/apis/post-api-v-5-repos-owner-repo-pulls-number-review/). Unlike older gc versions, `--request-changes` exits nonzero **without posting**: no equivalent blocking review action was verified. Use `--comment` only if ordinary feedback is intended. |
| PR merge guards | The [merge request schema](https://docs.gitcode.com/en/docs/apis/put-api-v-5-repos-owner-repo-pulls-number-merge/) does not document an expected head or per-PR auto-merge enable/disable. The returned SHA is not an input precondition. `--match-head-commit`, `--auto` and `--disable-auto` refuse; no read-then-unconditional merge or polling fallback. |
| PR update/revert/lock | `gc pr update-plan NUMBER -R OWNER/REPO` is a **read-only** comparison for an open PR whose head and base are both explicitly identified as belonging to the selected repository. It reports the two recorded commit SHAs, their merge base and their relationship. It does not consult live branch tips, check conflicts/permissions or update a branch. It rejects a fork, incomplete or truncated evidence, or a PR that visibly changes during the reads. See the [SSH write requirements](#command-guide) for update and revert. The [PR API index](https://docs.gitcode.com/en/docs/apis/get-api-v-5-repos-owner-repo-pulls-number/) does not establish conversation lock/unlock writes. The GitCode-targeted `gh` proxy does not route either `pr update-plan` or `pr update-branch`. |
| Issue links, moderation and transfer | For same-repository creation, gc [reads linked names](https://atomgit-api-doc.atomgit.com/3.issues/73.get_the_list_of_branches_associated_with_the_issue.html) before creating the branch and checks again afterward. A changed set stops the update. To add a missing link it [PUTs the entire list](https://docs.gitcode.com/en/docs/apis/put-api-v-5-repos-owner-repo-issues-number-related-branches/) including the new branch, then verifies the response and readback. Concurrent edits can still be lost. Link failure skips checkout and leaves the branch; inspect both before retrying. The [Issue API index/update schema](https://docs.gitcode.com/en/docs/apis/patch-api-v-5-repos-owner-issues-number/) does not establish lock/unlock, pin/unpin, or transfer. No close-and-copy or label emulation is attempted. |
| Issue deletion | `gc issue delete` relies on GitCode issue deletion behavior that is not documented in the public API and may change. |
| Draft/readiness operations | `gc pr ready --undo` toggles draft state through the GitCode PR update capability; behavior may differ from GitHub draft PR semantics. |
| Repository sync | `gc repo sync [-b BRANCH]` syncs one remote fork branch from its parent, never all branches. See [fork sync](repo-sync.md); arbitrary `--source`, `--force` and local sync are not supported. |
| Filter repositories by archive state | Direct `gc repo list [OWNER] --archived` or `--no-archived` filters the existing [authenticated](https://docs.gitcode.com/docs/apis/get-api-v-5-user-repos/), [public user](https://docs.gitcode.com/en/docs/users/#5-get-the-public-repositories-of-a-user), or [organization](https://docs.gitcode.com/docs/apis/get-api-v-5-orgs-org-repos/) list. Status is a response field, not a query or visibility selector. Filters are applied before `--limit` without detail requests. Each fetched page is checked for malformed rows and missing or duplicate repository IDs before applying the limit. An unverified match, invalid pagination, or reaching the 100-page scan ceiling without determining the result fails without partial output. Omit both flags to keep unknown rows (`--json nameWithOwner,isArchived` reports `null`). The GitCode-targeted gh proxy refuses both flags. |
| Repository archive | `gc repo view --json isArchived` reads the [repository status](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo/) and reports `null` if the state is unknown or contradictory. `repo archive` and `repo unarchive` confirm then verify the [organization-scoped status update](https://docs.gitcode.com/docs/apis/put-api-v-5-org-org-repo-repo-status/): `2` archives and `0` restores. Check the target (default origin) before using `--yes`. |
| Repository topics and deploy keys | `repo edit --add-topic/--remove-topic` replaces the GitCode project label list after reading it. Avoid concurrent edits. Separate settings writes can partially succeed; `--visibility` requires `--accept-visibility-change-consequences`. Repository deploy keys are unavailable. |
| Browser flows | `--web` opens the corresponding GitCode page; browser-created content depends on GitCode's web UI. |

Personal status uses `GET /api/v5/user/pulls` with an explicit scope and `state=open`. GitCode does not document a repository parameter. Only with `-R`, gc first reads [repository metadata](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo/) on the same API origin to resolve the numeric repository ID and canonical `full_name`, including accepted ASCII case variants of the requested path. It filters the account-wide results locally by both the PR's `base.repo.full_path` and `base.repo.id`, never the fork's head. Only base repository, PR number and title are printed. The command reads up to ten pages (100 PRs each) and verifies an empty last page, with a 16 MiB total response budget, including at most 1 MiB for the optional repository lookup. A failed request, missing identity, repeated row or limit hit fails the whole report instead of reporting zero or partial matches. It uses [Bearer header authentication](https://docs.gitcode.com/docs/apis/) only. The endpoint references describe a query token, but the Bearer-only requests passed live GitCode acceptance for all four scopes. No query-token retry is attempted.

GitCode's English examples for the [authenticated user list](https://docs.gitcode.com/en/docs/apis/get-api-v-5-user-repos/), [organization list](https://docs.gitcode.com/en/docs/apis/get-api-v-5-orgs-org-repos/), and [repository detail](https://docs.gitcode.com/en/docs/apis/get-api-v-5-repos-owner-repo/) use `start` or `close` for the same repository IDs shown with Chinese labels. The new list filter and `isArchived` list projection recognize these exact literals alongside the documented 0/2 codes and existing Chinese labels. The [separate AtomGit API reference](https://atomgit-api-doc.atomgit.com/en/10.users/172.get_user_s_specific_repository.html) targets `api.atomgit.com` and uses different spellings; they are not assumed for GitCode. This is documentation and offline fixture evidence, not live validation. `repo view` parsing is unchanged.

On POSIX, saved token configuration uses a private directory (`0700`), atomic file replacement (`0600`), and rejects linked storage. HTTP transport logs and raised errors redact the active token. Windows file privacy relies on the user's profile ACL.

The squash/title contracts were checked against the [merge](https://docs.gitcode.com/docs/apis/put-api-v-5-repos-owner-repo-pulls-number-merge) and [Issue update](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-issues-number) documentation on 2026-10-30. Offline contract checks do not establish live sandbox compatibility.

### Repository-scoped issue status

For scripts use `gc issue status -R owner/repo --json assigned,createdBy` or `--jq '.assigned[].title'`.
Alternatively select issue fields across groups with `--json number,title,url,comments`. Keep group names and field names separate. `comments` is a count here. Treat selected bodies as potentially sensitive.
Each queue is limited to ten pages of 50 issues and must reach an empty terminal page. A malformed or repeated row,
an unconfirmed identity, a rate limit, or an unexhausted scan gives an error, without a partial report. These are
sequential reads of open issues, not a transaction. Offline contracts are not live provider acceptance.

The [list endpoint](https://docs.gitcode.com/en/docs/apis/get-api-v-5-repos-owner-repo-issues/) describes
`assignee` as an ID. In a read-only GitCode comparison the login returned the expected issues, while the
opaque user ID returned 404. The command sends the authenticated login for both `assignee` and `creator`,
then checks each returned actor against both login and ID. It does not retry with another selector.

Provider pagination hints, including first, previous, next, and last links, must agree with
the requested page, repository, and filters and with the pages actually
received. The command never follows response links. Without `-R`, only an
unambiguous GitCode origin is accepted.

The SDK's `IssueAdapter.status` uses the same verified queues and retains the
`AdapterActionResult` wrapper. The standard `GitCodeClient` reuses its own
HTTP transport for bounded, bearer-only calls; a custom client must explicitly
implement `read_issue_status_page(endpoint, params)`, returning the bounded
JSON value, headers, and exact canonical request URL without retries or
redirects. The standard client allows no query on account or repository
metadata, and only the bounded open-issue pagination and exactly one author
or assignee filter on repository queues. Unsupported clients fail before
their token is read.

`gc repo view OWNER/REPO --json stargazerCount` reads the repository detail once. It returns the native nonnegative integer star count (including zero), or `null` if unavailable. The existing `stargazers` key and repository list output are unchanged.
