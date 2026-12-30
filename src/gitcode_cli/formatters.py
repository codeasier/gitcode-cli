from __future__ import annotations

import json
import shutil
import subprocess
import sys

import click

from ._template import render_template
from .utils import safe_echo


def dump_json(data, fields: list[str] | None = None) -> str:
    if fields:
        data = _project(data, fields)
    return json.dumps(data, ensure_ascii=False, indent=2)


def _project(data, fields):
    if isinstance(data, list):
        return [_filter_fields(item, fields) for item in data]
    return _filter_fields(data, fields)


def _field_value(item: dict, field: str):
    if field == "mergedAt":
        return item.get("mergedAt") or item.get("merged_at")
    if "." in field:
        parts = field.split(".")
        value = item
        for part in parts:
            if isinstance(value, dict):
                value = value.get(part)
            else:
                return None
        return value
    return item.get(field)


def _filter_fields(item: dict, fields: list[str]) -> dict:
    result = {}
    for field in fields:
        result[field] = _field_value(item, field)
    return result


def _login_from(item: dict, *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, dict):
            login = value.get("login") or value.get("username") or value.get("name")
            if login:
                return str(login)
        elif value:
            return str(value)
    return ""


def _list_row(item: dict, *, author_keys: tuple[str, ...]) -> str:
    return "\t".join(
        [
            f"#{item.get('number', '')}",
            str(item.get("state") or ""),
            str(item.get("title") or ""),
            _login_from(item, *author_keys),
        ]
    )


def format_issue_list(items: list[dict]) -> str:
    return "\n".join(_list_row(item, author_keys=("author", "user", "creator")) for item in items)


def format_pr_list(items: list[dict]) -> str:
    return "\n".join(_list_row(item, author_keys=("user", "author", "creator")) for item in items)


def format_pr_audit_list(items: list[dict]) -> str:
    lines: list[str] = []
    for item in items:
        if not item:
            continue
        verdict = item.get("verdict") or ("PASS" if item.get("overall") else "FAIL")
        loc = item.get("loc")
        loc_text = "unknown" if loc is None else loc
        lines.append(
            "\t".join(
                [
                    str(verdict),
                    f"#{item.get('number', '')}",
                    f"loc {loc_text}",
                    str(item.get("title") or ""),
                ]
            )
        )
        for reason in item.get("reasons") or []:
            lines.append(f"  {reason}")
    return "\n".join(lines)


def _format_detail(item: dict, *, author_keys: tuple[str, ...], branch: str | None = None) -> str:
    number = item.get("number", "")
    title = item.get("title") or ""
    lines = [f"#{number} {title}", "", f"Title:\t{title}"]

    state = item.get("state")
    if state:
        lines.append(f"State:\t{state}")

    author = _login_from(item, *author_keys)
    if author:
        lines.append(f"Author:\t{author}")

    if branch:
        lines.append(f"Branch:\t{branch}")

    body = item.get("body") or ""
    lines.extend(["", "Body:", body])
    return "\n".join(lines)


def format_issue_detail(item: dict) -> str:
    return _format_detail(item, author_keys=("author", "user", "creator"))


def _branch_label(value) -> str:
    if isinstance(value, dict):
        label = value.get("label") or value.get("ref")
        return str(label) if label else ""
    return str(value) if value else ""


def format_pr_detail(item: dict) -> str:
    head = _branch_label(item.get("head"))
    base = _branch_label(item.get("base"))
    branch = f"{head} -> {base}" if head and base else None
    return _format_detail(item, author_keys=("user", "author", "creator"), branch=branch)


def repo_visibility(item: dict) -> str:
    if item.get("isPrivate") or item.get("private"):
        return "private"
    if item.get("internal"):
        return "internal"
    return "public"


def repo_full_name(item: dict) -> str:
    full_name = item.get("full_name") or item.get("nameWithOwner")
    if full_name:
        return str(full_name)
    namespace = item.get("namespace")
    owner = item.get("owner")
    owner_path = None
    if isinstance(namespace, dict):
        owner_path = namespace.get("path") or namespace.get("name")
    elif isinstance(owner, dict):
        owner_path = owner.get("login") or owner.get("name")
    elif isinstance(owner, str):
        owner_path = owner
    name = item.get("path") or item.get("name")
    if owner_path and name:
        return f"{owner_path}/{name}"
    return str(name or "")


def format_repo_list(items: list[dict]) -> str:
    rows = []
    for item in items:
        rows.append(
            "\t".join(
                [
                    repo_full_name(item),
                    repo_visibility(item),
                    str(item.get("description") or ""),
                ]
            )
        )
    return "\n".join(rows)


def format_repo_detail(item: dict) -> str:
    lines = [repo_full_name(item)]
    description = item.get("description")
    if description:
        lines.append(str(description))
    lines.append("")
    lines.append(f"Visibility:\t{repo_visibility(item)}")
    default_branch = item.get("default_branch") or item.get("defaultBranch")
    if default_branch:
        lines.append(f"Default Branch:\t{default_branch}")
    homepage = item.get("homepage")
    if homepage:
        lines.append(f"Homepage:\t{homepage}")
    license_name = item.get("license")
    if isinstance(license_name, dict):
        license_name = license_name.get("name") or license_name.get("key")
    if license_name:
        lines.append(f"License:\t{license_name}")
    lines.append(f"Stars:\t{item.get('stargazers_count', item.get('stargazers', 0))}")
    lines.append(f"Forks:\t{item.get('forks_count', item.get('forks', 0))}")
    open_issues = item.get("open_issues_count", item.get("openIssues", 0))
    lines.append(f"Open Issues:\t{open_issues}")
    return "\n".join(lines)


def _parse_jq_output(stdout: str):
    # jq -c emits one value per LF, including arrays. Unicode line separators
    # inside strings are ordinary data, so str.splitlines() is unsuitable.
    return [json.loads(line) for line in stdout.split("\n") if line.strip()]


def apply_jq(data, query: str):
    try:
        import jq  # noqa: PLC0415
    except ImportError:
        pass
    else:
        try:
            return jq.compile(query).input(data).all()
        except Exception as exc:
            raise click.ClickException(f"jq expression error: {exc}") from exc
    jq_bin = shutil.which("jq")
    if jq_bin:
        try:
            proc = subprocess.run(
                [jq_bin, "-c", " " + query if query.startswith("-") else query],
                input=json.dumps(data),
                capture_output=True,
                text=True,
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            message = (exc.stderr or exc.stdout or str(exc)).strip()
            raise click.ClickException(f"jq expression error: {message}") from exc
        try:
            return _parse_jq_output(proc.stdout)
        except ValueError as exc:
            raise click.ClickException("Invalid JSON from jq") from exc
    raise click.ClickException("jq is required for --jq. Install with: pip install jq or install jq CLI.")


def _json_output(value, *, compact=False):
    if sys.stdout.isatty():
        return dump_json(value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":") if compact else None)


def output_result(data, json_fields: str | None, jq_query: str | None, template: str | None, default_formatter):
    if jq_query and template:
        raise click.UsageError("Use only one of --jq or --template.")
    if json_fields:
        data = _project(data, [f.strip() for f in json_fields.split(",")])
    if jq_query:
        results = apply_jq(data, jq_query)
        if json_fields:
            for value in results:
                safe_echo(value if isinstance(value, str) else _json_output(value, compact=True))
        else:
            # Standalone -q is a gc extension returning one JSON document.
            safe_echo(dump_json(results[0] if len(results) == 1 else results))
    elif template:
        text = render_template(data, template, implicit_rows=True)
        click.echo(text, nl=False, color=True)
    elif json_fields:
        safe_echo(_json_output(data))
    else:
        default_formatter(data)
