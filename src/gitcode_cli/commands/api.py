"""A bounded gh-style API escape hatch for the documented GitCode REST origin."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any
from urllib.parse import quote

import click

from .._redact import redact
from ..api_cache import cached_get, duration
from ..api_fields import parse_fields, read_input
from ..context import AppContext
from ..errors import APIError
from ..helptext import GCSectionCommand, set_gc_help
from ..repo import is_single_ref, parse_repo_with_host, resolve_repo
from ..repo_read import validate_target
from ..rest_api import (
    MAX_BYTES,
    READ_METHODS,
    Page,
    clean_response,
    fetch,
    is_v8_runs_pagination_endpoint,
    request_body,
)
from ..utils import get_current_git_branch, safe_echo


def _template_parts(template: str) -> tuple[bool, list[str]]:
    ranged = template.startswith("{{range .}}") and template.endswith("{{end}}")
    if ranged:
        template = template.removeprefix("{{range .}}").removesuffix("{{end}}")
    parts = re.split(r'(\{\{(?:\.\w+(?:\.\w+)*|"\\n")\}\})', template)
    if (
        not template
        or any("{{" in s or "}}" in s for s in parts[::2])
        or any(not c.isprintable() and c not in "\n\t" for c in template)
    ):
        raise click.UsageError('Use {{.field}}, {{"\\n"}} or an outer {{range .}}...{{end}}.')
    return ranged, parts


def _render(data: Any, spec: tuple[bool, list[str]], remaining: int, token: str, allow_styles: bool) -> str:
    # Restrict templates to bounded field substitution. In particular, do not
    # hand untrusted REST data to formatting functions that emit ANSI escapes.
    ranged, parts = spec
    if ranged and not isinstance(data, list):
        raise ValueError("Expected an array")
    output = []
    for row in data if ranged else [data]:
        for index, part in enumerate(parts):
            text = part
            if index % 2:
                if part == r'{{"\n"}}':
                    text = "\n"
                else:
                    value = row
                    for key in part[3:-2].split("."):
                        value = value.get(key) if isinstance(value, dict) else None
                    text = "" if value is None else _output_text(value, True, allow_styles)
            remaining -= len(text.encode())
            if remaining < 0:
                raise ValueError("REST output exceeded limit")
            if text:
                output.append(text)
    return redact("".join(output), token).removesuffix("\n")


def _endpoint(
    raw: str, repo: str | None, fields: tuple[str, ...], *, pinned_scope: bool
) -> tuple[str, tuple[str, str] | None, dict[str, str]]:
    values = (entry.partition("=")[2] for entry in fields)
    sources = [raw, *(value for value in values if not value.startswith("@"))]
    placeholders = any("{owner}" in s or "{repo}" in s for s in sources)
    scope = None
    replacements: dict[str, str] = {}
    if pinned_scope:
        if repo is None:
            if placeholders:
                raise click.UsageError("v8 run pagination placeholders require an explicit -R OWNER/REPO.")
        else:
            host, owner, name = parse_repo_with_host(repo)
            if host not in {None, "gitcode.com"}:
                raise click.UsageError("v8 run pagination requires a canonical GitCode repository for -R.")
            validate_target(owner, name, None)
            scope = owner, name
    elif repo or placeholders:
        scope = resolve_repo(repo)
    if scope:
        replacements = {"{owner}": scope[0], "{repo}": scope[1]}
    if any("{branch}" in s for s in sources):
        try:
            branch = get_current_git_branch()
        except (OSError, UnicodeError):
            branch = None
        if not branch or branch == "HEAD" or not is_single_ref(branch):
            raise click.UsageError("{branch} requires a current local branch.")
        replacements["{branch}"] = branch
    raw = re.sub(r"\{(?:owner|repo|branch)\}", lambda m: quote(replacements[m[0]], safe=""), raw)
    return raw, scope, replacements


def _jq(executable: str, query: str, data: Any) -> list[Any]:
    # A file for stdin avoids a pipe deadlock. Bound external jq output without
    # inheriting credentials (jq's env exposes all of its process variables).
    with tempfile.TemporaryFile() as source:
        source.write(json.dumps(data, allow_nan=False).encode())
        source.seek(0)
        with (
            subprocess.Popen(
                [executable, "-c", "--", query],
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={},
            ) as process,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            assert process.stdout is not None
            pending = pool.submit(process.stdout.read, MAX_BYTES + 1)
            try:
                raw = pending.result(timeout=15)
                if len(raw) > MAX_BYTES or process.wait(timeout=1) != 0:
                    raise ValueError("jq output exceeded limit or jq failed")
            finally:
                if process.poll() is None:
                    process.kill()
    # jq -c emits a stream of complete JSON values, one per line. In
    # particular a single array must remain one value, not become its elements.
    return [json.loads(line) for line in raw.split(b"\n") if line]


# SGR only: reset, emphasis and standard/bright foreground/background colors.
# Never emit cursor motion, OSC links/clipboard, concealment or other controls.
_SGR_CODE = r"(?:0|1|3|4|22|23|24|[34][0-79]|9[0-7]|10[0-7])"
_STYLE = re.compile(rf"\x1b\[(?:{_SGR_CODE}(?:;{_SGR_CODE}){{0,11}})?m")


def _output_text(value: Any, filtered: bool, allow_styles: bool = False) -> str:
    if filtered and isinstance(value, str):
        plain = _STYLE.sub("", value) if allow_styles else value
        if not plain or plain.isprintable():
            if plain != value and not value.endswith("\x1b[0m"):
                return value + "\x1b[0m"
            return value
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    return re.sub(r"[\x7f-\x9f\ud800-\udfff]", lambda m: f"\\u{ord(m[0]):04x}", text)


def _format(
    pages: list[Page],
    include: bool,
    silent: bool,
    slurp: bool,
    jq: tuple[str, str] | None,
    token: str,
    template: tuple[bool, list[str]] | None = None,
    allow_styles: bool = False,
) -> str | None:
    if slurp:
        pages = [Page(pages[0].status, {}, [page.data for page in pages], True)]
    output = []
    remaining = MAX_BYTES
    for page in pages:
        block = []
        if include:
            block = [f"HTTP {page.status}", *(f"{k}: {v}" for k, v in page.headers.items()), ""]
        if page.has_body and template:
            block.append(_render(page.data, template, remaining, token, allow_styles))
        elif page.has_body and not silent:
            values = _jq(*jq, page.data) if jq else [page.data]
            for value in values:
                printable = clean_response(value, token) if jq else value
                block.append(_output_text(printable, jq is not None, allow_styles))
        if block:
            text = "\n".join(block)
            remaining -= len(text.encode()) + 1
            if remaining < 0:
                raise ValueError("REST output exceeded limit")
            output.append(text)
    return "\n".join(output) if output else None


def _jq_command(jq: str | None) -> tuple[str, str] | None:
    if not jq:
        return None
    executable = shutil.which("jq")
    if executable is None:
        raise click.UsageError("--jq requires the jq executable on PATH.")
    return executable, jq


def _emit(output: str | None, allow_styles: bool) -> None:
    if output is not None and allow_styles and "\x1b" in output:
        # Recheck after template concatenation and final token redaction.
        if "\x1b" in _STYLE.sub("", output):
            safe_echo(output.replace("\x1b", r"\u001b"))
        else:
            click.echo(output, color=True)
    elif output is not None:
        safe_echo(output)


@click.command("api", cls=GCSectionCommand, short_help="Make a GitCode REST API request")
@click.argument("endpoint")
@click.option(
    "-X",
    "--method",
    type=click.Choice(["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"], case_sensitive=False),
    help="Default GET, or POST with fields or --input.",
)
@click.option("--hostname", multiple=True, help="Only gitcode.com or api.gitcode.com; the API origin is fixed.")
@click.option("--cache", metavar="DURATION", help="Cache eligible single GETs privately, e.g. 30s, 10m or 1h.")
@click.option(
    "--allow-escape-sequences",
    is_flag=True,
    help="Allow only safe ANSI colors and emphasis in --jq or --template strings. JSON stays escaped.",
)
@click.option("--api-version", type=click.Choice(["v5", "v8"]), help="Defaults to v5 unless the path specifies v8.")
@click.option("-f", "--raw-field", multiple=True, help="Literal string key=value (repeatable).")
@click.option(
    "-F",
    "--field",
    multiple=True,
    help="Typed key=value: integer, true, false, null, placeholder or UTF-8 @file/@- (body only).",
)
@click.option("-H", "--header", multiple=True, help="Accept or a conditional request header (Name: value).")
@click.option("--input", "input_path", metavar="FILE", help="JSON body from a regular file, or '-' for stdin.")
@click.option(
    "--paginate", is_flag=True, help="Page GET arrays or the v8 runs listing; at most 100 requests, no partial output."
)
@click.option("--slurp", is_flag=True, help="Return all pages as one JSON array (requires --paginate).")
@click.option("-i", "--include", is_flag=True, help="Print the status and safe response headers before each body.")
@click.option("--silent", is_flag=True, help="Do not print response bodies.")
@click.option("-q", "--jq", help="Filter response JSON using jq.")
@click.option("-t", "--template", help='Format with {{.field}}, {{"\\n"}} and outer {{range .}}...{{end}}.')
@click.option(
    "--verbose", is_flag=True, help="Show method, fixed host and returned page statuses on stderr; omit request data."
)
@click.pass_obj
def api_command(
    obj: dict,
    endpoint: str,
    method: str | None,
    hostname: tuple[str, ...],
    cache: str | None,
    allow_escape_sequences: bool,
    api_version: str | None,
    raw_field: tuple[str, ...],
    field: tuple[str, ...],
    header: tuple[str, ...],
    input_path: str | None,
    paginate: bool,
    slurp: bool,
    include: bool,
    silent: bool,
    jq: str | None,
    template: str | None,
    verbose: bool,
) -> None:
    """Request JSON from api.gitcode.com using a relative REST ENDPOINT (not a URL).

    Use e.g. 'repos/{owner}/{repo}/issues' or '/api/v8/repos/OWNER/REPO/actions/runs'.
    Fields or a body default the method to POST; use -X GET for query fields. With
    --input, fields become query parameters. Use gc -R OWNER/REPO api ... to
    override the origin used for {owner} and {repo}. ENDPOINT and -F also
    expand {branch} from the local checkout. Use query fields for branches
    containing '/'. JSON body fields accept key[subkey]=value, repeated
    key[]=value or key[] for an empty array. Query fields must be flat.

    Only Bearer authentication is used. Redirects, GraphQL and GitHub previews
    are unsupported. Caching is opt-in. Sensitive, conditional and paginated
    reads bypass storage. Remove cached responses with gc config clear-cache.
    """
    app: AppContext = obj["app"]
    if any(host.lower() not in {"gitcode.com", "api.gitcode.com"} for host in hostname):
        raise click.UsageError("Only gitcode.com and api.gitcode.com are supported.")
    method = (method or ("POST" if raw_field or field or input_path is not None else "GET")).upper()
    ttl = duration(cache) if cache is not None else None
    if ttl is not None and method != "GET":
        raise click.UsageError("--cache requires GET (use -X GET with fields).")
    if paginate and method != "GET":
        raise click.UsageError("--paginate is available only with GET (use -X GET with fields).")
    if slurp and (not paginate or include):
        raise click.UsageError("--slurp requires --paginate and cannot include HTTP headers.")
    if sum((silent, jq is not None, template is not None)) > 1:
        raise click.UsageError("Choose only one of --silent, --jq or --template.")
    template_spec = _template_parts(template) if template is not None else None
    if input_path is not None and method in READ_METHODS:
        raise click.UsageError("GET and HEAD cannot carry a JSON request body.")
    pin_scope = paginate and is_v8_runs_pagination_endpoint(endpoint, api_version)
    resolved_endpoint, scope, replacements = _endpoint(endpoint, app.repo, field, pinned_scope=pin_scope)
    if paginate and not pin_scope and is_v8_runs_pagination_endpoint(resolved_endpoint, api_version):
        raise click.UsageError("v8 run pagination requires the literal actions/runs route.")
    as_query = method in READ_METHODS or input_path is not None
    values = parse_fields(raw_field, field, replacements, as_query=as_query)
    query = {k: (v if isinstance(v, str) else json.dumps(v)) for k, v in values.items()} if as_query else {}
    raw = read_input(input_path, MAX_BYTES) if input_path is not None else None
    body = request_body(raw, {} if as_query else values, app.token)
    jq_command = _jq_command(jq)
    if ttl is not None and not paginate:
        pages = cached_get(resolved_endpoint, api_version, app.token, header, query, ttl)
    else:
        pages = fetch(
            resolved_endpoint, api_version, method, app.token, header, query, body, paginate, repo_scope=scope
        )
    if verbose:
        statuses = ", ".join(str(page.status) for page in pages)
        safe_echo(redact(f"{method} api.gitcode.com -> HTTP {statuses}", app.token), err=True)
    try:
        output = _format(pages, include, silent, slurp, jq_command, app.token, template_spec, allow_escape_sequences)
    except (OSError, ValueError, RecursionError, FutureTimeout, subprocess.SubprocessError):
        # A jq diagnostic could echo a response or filter verbatim. An output failure
        # is not a failed write; never invite retrying a successful request.
        note = " The write request succeeded; do not repeat it." if method not in READ_METHODS else ""
        hint = " Check the output filter or output size." if jq or template else " Check the output size."
        raise APIError("Unable to format the REST result." + hint + note) from None
    _emit(output, allow_escape_sequences)


set_gc_help(
    api_command,
    gc_examples=[
        "gc -R OWNER/REPO api 'repos/{owner}/{repo}/issues' -X GET -F per_page=10",
        "gc api repos/OWNER/REPO --cache 5m --template '{{.name}}'",
        "gc api '/api/v8/repos/OWNER/REPO/actions/runs' --paginate --slurp",
    ],
)
