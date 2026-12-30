# Global search

Use `gc search repos`, `gc search issues`, `gc search prs`, and `gc search users`
for keyword search. The available filters, sort fields, and JSON fields are
listed by each command's `--help`. Search does not interpret GitHub's raw
qualifier syntax. Issues and PRs accept a keyword or filters alone. Local filters run before `--limit` across at most 100 indexed pages. Repository detail filters share a 30-request budget; narrow broad queries. `--web` opens general keyword search without filters. `search repos --topic` matches GitCode project labels.

```bash
gc search repos parser --include-forks false --sort stars --order desc --json fullName,isFork,watchersCount
```

By default, `gc search repos` uses the [repository search endpoint][gitcode-repos]
without a fork filter. To request only original repositories, pass
`--include-forks false`. This sends `fork=false` on each page and fails without
printing results if a returned row is a fork or lacks a definite non-fork
marker. It does not guarantee that every matching repository is indexed.

`--json isFork` reports the fork marker on each returned row, not whether forks
were included in the index. A boolean or integer 0/1 becomes a JSON boolean;
a missing or unrecognized marker becomes `null` in an unfiltered search.

Use `--json fullName,isPrivate` to show whether each repository is explicitly
marked private. Missing or malformed private markers give `null`, as do rows
marked both private and public. A non-public repository is not necessarily
private. This output field does not filter the search or make private
repositories discoverable.

Two modes are unavailable: including forks alongside originals (or selecting
only forks), and sorting by watch count. The [AtomGit reference][repos]
describes both inclusion and watch sorting, but in [live GitCode verification][live]
the inclusion request omitted known matches, and the watch sort returned the
same non-monotonic counts in both orders. The [GitCode reference][gitcode-repos]
also restricts fork inclusion and does not list a watch sort. The CLI rejects
these modes before searching rather than printing incomplete or misordered
results. `watchersCount` remains available as a JSON output field. Repository
search is direct-only, not available through the gh proxy.

Repository search sends the configured token only in the Bearer authorization
header on each page. A 401 is an authentication failure: the command does not
retry with a URL token or print an earlier page as a successful result.
Anonymous access to this endpoint is not guaranteed.

```bash
gc search prs "improve telemetry" --sort updated --limit 25 --json number,title,state,repository,url
```

Pull request search uses the [documented typed search endpoint][typed] on
`api.gitcode.com` ([same contract as AtomGit][hosts]). It is not a repository scan.
The endpoint returns open, merged and closed PRs; the command reports these as
`OPEN`, `MERGED`, and `CLOSED`. Dates retain the API's UTC+8 timestamp format.
`search prs --state`, `--author` and `--repo` filter indexed matches locally.
Closed includes merged PRs. `--mentions` checks literal mentions in title or body,
excluding comments. For a repository list independent of the search index use `gc pr list -R OWNER/REPO`.
For PR details not present in search results, use `gc pr view`.

`gc search prs` requests up to 10 results per page, stopping at the requested
limit (30 by default) or the final API page, with a CLI maximum of 1,000
results. Invalid, incomplete, or overlapping pages cause an error instead of
returning partial success. A configured token is sent only in the
authorization header for this endpoint; without one, results are public.

The [official search API index][index] lacks global code and commit search.
`gc search code parser -R OWNER/REPO` and `gc search commits parser -R OWNER/REPO`
require one explicit repository and match a case-insensitive literal on its default
branch. Code scans at most ten tree pages of 100 across directories and 30 regular
UTF-8 files (1 MiB each), skipping symlinks and submodules. `--match path` avoids
content reads unless `--size` is set (bytes divided by 1024). `--language` uses
file extensions. Commit message search reads up to five pages of 50 and sorts within
that window. `--tree` allows up to ten extra commit lookups. For code and commits,
`--web` opens the first match. Check stderr for truncation before relying on a negative result.

For issues and PRs, `--commenter` and `--involves` need an explicit repository.
The scan considers up to 100 comments per result and shares a budget of 30
requests for details and comments. Literal mentions can miss other forms of participation.

[typed]: https://atomgit-api-doc.atomgit.com/en/4.search/461.search_by_type.html
[hosts]: https://atomgit-api-doc.atomgit.com/en/guide/1.quick-start.html
[index]: https://atomgit-api-doc.atomgit.com/llms.txt

[repos]: https://atomgit-api-doc.atomgit.com/en/4.search/82.search_repositories.html
[gitcode-repos]: https://docs.gitcode.com/docs/apis/get-api-v-5-search-repositories/
[live]: https://github.com/codeasier/gitcode-cli/pull/214#issuecomment-7126159859
