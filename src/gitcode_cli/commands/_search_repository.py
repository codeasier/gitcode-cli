"""Explicit, single-repository fallbacks for search code and search commits."""

from __future__ import annotations

import re
from datetime import datetime

import click

from .._redact import redact
from ..helptext import GCSectionCommand, set_gc_help
from ..repo import resolve_repo
from ..services.search import SearchDetails
from ..services.search_repository import FILE_LIMIT, RepositorySearch
from ..utils import open_in_browser, safe_echo
from ._listing_output import listing_options, render_listing, selected_fields
from ._search_details import _repository_matches
from ._search_filters import _comparison, _count, _date, values

CODE = ("path", "repository", "sha", "textMatches", "url")
COMMITS = ("author", "commit", "committer", "parents", "repository", "sha", "url")
LANGUAGES = {
    "python": ("py", "pyi", "pyw"),
    "javascript": ("js", "jsx", "mjs", "cjs"),
    "typescript": ("ts", "tsx", "mts", "cts"),
    "rust": ("rs",),
    "go": ("go",),
    "java": ("java",),
    "c": ("c", "h"),
    "c++": ("cpp", "cc", "cxx", "hpp", "hxx"),
    "c#": ("cs",),
    "ruby": ("rb",),
    "shell": ("sh", "bash", "zsh"),
    "html": ("html", "htm"),
    "css": ("css",),
    "php": ("php",),
    "swift": ("swift",),
    "kotlin": ("kt", "kts"),
    "scala": ("scala",),
    "lua": ("lua",),
    "sql": ("sql",),
    "markdown": ("md", "markdown"),
    "json": ("json",),
    "yaml": ("yaml", "yml"),
}


def _common(f):
    f = click.option("--owner", multiple=True, help="Match the explicit repository owner (repeat or comma-separate).")(
        f
    )
    f = click.option("-w", "--web", is_flag=True, help="Open the first matching file or commit in GitCode.")(f)
    f = click.option("-R", "--repo", multiple=True, help="Required: one explicit [gitcode.com/]OWNER/REPO.")(f)
    f = click.option("-L", "--limit", type=click.IntRange(1, 1000), default=30, show_default=True, help="Result cap.")(
        f
    )
    return listing_options(click.pass_context(f))


def _reader(ctx, repo, keywords, web, fields):
    if web and fields:
        raise click.UsageError("--web cannot be combined with JSON output.")
    targets = (*repo, *((ctx.obj["app"].repo,) if ctx.obj["app"].repo is not None else ()))
    if len(targets) != 1 or not targets[0].strip():
        raise click.UsageError("Specify exactly one --repo OWNER/REPO; global search is unavailable.")
    query = " ".join(keywords).strip()
    if keywords and not query:
        raise click.UsageError("Empty keyword.")
    owner, name = resolve_repo(targets[0])
    return RepositorySearch(owner, name, ctx.obj["app"].token), query.casefold()


def _output(reader, rows, fields, jq_query, template, web):
    for warning in sorted(reader.warnings):
        safe_echo(f"warning: {warning}", err=True)
    if web:
        if rows:
            open_in_browser(rows[0]["url"])
        else:
            safe_echo("No match to open in the scanned results.", err=True)
        return

    def display(items):
        for item in items:
            text = (
                item["path"] if "path" in item else f"{item['sha'][:12]}\t{item['commit']['message'].split(chr(10))[0]}"
            )
            safe_echo("".join(c if c.isprintable() or c == "\t" else " " for c in text))

    render_listing(rows, fields, jq_query, template, display)


def _fragment(reader, head, entry, modes, query, size):
    path_match = "path" in modes and query in entry.path.casefold()
    if not path_match and "file" not in modes:
        return None
    if path_match and size is None:
        return entry.path
    raw = reader.blob(head, entry)
    if raw is None or (size and not size(len(raw) / 1024)):
        return None
    if path_match:
        return entry.path
    text = reader.text(raw)
    if text:
        for line in redact(text, reader.token).splitlines():
            pos = line.casefold().find(query)
            if pos >= 0:
                return line[max(0, pos - 60) : pos + 180]
    return None


@click.command("code", cls=GCSectionCommand)
@click.argument("keywords", nargs=-1, required=True)
@click.option("--extension", help="Filter by file extension, e.g. py.")
@click.option("--filename", help="Exact basename.")
@click.option(
    "--language", type=click.Choice(list(LANGUAGES), case_sensitive=False), help="Infer by file extension only."
)
@click.option("--size", help="Verified bytes / 1024 (KiB): integer, comparison or range. Requires a contents read.")
@click.option("--match", multiple=True, help="file (default), path, or file,path.")
@_common
def search_code(
    ctx, keywords, repo, limit, extension, filename, match, json_fields, jq_query, template, owner, language, size, web
):
    """Search one explicit repository's default branch for a literal phrase.

    Case-insensitive, one line at a time. Scans up to 10 tree pages of 100
    entries total across directories and reads up to 30 regular UTF-8 files
    (1 MiB each, 2 MiB per response). Skips links and submodules. Path-only
    searches read no contents unless --size is used. textMatches contains one short fragment per file.
    Truncation warnings go to stderr. No global index or GitHub qualifiers.
    """
    fields = selected_fields(json_fields, CODE, jq_query, template)
    reader, query = _reader(ctx, repo, keywords, web, fields)
    owners = values(owner)
    check_size = _comparison(size, _count) if size is not None else None
    modes = values(match) or {"file"}
    if modes - {"file", "path"} or filename == "" or (extension is not None and not extension.lstrip(".")):
        raise click.UsageError("Use --match file or path and nonempty filename/extension filters.")
    rows = []
    for head, entry in reader.tree() if not owners or reader.owner.casefold() in owners else ():
        if filename and entry.name != filename:
            continue
        if extension and not entry.name.casefold().endswith("." + extension.lstrip(".").casefold()):
            continue
        if language and not entry.name.casefold().endswith(tuple("." + ext for ext in LANGUAGES[language])):
            continue
        if (modes == {"file"} or check_size) and reader.files_read >= FILE_LIMIT:
            reader.warnings.add(f"content scan truncated at {FILE_LIMIT} files")
            break
        fragment = _fragment(reader, head, entry, modes, query, check_size)
        if fragment is not None:
            rows.append(reader.code_result(head, entry, fragment))
            if web:
                break
            if len(rows) == limit:
                reader.warnings.add("scan stopped at --limit; more matches may exist")
                break
    _output(reader, rows, fields, jq_query, template, web)


def _person(row, role):
    person = row["commit"].get(role)
    return person if isinstance(person, dict) else {}


def _timestamp(row, role):
    value = _person(row, role).get("date")
    try:
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo:
                return parsed.timestamp()
    except (ValueError, OverflowError):
        pass
    raise click.ClickException(f"Cannot sort: missing or invalid {role} timestamp.")


def _commit_predicate(query, sha, parent, merge, options, tree):
    for prefix in (sha, parent, tree):
        if prefix is not None and not re.fullmatch("[a-fA-F0-9]{4,40}", prefix):
            raise click.UsageError("Use a 4–40 character hexadecimal SHA prefix.")
    if any(value is not None and not value.strip() for value in options.values()):
        raise click.UsageError("Empty commit filter.")
    dates = {
        role: _comparison(options[role + "_date"], _date) for role in ("author", "committer") if options[role + "_date"]
    }

    def matches(row):
        if query not in row["commit"]["message"].casefold() or (sha and not row["sha"].startswith(sha.lower())):
            return False
        parents = row["parents"]
        if parent or merge:
            if not isinstance(parents, list) or not all(
                isinstance(p, dict) and isinstance(p.get("sha"), str) for p in parents
            ):
                raise click.ClickException("Cannot verify commit parents.")
            if merge and len(parents) < 2:
                return False
            if parent and not any(p["sha"].lower().startswith(parent.lower()) for p in parents):
                return False
        return all(_person_matches(row, role, dates.get(role), options) for role in ("author", "committer"))

    return matches


def _person_matches(row, role, date_filter, options):
    person = _person(row, role)
    account = row[role]
    login = account.get("login") if isinstance(account, dict) else None
    for suffix, value in (("", login), ("_name", person.get("name")), ("_email", person.get("email"))):
        expected = options[role + suffix]
        if expected and (not isinstance(value, str) or value.casefold() != expected.casefold()):
            return False
    if date_filter:
        try:
            return date_filter(_date(str(person.get("date"))[:10]))
        except ValueError:
            return False
    return True


@click.command("commits", cls=GCSectionCommand)
@click.argument("keywords", nargs=-1)
@click.option("--author", help="Author login.")
@click.option("--author-name", help="Exact Git author name.")
@click.option("--author-email", help="Exact Git author email.")
@click.option("--author-date", help="Authored calendar date, comparison or range.")
@click.option("--committer", help="Committer login.")
@click.option("--committer-name", help="Exact Git committer name.")
@click.option("--committer-email", help="Exact Git committer email.")
@click.option("--committer-date", help="Committed calendar date, comparison or range.")
@click.option("--hash", "sha", help="Commit SHA prefix.")
@click.option("--parent", help="Parent SHA prefix.")
@click.option("--tree", help="Tree SHA prefix; requires commit.tree.sha, up to 10 extra detail requests.")
@click.option("--visibility", multiple=True, help="Verify explicit repository visibility: public, private or internal.")
@click.option("--merge", is_flag=True, help="Only commits with multiple parents.")
@click.option("--sort", type=click.Choice(["best-match", "author-date", "committer-date"]), default="best-match")
@click.option("--order", type=click.Choice(["asc", "desc"]), default="desc", help="Direction for date sorts.")
@_common
def search_commits(
    ctx,
    keywords,
    repo,
    limit,
    sha,
    parent,
    merge,
    sort,
    order,
    json_fields,
    jq_query,
    template,
    owner,
    web,
    tree,
    visibility,
    **options,
):
    """Search default-branch commit messages in one explicit repository.

    Literal case-insensitive phrase. Reads up to 5 pages of 50 commits
    (2 MiB per response). Date sorting applies only to this window; best-match
    retains API order. No global index. Truncation warnings go to stderr.
    """
    fields = selected_fields(json_fields, COMMITS, jq_query, template)
    reader, query = _reader(ctx, repo, keywords, web, fields)
    matches = _commit_predicate(query, sha, parent, merge, options, tree)
    owners, flags = values(owner), values(visibility)
    if flags - {"public", "private", "internal"}:
        raise click.UsageError("Expected public, private or internal visibility.")
    allowed = not owners or reader.owner.casefold() in owners
    if allowed and flags:
        metadata = SearchDetails(reader.token).get(reader.repository["nameWithOwner"], "repositories")
        allowed = _repository_matches(metadata, {"visibility": flags})
    rows = []
    for row in reader.commits() if allowed else ():
        if matches(row) and (not tree or reader.commit_tree(row).startswith(tree.lower())):
            rows.append(row)
            if web and sort == "best-match":
                break
            if sort == "best-match" and len(rows) == limit:
                reader.warnings.add("scan stopped at --limit; more matches may exist")
                break
    if sort != "best-match":
        rows.sort(key=lambda row: _timestamp(row, sort.split("-")[0]), reverse=order == "desc")
    if len(rows) > limit:
        reader.warnings.add("results truncated at --limit")
    _output(reader, rows[:limit], fields, jq_query, template, web)


set_gc_help(search_code, gc_json_fields=CODE)
set_gc_help(search_commits, gc_json_fields=COMMITS)
