# 兼容性说明

中文 | [English](../en/gh-compatibility.md)

`pygitcode` 目标是尽量让 `gh` 用户以熟悉的方式使用 GitCode CLI，同时适配 GitCode API 的实际行为。

## 命令指南

用 `gc version`、`gc help reference` 和 `gc 命令 --help` 核对已安装版本。`gc compat list`、`gc compat stats` 和 `gc compat report --stdout` 查看已登记条目；上游完整范围见 [gh 2.108.0 对照与来源](../gh-2.108.0.md)。帮助也列出 `issue artifact` 等不可用操作。下列示例直接调用 `gc`，代理能否转发需单独判断。

| 任务 | 入口与限制 |
| --- | --- |
| 查找工作 | `gc status --org acme` 在本地筛选跨仓快照，包括最多 100 条指派给我的 Issue 和每类最多 100 条未读通知，读取不会标为已读。`gc browse '!42' -R OWNER/REPO -n` 打印 PR 地址；用 `42` 表示 Issue。未指定 ref 的文件路径可能需要查询仓库元数据。 |
| 保护规则与看板 | `gc ruleset list -R OWNER/REPO` 列出仓库分支保护；`view` 按精确规则模式查找，`check` 查询已有分支。`gc project list --owner acme --format json` 使用[组织看板](community-commands.md)，编号为 `iid`。 |
| 本地配置 | `gc config list` 查看非敏感偏好，主机设置优先于全局设置。编辑器和浏览器只配置可信程序。`gc alias set mine 'pr list --author @me'` 定义参数别名。`gc completion --help` 查看支持的 shell；`gc preview prompter` 用示例数据试用提示，不保存。`gc licenses` 查看第三方许可，`gc repo license list` 和 `gc repo gitignore list` 查看内置模板子集。 |
| 密钥管理 | `gc ssh-key list` 查看账号认证密钥。只添加 OpenSSH **公钥**，删除时核对数字 ID。[PAT 登录与 Git 凭据助手](auth-accounts.md)单独配置。 |
| 观察 PR | `gc event listen` 每 5 秒轮询一次，首次快照后按观察到的变化生成 CloudEvents，可能遗漏中间变化。`event subscription` 仅保存 24 小时有效的本地预设，须自行运行 `gc event listen --subscription ID`，没有托管 webhook 或后台监听。 |
| 扩展与技能 | `gc extension search` 查找候选仓库。GitCode 下载副本仅供审阅，不可执行；`extension exec` 执行受信任的本地脚本。先用 `gc skill preview` 审阅指令；POSIX 安装副本虽无执行位，仍可能影响 Agent 行为。`skill update --all` 逐项确认替换。`skill publish --dry-run` 只做本地检查，实际发布会为已有标签创建发行版。 |

`gc auth login --web` 打开 PAT 页面并核验手动粘贴的令牌。`gc auth refresh` 手动替换已保存的当前账号 PAT，要求登录名相同，不撤销旧令牌。详见[账号安全说明](auth-accounts.md)。`gc config set git_protocol ssh --host gitcode.com` 仅影响克隆和新增远端。设置 `prompt disabled` 禁用交互提示；将 `editor` 或 `browser` 设为空值恢复默认。

`gc issue edit` 在同一仓库逐项更新，后续失败不会撤销先前写入。Issue 提交失败后可能在 `~/.config/gc/issue-drafts` 留下私有明文草稿。使用 `issue create --recover` 前先检查是否已创建 Issue，用完删除不再需要的草稿。`pr create --recover` 读取标题和正文。另见[人员指派](current-user.md)、[JSON 回读](json-output.md)与[拒绝写入和部分失败](unverified-mutations.md)。

Issue 和 PR 的 `create --project TITLE`、`edit --add-project TITLE` / `--remove-project TITLE` 按组织看板精确标题匹配。多个看板请重复传参，已关闭看板也参与重名检查。`--attach FILE` 上传文件并追加 Markdown 链接。**正文提交失败后附件可能已上传，看板更新失败时 Issue 或 PR 可能已写入。** 提交前查看[上传限制与目标要求](unverified-mutations.md#附件与看板关联)。

`gc issue develop 42` 默认打开 Issue 网页。`--list` 仅读取原生关联。只要传入 `--base`、`--name`、`--branch-repo`、`--checkout` 或 `--worktree` 之一，就会**创建远端分支**（默认从目标仓库默认分支创建 `issue-42`）。如需本地检出，可选干净的本地克隆或新工作树，二者互斥。跨仓创建不关联 Issue。

`gc co` 是 `pr checkout` 的别名。`--worktree PATH` 创建关联工作树；使用 `--recurse-submodules` 前先检查子模块 URL，子模块在检出后更新。只读比较请用 `pr update-plan`。**`pr update-branch` 和 `pr revert` 均会推送远端分支**，要求显式 `-R`、SSH 权限和已核实的同仓分支。前者在临时裸仓库快进或合并，拒绝变基和更新默认分支。后者要求 `--merge-commit FULL_SHA`、源分支未变化、Git 支持 `merge-tree --merge-base`，且双亲合并提交位于记录的目标分支最近 1,000 个第一父链提交内。创建 PR 失败后保留已推送分支，重试前先核对。

`event listen` 需同时指定 `--resource` 和 `--event`，或使用已保存的订阅。默认收到一个事件后停止，`--follow` 持续轮询，本地超时退出 8。删除本地预设不会停止已运行的监听器。

- [搜索](../en/global-search.md)：`search code` 和 `search commits` 均需显式指定一个 `-R OWNER/REPO`，仅扫描默认分支。代码最多读取 10 页目录树、30 个文件，提交消息最多 250 条；留意截断提示。Issue 和 PR 的本地筛选受索引范围限制。
- [REST](../en/gitcode-rest-cli.md)：有字段或输入时默认 POST，查询请显式 `-X GET`。`--cache 10m` 可缓存符合条件的单次 GET，核验写入时避免使用缓存。`gc config clear-cache` 清理缓存。
- [文件](../en/repo-read-file.md)与[目录](../en/repo-read-dir.md)：`--json` 可配合 `--jq` 或 `--template`。`read-file --allow-escape-sequences` 可输出任意控制字节，不可信文件优先用 `--output`。`read-dir` 默认查询默认分支，`--all` 仍须显式指定目录树 SHA。
- [Actions](../en/actions-evidence.md)：`pr checks --required` 仅展示 v5 汇总门禁，`bucket=pass` 仅表示运行状态 `COMPLETED`。`run rerun` 省略 `--job-run-id`、`--job` 和 `--failed` 会重跑整个运行。[制品下载](../en/actions-artifacts.md)要求完整提交 SHA 和首次 attempt；`-O` 保存单个 ZIP，`-D` 解压到新目录，省略选择条件会选中全部制品。

## 可选 gh 代理

`gc setup gh-proxy` 会在独立的用户目录中安装由 `gc` 管理的 `gh` shim，不会注册或覆盖 Python 包安装目录中的 `gh` console script。推荐同时配置检测到的 shell 和 OpenCode：

```bash
gc setup gh-proxy --configure
```

`--configure` 会在检测到的 zsh、bash、fish 或 PowerShell profile 中写入带标记且幂等的 `PATH` 配置块；同时创建 `gh-proxy-instructions.md` 并注册到全局 OpenCode `instructions` 数组，要求 agent 在 WebFetch、curl 或手写 API 前先验证并使用 `gh`。OpenCode 不会热加载指令，配置后必须重启。在 PowerShell 中请使用 `gitcode setup gh-proxy --configure` 避免与内置 `gc` 别名冲突。只运行 `gc setup gh-proxy` 仍保持仅安装模式，便于希望手动配置的用户使用。

路由优先级如下：

1. `GC_GH_TARGET=gitcode|github`
2. 显式 `-R HOST/OWNER/REPO`、`--repo`，或原生 `gh api` / `gh auth` 的主机选择参数中的 host
3. Issue/PR URL 中的 host，或 `repo view/clone/fork/edit/delete/sync` 的仓库位置参数中的 host（忽略选项值）
4. 当前仓库 `origin` 的 host
5. 无法判断目标时使用原生 GitHub CLI

默认识别 `gitcode.com` 和 `ssh.gitcode.com`，包括 `ssh://git@ssh.gitcode.com:443/OWNER/REPO.git`。`ssh://git@ssh.github.com:443/OWNER/REPO.git` 等 GitHub SSH 地址会路由到原生 `gh`。私有部署可以通过 `GC_GITCODE_HOSTS` 配置逗号分隔的额外 host。自动查找原生 `gh` 失败时，可用 `GC_REAL_GH` 指定其可执行文件。代理查找时会排除自身目录；在 POSIX 上通过进程替换保留原始参数、标准流、信号和退出状态。

GitCode 路由采用失败关闭策略：已知不支持的命令和参数会直接拒绝，不会转发给任一后端。`gc api` 和 `gc pr checks` 等仅支持直接调用的命令不会由代理转发。对于可识别的 Issue 或 PR 参数，即使不在 GitCode 工作目录，GitCode 链接仍会选用这套路由规则。`gc setup gh-proxy --uninstall` 会移除 shim，并且只删除由该命令管理且带标记的 shell/OpenCode 配置。

显式的 GitCode 与 GitHub 目标互相冲突时，代理会在调用后端之前拒绝。检查范围包括仓库位置参数、Issue/PR URL、`--repo`、`--hostname` 和 `GC_GH_TARGET`。显式 GitHub 主机名仍可选择原生 gh。代理接受的参数范围较窄，指定固定主机时可直接用 `gc auth status --hostname gitcode.com`。直接使用 `gc` 的 Issue/PR 命令会在访问 API 前校验有效 URL、`-R` 或 origin 的 host，不会将其他平台的目标映射为 GitCode 同名仓库。完整 GitCode URL 可在本地 checkout 之外使用，仓库 URL 可带一个末尾斜杠。代理不会把原生 `GH_HOST` 或 `GH_REPO` 转成 GitCode 参数。如果任一变量指向已识别的 GitCode 主机，须显式传入兼容的 GitCode 参数，否则请直接使用 `gc`。原生 GitHub 的变量值保持不变。`GC_GITCODE_HOSTS` 只改变代理路由，不会改变 CLI 固定的 GitCode API 地址，也不会授权其他 host。

在 GitCode 仓库中，`gh --version` 会明确标识 pygitcode proxy、GitCode 目标和 `gc` 后端；`gh auth status` 文本显示本地账号选择和代理目标，不显示 token 前缀。在 GitHub 仓库中，这两个命令仍保持原生 GitHub CLI 输出。

## 已对齐能力

`gc issue view 42 -R OWNER/REPO --json number,comments` 返回可见评论数组，不拿 Issue 详情里的评论计数代替。[GitCode 单个 Issue 评论接口](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-issues-number-comments/) 最多读取 10 个数据页，每页 50 条，并用空页确认结束。逐条核对所属 Issue；无权限、超限、数据矛盾或不完整时不输出部分 JSON。并发编辑期间不能保证原子快照。保留 GitCode 的数字 ID、正文、用户、目标和时间字段；根据实有字段提供 `author.login`、`createdAt`、`updatedAt`，不推测 GitHub 专有的查看者、表态或审核属性。结构化读取不在 URL 中携带凭据；服务端允许时可匿名读取。普通文本详情和 `issue list` 不变。

`gc issue list/view --json closed` 直接使用 Issue 原生状态：关闭为 true，开放为 false，未知或缺失为 null。不增加请求，不改变未选字段。

`gc pr checks 42 -R owner/repo --json workflow,state,event` 可从同一份证据中按字段列出当前 PR
提交的各条流水线，不逐个列出作业，也不判断哪些检查为必需。`state` 为原生运行状态，没有
`bucket`；`COMPLETED` 不等于门禁通过。字段缺失或类型不符时返回 null。
退出码不变，非零原因写入 stderr。确认没有运行时输出 `[]`（退出 3）；扫描不完整、证据
不可获取或已过期时 stdout 无输出。去掉 `--json` 可查看完整的 v5 门禁及 v8 运行证据。

| 能力 | `gc` 支持情况 |
| --- | --- |
| Issue 和 PR 的 list/view/create/comment/edit/close 流程 | 支持 |
| 仓库的 view/list/create/clone/fork/edit/rename/delete/sync 流程 | 支持 |
| 根据当前分支推断 PR 编号 | 支持 |
| `pr create --fill`、`--fill-first`、`--fill-verbose` | 支持 |
| 适用命令中的 `--editor`、`--dry-run`、`--web` | 支持 |
| `--json`、`-q`、`-t` 输出处理 | 支持 |
| `ls` → `list`、`new` → `create` 等命令别名 | 支持 |
| 重复传入 `--label` 等多值参数 | 支持 |
| `--add-label` / `--remove-label` 等编辑辅助参数 | 支持 |
| `auth status --json hosts`、`--jq`、`--template` | 支持；格式化选项需要配合 `--json` |
| `pr reopen --comment`、`pr diff --name-only` | 支持 |
| `pr checkout --detach`、`--force` | 支持，使用已验证的 PR 源仓库 |
| `pr comment --edit-last`、`--create-if-none`、`--delete-last`、`--yes` | 支持，限当前用户的普通 PR 评论 |
| `pr diff --patch` | 支持，返回按提交划分的邮件格式补丁 |

### 创建组织仓库

`gc repo create ORG/NAME` 默认请求私有仓库，须显式指定 `--public` 才会请求公开。[组织接口](https://docs.gitcode.com/docs/apis/post-api-v-5-orgs-org-repos/) 的 `public` 是整数（0 私有、1 公开），[个人接口](https://docs.gitcode.com/docs/apis/post-api-v-5-user-repos/) 的 `private` 是布尔值。组织接口必须返回正确的仓库及明确、一致的可见性，`gc` 才会报告成功或执行显式指定的克隆。例如，仅有 `public: 0` 不代表仓库是私有的。返回未确认时，GitCode 仍可能已创建仓库；请先核实实际归属和可见性，再决定是否重试或推送。

`--source DIR` 会添加远端（默认 `origin`，可用 `--remote` 指定）；`--push` 推送当前分支，**裸仓库会镜像全部引用**，操作前先检查发布范围。`repo fork --remote` 可能把匹配的 origin 改名为 upstream；`--remote-name` 隐含 `--remote`。`repo create/edit` 的 `-h` 指主页，帮助请用 `--help`。

### 本地账号与结构化认证状态

`gc auth status --json hosts` 通过 GitCode API 验证列出的账号，返回以 `gitcode.com` 为键的 `hosts` 映射。`--active` 仅验证生效账号；PAT 登录与切换见[本地 GitCode 多账号](auth-accounts.md)。输出始终不包含 token；无法获取的 scopes 与 Git 协议字段省略。缺少 token 时返回 `{"hosts": {}}`；API 或网络认证验证失败时返回 `state: "error"` 的条目，退出码仍为 0。配置损坏、JSON 字段错误、jq 表达式错误或格式化参数错误仍会失败。gh proxy 启用时也保持纯机器可读输出。

```bash
gc auth status --json hosts
gc auth status --json hosts --jq '.hosts["gitcode.com"][0].login'
gc pr diff 42 --name-only
gc pr reopen 42 --comment "Ready for another review"
gc pr checkout 42 --detach
gc pr checkout 42 --force
```

`--template` 复用 CLI 已有的 Go template 子集。`pr diff --name-only` 通过单次请求读取完整文件变更集合，包含二进制、重命名和删除的文件。[文件变更端点](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-pulls-number-files/)未声明分页参数。`pr reopen --comment` 先重开 PR 再发表评论；评论失败时命令以失败退出，并明确报告 PR 已重开。

PR checkout 从已验证的源仓库拉取，不再假定源分支位于 `origin`。`--detach` 检出已核实的不可变 head SHA，不创建或重置本地分支。`--force` 只重置 upstream 对应同一源仓库及分支的已有本地分支，会丢弃该分支的本地提交与受跟踪文件的工作区修改。缺失、不相关或不明确的 upstream 均拒绝，remote 名称不必是 `origin`。不使用 `--force` 时，已有分支必须已指向核实的 SHA。新分支从该 SHA 创建；若现存 remote 中恰有一个使用规范 HTTPS/SSH 源 URL 及标准分支 fetch 映射，则保留对应 upstream。缺少 tracking ref 时，以 compare-and-swap 保护创建，绝不覆盖已有 ref。否则不擅自建立 upstream，之后使用 `--force` 前须明确配置源 remote/upstream。自定义端口、HTTPS URL 内嵌凭据和 remote helper 不作为 upstream 身份证明，不保存临时路由 remote。所有模式均要求 API 提供完整 head SHA；API 查询到拉取之间 head 已变化时，在改变本地检出状态前报错。URL 固定针对 Git 配置重写，不会禁用原生 HTTPS 重定向或替代 Git 认证。

### 按路径排除变更文件名

```bash
gc pr diff 42 --name-only --exclude '*.yml' -e 'generated/*'
```

直接调用 `gc` 会按原有顺序过滤文件列表，只匹配本来要显示的路径（重命名时不同时匹配新旧两个名字）。匹配完整路径或文件名，区分大小写，因此不含 `/` 的模式可以匹配任意层级的文件。`*` 可匹配单个路径分段内的零个或多个字符：`generated/*` 排除 `generated/a.py`，但保留 `generated/sub/a.py`。`**` 不递归。`?` 恰好匹配一个 Unicode 码点，不匹配斜杠。例如 `src/?.ts` 匹配 `src/图.ts` 而不匹配 `src/ui.ts`。

每个选项只接受一个非空模式，最多重复指定 32 个模式，每个模式最多 512 个 UTF-8 字节。这是 [gh v2.105.0](https://github.com/cli/cli/blob/v2.105.0/pkg/cmd/pr/diff/diff.go) 的子集：查询前拒绝方括号字符类、其他反斜杠转义、逗号、双引号和不可打印字符。面向 GitCode 的 `gh` 代理不转发此选项。普通 diff 和邮件格式补丁正文不支持过滤。 可用 \*、\?、\[、\] 匹配字面字符，例如 `pages/\[id\].tsx`。

### PR 评论历史与补丁

```bash
gc pr comment 42 --edit-last --body "Updated review summary"
gc pr comment 42 --edit-last --create-if-none --body-file summary.md
gc pr comment 42 --delete-last --yes
gc pr diff 42 --patch > review.patch
```

评论历史操作读取全部分页，按创建时间选取当前用户最新的**普通 PR 评论**，不依赖更新时间或 API 返回顺序。身份判断优先使用稳定用户 ID，其次使用 login，始终不使用显示名称。行内评论与讨论回复不参与选择。身份、评论类型、分页或创建时间无法确认时，命令在写入前失败。`--create-if-none` 必须配合 `--edit-last`，且仅在完整、有效的历史中不存在匹配评论时创建。`--yes` 必须配合 `--delete-last`；否则删除前会确认，默认选择否。

历史参数不能与行内评论、讨论回复或 web 参数混用。编辑支持 `--body`、`--body-file`（`-` 表示标准输入）与 `--editor`，编辑器预填选中评论的正文。未显式指定正文来源时，交互模式打开编辑器，非交互模式要求提供正文来源。取消编辑或正文为空时不写入。

评论修改与删除使用 GitCode 官方文档中的[编辑](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-repo-pulls-comments-id)和[删除](https://docs.gitcode.com/docs/apis/delete-api-v-5-repos-owner-repo-pulls-comments-id)接口。`--patch` 使用 `GET /repos/{owner}/{repo}/pulls/{number}/patch`，已于 2026-10-30 对公开仓库 `GitCode-official-team/GitCode-Docs` 的 PR #1 做只读探测，确认返回邮件格式补丁。该端点未列入公开 v5 文档；CLI 拒绝非补丁响应，不会用聚合 diff 替代。`--patch` 与 `--name-only` 互斥。请将 `--patch` 输出重定向到文件或管道：返回文本以 UTF-8 字节写出，不剥除 ANSI 序列、不转换或追加换行。直接输出到终端会在写出任何补丁字节前被拒绝，避免执行不可信终端控制序列；普通 `pr diff` 仍用于可读查看。

### 克隆时不添加 fork 父仓库

`gc repo clone --no-upstream owner/project work -- --depth 1` 显式选择直接调用 gc 时已有的行为：gc 调用原生 `git clone`，不查询 fork 父仓库、不从父仓库抓取，也不注册父仓库 remote。省略 `work` 时使用 Git 的默认目录。原生 Git 的传输、URL 重写、分支跟踪和退出码仍然生效；该选项不保证用户配置下的 Git 会连接哪个地址。

此模式下，原生 Git 参数必须放在 `--` 后。例如 `-- -u PROGRAM` 指定的是 Git 的 **upload-pack**，不是 remote 名称。不带新选项的直接克隆仍按原方式透传 Git 参数。直接执行 `gc repo clone --upstream-remote-name team OWNER/FORK [DIRECTORY]` 可在 POSIX 上登记父仓库，不拉取父仓库，也不改变 origin 的跟踪分支。只支持长选项，需 GitCode API token、可信稳定父目录下不存在的目标及无额外 Git 参数。两次固定主机 Bearer GET 交叉核对 fork 和父仓的 ID 与名称，不跟随返回的 URL；原生 Git 只克隆 fork，不传递 CLI token。仅支持简单 Git 配置：有 URL 重写、Git 配置 include、凭据助手、自定义 remote/template/hook、不识别的配置或 Git 环境覆盖时拒绝，不绕过现有设置。原生 clone 或 remote 配置失败返回非零，新目录可能保留供检查；不复用已有路径，不保证后续操作修改 Git 配置后的行为。GitCode 目标的 gh 代理仍拒绝两个 upstream 选项。

## 设置检出目录的默认 GitCode 仓库

```sh
gc repo set-default upstream             # 已存在的 GitCode 远端名
gc repo set-default owner/repo            # 必须与唯一 GitCode 远端中的仓库名完全相同
gc repo set-default --view
gc repo set-default --unset
```

这是对 `gh repo set-default` 的**部分兼容，仅影响读取**。设置、查看或取消默认仓库只操作本地 Git 配置，链接的 worktree 共享该设置。无需认证或联网，不修改远端的获取/推送 URL 或原生 `gh` 配置。只能选择在该仓库本地配置中直接声明、且只有一个受支持 GitCode **fetch** URL 的远端；仅在 include 文件或其他配置作用域声明的远端不能固定。若有多个远端对应相同仓库，请指定远端名。不提供交互式选单或 fork 父仓库查询。

**只有直接调用 `gc repo view`、`gc repo read-file` 和 `gc repo read-dir` 时才使用此默认仓库。** 显式仓库参数或 `-R` 优先；显式空值报错。未设置时仍使用 origin。配置损坏、远端被删除或改指其他仓库、URL 有歧义或被重写时，命令会停止，不回退到 origin。可重新设置、取消设置或显式指定目标。

**刚查看的仓库不一定是后续写操作的目标。** Issue、PR（含创建、分支推断和 checkout）、Release、Actions、标签、讨论、原始 API 和所有仓库管理命令均不采用此设置，目标选择与原来相同。要写入刚查看的仓库，请在支持的命令上显式指定 `-R`。`gh` 代理不读取此设置，不转发目标为 GitCode 的 `repo set-default` 命令。

## GitCode 差异与限制

| 范围 | `gc` 中的差异 |
| --- | --- |
| 认证方式 | 旧接口可能使用 `access_token` 查询参数。[直接 REST](../en/gitcode-rest-cli.md)、分类型搜索和有界个人状态读取使用 Bearer 请求头。避免记录凭据或请求 URL。 |
| Issue 创建/更新 API | GitCode 创建/更新 issue 时会在请求体中传入 `repo`。更新还要求 `title`；close/reopen 和部分字段编辑保留读取到的当前标题，无法取得标题时拒绝写入。 |
| 个人 Issue 状态 | 直调 `gc issue status -R OWNER/REPO` 只读取当前账号在[指定仓库](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-issues/)负责及创建的打开 Issue，核对仓库路径、用户登录名和两者的 ID。不请求账号的全局 Issue。提及队列在文本中注明不可用，`--json mentioned` 返回 `null`。另可用 `issue list --mention @me` 在本地按标题和描述中的字面提及筛选，不含评论，不能与 `--web` 合用。GitCode 代理拒绝 `gh issue status`。 |
| PR 状态 | `gc pr status -R OWNER/REPO -c`（`--conflict-status`）默认查看仓库第一页的打开 PR。加 `--page 2`（或其他正整数页码）可查看指定的 [PR 列表页](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-pulls/)。每次只读取一页，最多 20 个；仓库状态变化时，打开的 PR 可能移到其他页。它为每条记录读取一次 [PR 详情](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-pulls-number/)，只报告 `mergeable_state.conflict_passed`：通过、未通过，缺失或非布尔值显示未知；这不代表 PR 可以合入。详情读取失败或身份不一致时整个报告失败；不加 `-c` 不查询冲突详情。指向 GitCode 的代理拒绝 `gh pr status`。 |
| PR 状态 JSON | `gc pr status --json number,title` 部分实现 [gh 个人状态](https://cli.github.com/manual/gh_pr_status)：`currentBranch` 要求第一页中有唯一匹配的打开 PR，`createdBy` 和 `needsReview` 每次查询取前 100 个打开 PR，评审按 GitCode 语义。加 `-c` 或 `--scope` 时返回扁平数组。也可用 `gc pr list -s open -A @me --json number,title` 查询自己创建的打开 PR。 |
| 个人 PR 队列 | `gc pr status --scope need_my_review` 列出该队列中的打开 PR。即使在仓库内执行，默认也查询**整个账号**；加 `-R OWNER/REPO` 只显示目标仓库精确匹配的 PR。每次选择一个[官方范围](https://atomgit-api-doc.atomgit.com/10.users/185.list_authorized_users_pull_request_list.html)：`created_by_me`（我创建的）、`assigned_to_me`（分配给我的）、`need_my_approve`（需要我审查）、`need_my_review`（需要我评审）。后两者独立向平台查询，不根据指派人员推断，不表示已经批准或可以合入。不支持组合冲突检查、gh 代理或当前分支分组。 |
| PR squash | `--squash` 按当前 GitCode 契约发送 `merge_method=merge` 和独立布尔字段 `squash=true`。 |
| PR checkout 与分支删除 | 要求完整源仓库身份和完整 head SHA。fetch 使用源仓库规范 HTTPS URL 并校验提交；删除使用显式 SHA lease，保护并发推送。源元数据缺失或冲突时拒绝操作，仅仓库短名称或 `head.ref` 不足以定位。执行环境需具备原生 Git HTTPS 凭据。改变实际 fetch/push URL 的 Git 重写规则会被拒绝；通过核验的操作使用仅当前命令生效的固定目标，不修改持久 Git 配置。 |
| 写入结果 | merge 必须明确返回 `merged=true`（或整数 `1`）后才能报告成功或删除分支。重定向、已受理但未完成、非法 JSON 及非预期空响应均报错。结果不确定时应先核实远端状态再重试。已完成 merge/close 但分支删除被拒绝时，返回非零退出码并明确报告部分完成。 |
| PR 行内评论 | GitCode 使用 `path + position` 模型，`position` 为文件绝对行号。`--line` 校验行号位于 PR diff 中后原样传递；`--position` 跳过 diff 校验。`--side` 仅选择校验侧，不会发送给 GitCode，因此 LEFT 侧锚定仅为尽力支持，不保证准确。不支持选择 commit。 |
| PR review request changes | `--approve` 使用[原生审查接口](https://docs.gitcode.com/docs/apis/post-api-v-5-repos-owner-repo-pulls-number-review/)。与旧版 gc 不同，`--request-changes` 未核实阻塞性审查契约，返回非零且**不再代发评论**；确实只要普通反馈时显式使用 `--comment`。 |
| PR 合并保护 | [合并接口](https://docs.gitcode.com/docs/apis/put-api-v-5-repos-owner-repo-pulls-number-merge/)没有声明预期 head 或单 PR 的自动合并开关。响应 SHA 不等于写入前提；`--match-head-commit`、`--auto` 和 `--disable-auto` 均拒绝执行，不通过先读后合或轮询代替。 |
| PR 更新、回退和锁定 | `gc pr update-plan NUMBER -R OWNER/REPO` **只读**比较打开 PR 记录的提交，要求源与目标均明确属于所选仓库。输出两个提交 SHA、共同基点和提交关系；不读取分支实时位置、不检查冲突或权限、不更新分支。遇到跨仓、证据缺失或截断、读取中观察到 PR 变化时拒绝输出结论。更新和回退见 [SSH 写入要求](#命令指南)。[PR API 目录](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-pulls-number/)仍未核实锁定/解锁讨论的写入契约。指向 GitCode 的 `gh` 代理不转发 `pr update-plan` 或 `pr update-branch`。 |
| Issue 开发分支、讨论管理与转移 | 同仓创建前先[读取关联分支名](https://atomgit-api-doc.atomgit.com/3.issues/73.get_the_list_of_branches_associated_with_the_issue.html)，创建后复核，集合变化则停止更新。需要新增关联时，将原列表和新分支一并[全量 PUT](https://docs.gitcode.com/en/docs/apis/put-api-v-5-repos-owner-repo-issues-number-related-branches/)，随后核对响应和回读结果。操作非原子，仍可能覆盖并发修改。关联失败会跳过检出、保留远端分支；重试前先核实两处状态。[Issue API 目录与更新接口](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-issues-number/)未核实锁定/解锁、置顶/取消置顶或转移。不会关闭后复制 Issue 或用标签模拟。 |
| Issue 删除 | `gc issue delete` 依赖 GitCode issue 删除行为，该接口目前未在公开 API 中明确记录，后续可能变化。 |
| Draft/ready 操作 | `gc pr ready --undo` 通过 GitCode 的 PR 更新能力切换 draft 状态，但语义可能不同于 GitHub draft PR。 |
| 仓库同步 | `gc repo sync [-b 分支]` 从 fork 的父仓库同步一个远端分支，不做全分支同步。详见[仓库同步](repo-sync.md)；不支持任意 `--source`、`--force` 或同步本地检出。 |
| 按归档状态筛选 | 直接运行 `gc repo list [OWNER] --archived` 或 `--no-archived`，在原有的[当前用户](https://docs.gitcode.com/docs/apis/get-api-v-5-user-repos/)、[指定用户公开仓库](https://docs.gitcode.com/en/docs/users/#5-get-the-public-repositories-of-a-user)或[组织](https://docs.gitcode.com/docs/apis/get-api-v-5-orgs-org-repos/)列表内筛选。状态取自响应字段，不是查询参数，也不代表可见性。先筛选再取 `--limit`，不逐仓查询详情。在应用条数限制前验证每个已获取页面的行格式及仓库 ID 是否缺失或重复。若匹配状态无法确认、分页无效或扫描 100 页仍无法确定结果，则报错且不输出部分列表。不加这两个选项会保留未知项，使用 `--json nameWithOwner,isArchived` 可看到 `null`。GitCode 目标的 gh 代理不转发这两个选项。 |
| 仓库归档 | `gc repo view --json isArchived` 根据[仓库详情](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo/)读取归档状态；状态未知或字段矛盾时输出 `null`。`repo archive` 和 `repo unarchive` 确认后调用[组织仓库状态接口](https://docs.gitcode.com/docs/apis/put-api-v-5-org-org-repo-repo-status/)并核验，整数 `2` 归档、`0` 恢复。使用 `--yes` 前先核对目标（默认 origin）。 |
| 仓库主题与部署密钥 | `repo edit --add-topic/--remove-topic` 读取后整体替换 GitCode 项目标签，请避免并发编辑。多项设置分次写入，可能部分成功。`--visibility` 需同时指定 `--accept-visibility-change-consequences`。仓库部署密钥不可用。 |
| 浏览器流程 | `--web` 会打开对应 GitCode 页面；页面内创建或编辑能力取决于 GitCode Web UI。 |

个人状态通过 `GET /api/v5/user/pulls` 传入所选范围和 `state=open`。该接口未列出仓库筛选参数。仅在传入 `-R` 时，先在同一 API 域读取[仓库元数据](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo/)，以仓库数字 ID 和规范 `full_name` 确认目标（支持平台认可的 ASCII 大小写变体）；然后在本地按 PR 的 `base.repo.full_path` 和 `base.repo.id` 同时匹配，不使用来源分支的 fork 仓库名。只输出目标仓库、PR 编号和标题。最多读取 10 个数据页（每页 100 条）并确认末尾空页，响应合计不超过 16 MiB（含可选的仓库元数据读取，最多 1 MiB）。任何页读取失败、身份缺失、记录重复或超限都会终止，不会误报为空或输出部分结果。只使用[官方通用 Bearer 请求头](https://docs.gitcode.com/docs/apis/)；接口文档列出了查询参数令牌，但四个范围均已通过真实 GitCode 账号的 Bearer 验收；不会回退到查询参数。

GitCode 的[本人列表](https://docs.gitcode.com/en/docs/apis/get-api-v-5-user-repos/)、[组织列表](https://docs.gitcode.com/en/docs/apis/get-api-v-5-orgs-org-repos/)和[仓库详情](https://docs.gitcode.com/en/docs/apis/get-api-v-5-repos-owner-repo/)英文示例中，同一仓库 ID 对应中文状态与英文 `start` 或 `close`。新列表筛选和列表 `isArchived` 仅在已知 0/2 状态及中文标签之外接受这两个精确值。[另一套 AtomGit 文档](https://atomgit-api-doc.atomgit.com/en/10.users/172.get_user_s_specific_repository.html)针对 `api.atomgit.com`，其中的不同拼写不作为 GitCode 判定依据。上述仅有文档及离线测试证据，尚未实测；`repo view` 解析行为不变。

POSIX 下 token 配置使用私有目录（`0700`）、原子替换文件（`0600`），并拒绝链接存储。HTTP 传输日志及抛出的错误会脱敏当前 token。Windows 文件隐私依赖用户 profile 的 ACL。

squash/title 契约已于 2026-10-30 对照[合并 PR](https://docs.gitcode.com/docs/apis/put-api-v-5-repos-owner-repo-pulls-number-merge)和[更新 Issue](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-issues-number)文档核实；离线契约测试不代表已验证真实 sandbox 兼容性。

### 仓库内的个人 Issue 状态

脚本可用 `gc issue status -R owner/repo --json assigned,createdBy` 或 `--jq '.assigned[].title'`。
也可用 `--json number,title,url,comments` 为各组选择 Issue 字段，组名与字段名不可混用。此处 `comments` 为数量。选取正文时注意敏感内容。每组最多 10 个数据页，每页 50 条，
再读至空页；身份不明、畸形或重复数据、限流、分页超界均整次失败，不输出部分结果。这是依次读取，不保证事务快照。
离线契约测试不等于真实账号验收。

[列表接口文档](https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-issues/)将 `assignee` 称为指派人 ID。
在 GitCode 的只读对照中，传登录名能返回预期条目，传用户对象 ID 则返回 404。命令以当前账号的登录名查询
`assignee` 和 `creator`，再用登录名和 ID 核对每条结果中的对应身份，不会更换筛选值重试。

如果响应提供首页、上一页、下一页或末页等分页提示，提示必须与请求的页码、仓库、过滤条件和实际收到的分页一致。
命令不会跟随响应链接。不传 `-R` 时，只接受可无歧义定位的 GitCode origin。

SDK 的 `IssueAdapter.status` 使用相同的核验队列，仍返回 `AdapterActionResult`。
标准 `GitCodeClient` 复用自身 HTTP 传输，执行仅使用 Bearer 头的有界读取；
自定义客户端须显式实现 `read_issue_status_page(endpoint, params)`，返回有界 JSON、响应头和准确的规范请求 URL，
不得重试或跟随重定向。标准客户端不接受账号或仓库元数据请求携带查询参数；仓库 Issue 队列只允许
打开状态、有界分页以及创建人或指派人中的一种过滤条件。不支持的客户端在读取 token 前即拒绝。

`gc repo view OWNER/REPO --json stargazerCount` 只读取一次仓库详情：保留原生非负整数（含 0），不可用时返回 `null`。原有 `stargazers` 字段和仓库列表不变。
