# pygitcode

> `pygitcode` 是面向 [GitCode](https://gitcode.com/)（`api.gitcode.com`）的命令行工具，命令体验尽量对齐 GitHub CLI（`gh`）。

[![PyPI](https://img.shields.io/pypi/v/pygitcode)](https://pypi.org/project/pygitcode/)
[![Python](https://img.shields.io/pypi/pyversions/pygitcode)](https://pypi.org/project/pygitcode/)
[![License](https://img.shields.io/pypi/l/pygitcode)](https://github.com/codeasier/gitcode-cli/blob/main/LICENSE)

[English](README.md) | 中文

如果你正在借助 agent 安装、使用、升级或排障，请先阅读 [docs/zh-CN/USING_WITH_AGENT.md](docs/zh-CN/USING_WITH_AGENT.md)。

## 安装

```bash
pip install pygitcode
```

安装后会提供 `gc` 和 `gitcode` 两个命令。

如果希望原有 `gh` 命令能按仓库自动路由到 GitCode 或 GitHub，可以安装并配置可选代理：

```bash
gc setup gh-proxy --configure
```

该命令会安装 shim、在 shell 中加入受管 `PATH` 配置块，并注册 OpenCode 指令，让 agent 在回退 API 前先尝试 dispatcher；完成后需重启 OpenCode。代理会将 GitCode 仓库转给 `gc`，将 GitHub 或无法判断的场景转给原生 `gh`；当目标为 GitCode 时，不支持的命令会直接报错。路由控制和卸载方式见[兼容性说明](docs/zh-CN/gh-compatibility.md#可选-gh-代理)。

## 快速开始

如果你熟悉 GitHub CLI（`gh`），可以直接从这些常见流程开始：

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

在 Windows PowerShell 中请优先使用 `gitcode`，因为 `gc` 是内置 `Get-Content` 别名。

`gc pr audit` 会为每条未通过的 R1-R4 合并就绪规则打印原因。列表模式下，除 HTTP 401 以外的错误会记在对应 PR 上，默认退出码为 0（加 `--fail-exit` 则为 1）。HTTP 401 会中止剩余列表并退出 1，与 `--fail-exit` 无关。

### 查看固定提交的工作流文件

`gc workflow view` 默认仍返回工作流元数据。若要查看文件，可直接运行：

```bash
gc workflow view ci.yml --yaml --ref 0123456789abcdef0123456789abcdef01234567 -R owner/repo
```

必须显式指定 `-R OWNER/REPO` 和完整的非零 40 位提交 SHA-1。不支持分支、标签、缺省引用或 `gh` 代理。CLI 匿名查找 v8 当前公开登记，拒绝歧义选择器或多个 ID 共用同一路径；只读取 `.gitcode/workflows/` 下规范的 ASCII 单文件名，后缀为 `.yml` 或 `.yaml`。随后用固定的 GitCode v5 Tree 和 Contents 核验文件（如配置了 token，仅用 Bearer 头）。这不证明该工作流 ID 在当时已经登记，也不证明某次运行用了这个文件。详见[工作流文件读取](docs/en/actions-evidence.md#read-the-currently-registered-path-at-one-commit)。

## GitCode MCP

本仓库同时维护独立安装的 [`codeasier-gitcode-mcp`](packages/gitcode-mcp) 运行时（Python 3.11+），提供 stdio、Streamable HTTP、OAuth 和 31 个 GitCode 工具。CLI、MCP 与 Orca linker 是三个独立分发包：安装 `pygitcode` 不会引入 MCP、ASGI 或加密依赖，也不会安装 linker。请参阅 [MCP 文档](docs/gitcode/README.md)和[迁移指南](docs/gitcode/migration.md)；Codex 专属插件桥接仍由 [codex-codeasier](https://github.com/codeasier/codex-codeasier/tree/main/plugins/gitcode) 维护。

## Orca GitCode Linker

独立分发的 [`orca-gitcode-linker`](packages/orca-gitcode-linker)（Python 3.9+，无运行时依赖）通过本机 Gitea 兼容 API，让 Orca 的 Gitea hosted-review provider 显示 GitCode PR 状态。该包使用独立的 `linker-v*` 标签发布，不依赖 `pygitcode` 或 MCP。详见 [linker 指南](packages/orca-gitcode-linker/README.md)。

## 文档

- [文档索引](docs/zh-CN/index.md)
- [通用 REST API 命令](docs/en/gitcode-rest-cli.md)
- [发行版工作流](docs/zh-CN/release-cli.md)
- [全站搜索](docs/en/global-search.md)
- [仓库任务标签](docs/en/task-labels.md)
- [组织与讨论](docs/zh-CN/community-commands.md)
- [GitCode Actions 和 PR 检查](docs/en/actions-evidence.md)
- [开发指南](docs/zh-CN/development.md)
- [兼容性说明](docs/zh-CN/gh-compatibility.md)
- [gh 2.108.0 命令与参数对照](docs/gh-2.108.0.md) · [新增命令组用法与注意事项](docs/zh-CN/gh-compatibility.md#命令指南)

## 仓库选择

默认情况下，命令会使用当前 Git 仓库。也可以通过 `-R owner/repo` 显式指定仓库：

```bash
gc issue list -R owner/repo
gc pr list -R owner/repo
```

## 认证

`gc` 按以下优先级读取 token：

1. `--token` 参数
2. `GC_TOKEN` 环境变量
3. `gc auth login` 写入的 `~/.config/gc/config.json`

常用命令：

```bash
gc auth login
gc auth status
gc auth status --active --json hosts
gc auth logout
```

## License

MIT
