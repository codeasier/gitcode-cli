"""Bounded subset of gh skill with confirmed updates and publication."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

import click

from ..adapters.capabilities import unsupported
from ..context import AppContext
from ..formatters import output_result
from ..helptext import GCSectionGroup, set_gc_help
from ..services.releases import ReleaseService
from ..services.repos import RepoService
from ..services.search import SearchService
from ..utils import confirm
from . import _skill_files as files
from . import _skill_state as state

SHARED = ("github-copilot", "cursor", "codex", "gemini-cli", "opencode", "universal")
USER = {
    "github-copilot": ".copilot/skills",
    "claude-code": ".claude/skills",
    "cursor": ".cursor/skills",
    "codex": ".agents/skills",
    "gemini-cli": ".gemini/skills",
    "opencode": ".config/opencode/skills",
    "universal": ".agents/skills",
}
PROJECT = {**dict.fromkeys(SHARED, ".agents/skills"), "claude-code": ".claude/skills"}
FIELDS = ("agentHosts", "path", "pinned", "scope", "skillName", "sourceURL", "version")
SEARCH_FIELDS = ("description", "namespace", "path", "repo", "skillName", "stars")


class _SkillGroup(GCSectionGroup):
    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except (OSError, UnicodeError) as exc:
            raise click.ClickException("Cannot access skill files safely. Check paths, permissions and UTF-8.") from exc


@click.group("skill", cls=_SkillGroup)
def skill_group():
    """Inspect and copy agent skills (preview). Only install trusted content."""


def _client(app: AppContext):
    client = app.client()
    click.get_current_context().call_on_close(client.close)
    return client


def _roots(custom: str | None, scope: str | None, agent: str | None):
    if custom is not None:
        if not custom:
            raise click.UsageError("--dir cannot be empty.")
        yield Path(custom).absolute(), "custom", []
        return
    if scope != "user":
        cwd = Path.cwd()
        project = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), None)
        if project is not None:
            yield from _hosts(project, PROJECT, "project", agent)
        elif scope == "project":
            raise click.ClickException("Project scope requires a Git repository. Use --dir or --scope user.")
    if scope != "project":
        yield from _hosts(Path.home(), USER, "user", agent)


def _hosts(base: Path, hosts: dict[str, str], scope: str, agent: str | None):
    for dest in dict.fromkeys(hosts.values()):
        names = [key for key, path in hosts.items() if path == dest]
        if not agent or agent in names:
            yield base / dest, scope, names


def _installed(root: Path):
    try:
        with files.directory(root) as fd, os.scandir(fd) as entries:
            for index, entry in enumerate(entries):
                if index >= files.MAX_ENTRIES:
                    raise click.ClickException("Too many installed skill entries.")
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                    continue
                files.check_path(entry.name)
                with files.directory(root / entry.name) as child:
                    try:
                        info = os.stat(files.MANIFEST, dir_fd=child, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISREG(info.st_mode):
                        yield entry.name
    except FileNotFoundError:
        return


@skill_group.command("list")
@click.option("--agent", type=click.Choice(list(USER)))
@click.option("--scope", type=click.Choice(["user", "project"]))
@click.option("--dir", "custom")
@click.option("--json", "fields", help=", ".join(FIELDS))
@click.option("-q", "--jq")
@click.option("-t", "--template")
def list_skills(agent, scope, custom, fields, jq, template):
    """List installed directories. Unverified tracking fields are null."""
    if fields is not None and any(f.strip() not in FIELDS for f in fields.split(",")):
        raise click.UsageError("Choose JSON fields from: " + ", ".join(FIELDS))
    rows = []
    for root, level, hosts in _roots(custom, scope, agent):
        for name in sorted(_installed(root)):
            record = state.load(root / name)
            rows.append(
                {
                    "agentHosts": hosts,
                    "scope": level,
                    "path": str(root / name),
                    "skillName": name,
                    "sourceURL": None,
                    "version": None,
                    "pinned": None,
                    **(record.fields() if record else {}),
                }
            )

    def show(items):
        for item in items:
            click.echo(f"{item['skillName']}\t{item['scope']}\t{item['path']}")

    output_result(rows, fields, jq, template, show)


def _select(paths: list[str], selector: str | None) -> list[str]:
    dirs = sorted(p[:-9] for p in paths if p.endswith("/SKILL.md"))
    if selector:
        exact = selector.removesuffix("/SKILL.md")
        if exact in dirs or selector != exact or exact.count("/") > 1:
            dirs = [exact] if exact in dirs else []
        else:
            dirs = [p for p in dirs if p.endswith("/" + exact)]
        if len(dirs) > 1:
            raise click.ClickException("Ambiguous skill; specify the exact path.")
    else:
        dirs = [p for p in dirs if "/" not in p or "skills" in p.split("/")[-3:-1]]
    if not dirs:
        raise click.ClickException("No matching skill directories found.")
    return dirs


def _collection(root: Path, hidden: bool) -> tuple[Path, list[str]]:
    paths = files.local_files(root, hidden)
    if files.MANIFEST in paths:
        files.check_path(root.name)
        return root.parent, [f"{root.name}/{path}" for path in paths]
    return root, paths


def _source(app: AppContext, repository: str, local: bool, hidden: bool, ref: str | None, expected_id=None):
    if local:
        if ref is not None:
            raise click.UsageError("Local skills do not support versions.")
        if not repository or not repository.isprintable():
            raise click.UsageError("Provide a local source directory.")
        root, paths = _collection(Path(repository).absolute(), hidden)

        def read(path: str) -> bytes:
            with files.directory((root / path).parent) as fd:
                return files.read_file(fd, Path(path).name)

        return paths, read, state.Source(str(Path(repository).absolute()), True, None, None, False)
    repository = _repository(repository)
    owner, repo = repository.split("/")
    remote = files.Remote(RepoService(_client(app)), owner, repo, ref, expected_id)
    source = state.Source(repository, False, remote.identity, remote.sha, ref is not None)
    return remote.files(hidden), remote.read, source


def _repository(repository: str) -> str:
    repository = repository.removeprefix("gitcode.com/")
    files.check_path(repository)
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        raise click.UsageError("Use a GitCode OWNER/REPO.")
    return repository


def _bundles(dirs, paths, read):
    bundles: dict[str, dict[str, bytes]] = {}
    size = count = 0
    for directory in dirs:
        name = directory.split("/")[-1]
        if name in bundles:
            raise click.ClickException("Duplicate destination skill name.")
        bundle: dict[str, bytes] = {}
        for path in paths:
            if not path.startswith(directory + "/"):
                continue
            count += 1
            if count > files.MAX_FILES:
                raise click.ClickException("Too many skill files.")
            relative = path[len(directory) + 1 :]
            if any(part.startswith(".") for part in relative.split("/")):
                raise click.ClickException("Hidden skill assets are not supported.")
            data = read(path)
            size += len(data)
            if size > files.MAX_TOTAL:
                raise click.ClickException("Skills exceed 8 MiB.")
            bundle[relative] = data
        files.validate(name, bundle[files.MANIFEST])
        bundles[name] = bundle
    return bundles


def _version(skill: str | None, pin: str | None = None):
    if skill is not None:
        skill, sep, ref = skill.partition("@")
        files.check_path(skill)
        if sep:
            if pin is not None:
                raise click.UsageError("Use either @version or --pin.")
            pin = ref
    if pin is not None:
        files.check_path(pin)
    return skill, pin


@skill_group.command("preview")
@click.argument("repository")
@click.argument("skill", required=False)
@click.option("--allow-hidden-dirs", is_flag=True)
@click.pass_obj
def preview(obj, repository, skill, allow_hidden_dirs):
    """List skills or display a GitCode skill[@ref] as plain text."""
    selector, ref = _version(skill)
    paths, read, _ = _source(obj["app"], repository, False, allow_hidden_dirs, ref)
    for directory in _select(paths, selector):
        click.echo(directory)
        if selector:
            for path in sorted(paths):
                if path.startswith(directory + "/"):
                    click.echo("  " + path[len(directory) + 1 :])
            text = read(directory + "/SKILL.md").decode("utf-8")
            click.echo("".join(c for c in text if c.isprintable() or c in "\n\t"))


@skill_group.command("install")
@click.argument("repository")
@click.argument("skill", required=False)
@click.option("--agent", type=click.Choice(list(USER)), default="github-copilot")
@click.option("--scope", type=click.Choice(["project", "user"]), default="project")
@click.option("--dir", "custom")
@click.option("--from-local", is_flag=True)
@click.option("--allow-hidden-dirs", is_flag=True)
@click.option("--all", "every", is_flag=True)
@click.option("--pin", help="Select a ref and skip automatic update checks.")
@click.option("-f", "--force", is_flag=True, help="Unsupported: overwrites are disabled.")
@click.option("--upstream", is_flag=True, help="Unsupported: source redirects are disabled.")
@click.pass_obj
def install(obj, repository, skill, agent, scope, custom, from_local, allow_hidden_dirs, every, pin, force, upstream):
    """Copy trusted skills from GitCode default branch or a local collection.

    POSIX only. Copies have no executable permissions. Omit SKILL
    to list candidates. Only simple scalar frontmatter is supported.
    """
    if force or upstream:
        raise unsupported("SKILL_REPLACE")
    if every and skill:
        raise click.UsageError("Choose a skill or --all.")
    selector, ref = _version(skill, pin)
    paths, read, src = _source(obj["app"], repository, from_local, allow_hidden_dirs, ref)
    dirs = _select(paths, selector)
    if not every and not skill:
        for path in dirs:
            click.echo(f"{path.split('/')[-1]}\t{path}")
        return
    root, _, _ = next(_roots(custom, scope, agent))
    bundles = _bundles(dirs, paths, read)
    state.prepare()
    files.install(root, bundles)
    for path in dirs:
        name = Path(path).name
        state.save(root / name, state.Record(src, path, state.digest(bundles[name])))
    click.echo(f"Installed {len(bundles)} skill(s).")
    if not src.local and not src.identity:
        click.echo("Missing repository ID; updates are disabled for this source.", err=True)


@skill_group.command("publish")
@click.argument("directory", default=".")
@click.option("--dry-run", is_flag=True)
@click.option("--fix", is_flag=True, help="Unavailable: automatic YAML rewriting is disabled.")
@click.option("--tag")
@click.pass_obj
def publish(obj, directory, dry_run, fix, tag):
    """Validate locally or confirm a release for an existing GitCode tag.

    Use gc -R OWNER/REPO skill publish DIRECTORY --tag TAG. No push,
    topic changes or YAML rewriting. --dry-run performs local checks only.
    """
    if fix:
        raise unsupported("SKILL_FIX")
    app = obj["app"]
    if not dry_run and (not tag or not isinstance(app.repo, str) or not app.repo):
        raise click.UsageError("Use --dry-run or specify global -R OWNER/REPO and --tag for an existing tag.")
    paths, read, _ = _source(app, directory, True, False, None)
    dirs = _select(paths, None)
    bundles = _bundles(dirs, paths, read)
    if dry_run:
        click.echo(f"Basic validation passed for {len(dirs)} skill(s). Nothing published.")
        return
    files.check_path(tag)
    repository = _repository(app.repo)
    owner, repo = repository.split("/")
    client = _client(app)
    releases = ReleaseService(client, owner, repo)
    commit = releases.require_tag(tag).get("commit")
    sha = commit.get("sha") if isinstance(commit, dict) else None
    if not isinstance(sha, str) or not re.fullmatch("[0-9a-fA-F]{40}", sha):
        raise click.ClickException("Cannot verify tag commit.")
    remote = files.Remote(RepoService(client), owner, repo, sha)
    tagged = remote.files(False)
    if remote.sha != sha or _select(tagged, None) != dirs or _bundles(dirs, tagged, remote.read) != bundles:
        raise click.ClickException("Tagged skills differ from the local selection; no release created.")
    if not confirm(f"Create release {tag} for {repository} at {sha}?", default=False):
        return
    if releases.require_tag(tag).get("commit") != commit:
        raise click.ClickException("Tag changed during confirmation; no release created.")
    body = "Agent skills:\n" + "\n".join(f"- {name}" for name in sorted(bundles))
    releases.create(tag, {"name": tag, "body": body, "target_commitish": sha})
    click.echo(f"Created release {tag} for {repository}.")


@skill_group.command("search")
@click.argument("query")
@click.option("--owner")
@click.option("-L", "--limit", type=click.IntRange(1, 20), default=15)
@click.option("--page", type=click.IntRange(1, 100), default=1)
@click.option("--json", "fields")
@click.option("-q", "--jq")
@click.option("-t", "--template")
@click.pass_obj
def search(obj, query, owner, limit, page, fields, jq, template):
    """Search repository metadata only. Skill names and paths are unknown."""
    if not query.strip() or (owner is not None and not re.fullmatch(r"[\w.-]+", owner)):
        raise click.UsageError("Provide a keyword and a valid optional owner.")
    if fields is not None and any(f.strip() not in SEARCH_FIELDS for f in fields.split(",")):
        raise click.UsageError("Choose JSON fields from: " + ", ".join(SEARCH_FIELDS))
    click.echo("Repository candidates only; no SKILL.md search. --owner filters this page locally.", err=True)
    candidates = SearchService(_client(obj["app"])).search("repositories", query, limit * page)
    rows = []
    for item in candidates[(page - 1) * limit :]:
        repo = item.get("full_name")
        if not isinstance(repo, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise click.ClickException("Invalid repository search result.")
        files.check_path(repo)
        if owner and repo.split("/")[0].casefold() != owner.casefold():
            continue
        desc = item.get("description")
        rows.append(
            {
                "repo": repo,
                "description": "".join(c for c in desc if c.isprintable()) if isinstance(desc, str) else None,
                "stars": item.get("stargazers_count") if type(item.get("stargazers_count")) is int else None,
                "namespace": None,
                "path": None,
                "skillName": None,
            }
        )

    def show(items):
        for row in items:
            click.echo(f"{row['repo']}\t{row['description'] or ''}")

    output_result(rows, fields, jq, template, show)


@skill_group.command("update")
@click.argument("skills", nargs=-1)
@click.option("--all", "every", is_flag=True)
@click.option("--dir", "custom")
@click.option("--dry-run", is_flag=True)
@click.option("--force", is_flag=True)
@click.option("--unpin", is_flag=True)
@click.pass_obj
def update(obj, skills, every, custom, dry_run, force, unpin):
    """Check gc-managed copies. Confirm each replacement, including with --all.

    --force refreshes unchanged copies but never overwrites local edits.
    """
    if every and skills:
        raise click.UsageError("Choose skills or --all.")
    targets = []
    for root, _, _ in _roots(custom, None, None):
        for name in sorted(_installed(root)):
            if not skills or name in skills:
                targets.append(root / name)
    if set(skills) - {p.name for p in targets}:
        raise click.ClickException("Requested skill not found.")
    if len(targets) > 16:
        raise click.ClickException("Select at most 16 skills per update.")
    for dest in targets:
        old = state.load(dest)
        if not old or (old.source.pinned and not unpin):
            click.echo(f"Skipping {dest.name}: unmanaged or pinned.")
            continue
        _refresh(obj["app"], dest, old, dry_run, force)


def _refresh(app, dest, old, dry_run, force):
    state.verify(dest, old)
    src = old.source
    if not src.local and not src.identity:
        raise click.ClickException("Cannot verify source repository identity.")
    hidden = any(p.startswith(".") for p in old.path.split("/"))
    paths, read, current = _source(app, src.repository, src.local, hidden, None, src.identity)
    if old.path + "/SKILL.md" not in paths:
        raise click.ClickException("Original skill path is missing.")
    bundle = _bundles([old.path], paths, read)[dest.name]
    new = state.Record(current, old.path, state.digest(bundle))
    if not force and old.checksum == new.checksum and not src.pinned:
        click.echo(f"{dest.name} is up to date.")
        return
    click.echo(f"{dest} from {src.repository} ({old.path}): {old.checksum[:12]} -> {new.checksum[:12]}")
    if not dry_run and confirm("Replace this skill and keep a backup?", default=False):
        state.replace(dest, old, new, bundle)


skill_group.add_command(install, "add")
skill_group.add_command(preview, "show")
skill_group.add_command(list_skills, "ls")
set_gc_help(
    skill_group,
    gc_command_sections=[("AVAILABLE COMMANDS", ["install", "list", "preview", "publish", "search", "update"])],
)
set_gc_help(list_skills, gc_json_fields=FIELDS, gc_aliases=["ls"])
set_gc_help(search, gc_json_fields=SEARCH_FIELDS)
set_gc_help(install, gc_aliases=["add"])
set_gc_help(preview, gc_aliases=["show"])
