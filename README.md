# pygitcode

> A CLI tool for [GitCode](https://gitcode.com/) (`api.gitcode.com`), modeled after GitHub CLI (`gh`).

[![PyPI](https://img.shields.io/pypi/v/pygitcode)](https://pypi.org/project/pygitcode/)
[![Python](https://img.shields.io/pypi/pyversions/pygitcode)](https://pypi.org/project/pygitcode/)
[![License](https://img.shields.io/pypi/l/pygitcode)](https://github.com/codeasier/gitcode-cli/blob/main/LICENSE)

English | [中文](README.zh-CN.md)

For agent-assisted setup, usage, upgrades, or troubleshooting, read [docs/en/USING_WITH_AGENT.md](docs/en/USING_WITH_AGENT.md) first.

## Installation

```bash
pip install pygitcode
```

This exposes both `gc` and `gitcode` commands in your shell.

To optionally route existing `gh` commands between GitCode and GitHub, install and configure the managed proxy:

```bash
gc setup gh-proxy --configure
```

The command installs the shim, adds a managed shell `PATH` block, and registers OpenCode instructions that teach agents to try the dispatcher before API fallbacks. Restart OpenCode afterward. The proxy sends GitCode repositories to `gc`, sends GitHub or unknown contexts to the native `gh`, and refuses unsupported commands when the target is GitCode. See [the compatibility notes](docs/en/gh-compatibility.md#optional-gh-proxy) for routing controls and uninstall instructions.

## Quick Start

If you already know GitHub CLI (`gh`), you can start with the same familiar flows:

```bash
gc auth login
gc issue list
gc issue view 42
gc pr list
gc pr create --fill
gc pr audit
gc pr merge 42 --squash
gc repo view owner/repo
gc repo clone owner/repo
```

Use `gitcode` instead of `gc` on Windows PowerShell because `gc` is a built-in alias for `Get-Content`.

`gc pr audit` prints a reason for every failed R1-R4 merge-readiness rule. List-mode errors other than HTTP 401 are recorded per PR and exit 0 unless `--fail-exit` is set. HTTP 401 aborts the remaining list and exits 1, regardless of this flag.

## GitCode MCP

This repository also maintains the independently installable [`codeasier-gitcode-mcp`](packages/gitcode-mcp) runtime (Python 3.11+), with stdio, Streamable HTTP, OAuth, and 31 GitCode tools. It is a separate distribution: installing `pygitcode` does not install MCP, ASGI, or cryptography dependencies. See the [MCP documentation](docs/gitcode/README.md) and [migration guide](docs/gitcode/migration.md). Codex-specific plugin integration remains in [codex-codeasier](https://github.com/codeasier/codex-codeasier/tree/main/plugins/gitcode).

## Orca GitCode Linker

The independently installable [`orca-gitcode-linker`](packages/orca-gitcode-linker) distribution (Python 3.9+, no runtime dependencies) lets Orca display GitCode pull-request state by serving a localhost Gitea-compatible API to Orca's Gitea hosted-review provider. It is released under `linker-v*` tags and does not depend on `pygitcode` or MCP. See the [linker guide](packages/orca-gitcode-linker/README.md).

## Documentation

- [Documentation index](docs/en/index.md)
- [Development guide](docs/en/development.md)
- [Compatibility notes](docs/en/gh-compatibility.md)
- [gh 2.108.0 command and flag comparison](docs/gh-2.108.0.md) · [Using the additional command groups safely](docs/en/gh-compatibility.md#command-guide)
- [Direct REST API command](docs/en/gitcode-rest-cli.md)
- [Release workflows](docs/en/release-cli.md)
- [Global search](docs/en/global-search.md)
- [Repository task labels](docs/en/task-labels.md)
- [Organizations and discussions](docs/en/community-commands.md)
- [GitCode Actions and PR checks](docs/en/actions-evidence.md)

## Repository Selection

Commands operate on the current Git repository by default. You can also select a repository explicitly:

```bash
gc issue list -R owner/repo
gc pr list -R owner/repo
```

## Authentication

`gc` resolves tokens in this order:

1. `--token` option
2. `GC_TOKEN` environment variable
3. `~/.config/gc/config.json`, written by `gc auth login`

Useful commands:

```bash
gc auth login
gc auth status
gc auth status --active --json hosts
gc auth logout
```

## License

MIT
