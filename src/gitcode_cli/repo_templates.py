"""Small offline starter templates, independent of provider-side creation presets."""

from __future__ import annotations

import click

from .helptext import GCSectionGroup
from .utils import open_in_browser, safe_echo

GITIGNORES = {
    "Go": "*.exe\n*.test\n*.out\ncoverage.*\ngo.work\ngo.work.sum\n",
    "Java": "*.class\n*.jar\n*.war\n.gradle/\nbuild/\ntarget/\n",
    "Node": "node_modules/\n.npm/\ncoverage/\ndist/\n.env\nnpm-debug.log*\n",
    "Python": "__pycache__/\n*.py[cod]\n.venv/\n.pytest_cache/\n.coverage\nbuild/\ndist/\n*.egg-info/\n",
    "Rust": "/target/\n**/*.rs.bk\n",
}

LICENSES = {
    "MIT": """MIT License

Copyright (c) [year] [fullname]

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
""",
    "ISC": """ISC License

Copyright (c) [year], [fullname]

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
""",
}


@click.group("gitignore", cls=GCSectionGroup)
def gitignore_group() -> None:
    """List and view bundled .gitignore starters. GitCode creation presets may differ."""


@gitignore_group.command("list")
def gitignore_list() -> None:
    """List offline .gitignore starters."""
    safe_echo("\n".join(GITIGNORES))


@gitignore_group.command("view")
@click.argument("template")
def gitignore_view(template: str) -> None:
    """Print a starter by case-sensitive name."""
    if template not in GITIGNORES:
        raise click.UsageError("Unknown starter. See gc repo gitignore list.")
    click.echo(GITIGNORES[template], nl=False)


@click.group("license", cls=GCSectionGroup)
def license_group() -> None:
    """List and view bundled license texts. GitCode creation presets may differ."""


@license_group.command("list")
def license_list() -> None:
    """List bundled license keys and SPDX identifiers."""
    for key in LICENSES:
        safe_echo(f"{key.lower()}\t{key}")


@license_group.command("view")
@click.argument("license_key")
@click.option("-w", "--web", is_flag=True, help="Open the license at choosealicense.com.")
def license_view(license_key: str, web: bool) -> None:
    """View a bundled license by key or SPDX identifier."""
    key = license_key.upper()
    if key not in LICENSES:
        raise click.UsageError("Unknown bundled license. See gc repo license list.")
    if web:
        open_in_browser(f"https://choosealicense.com/licenses/{key.lower()}/")
    else:
        click.echo(LICENSES[key], nl=False)


gitignore_group.add_command(gitignore_list, "ls")
license_group.add_command(license_list, "ls")
