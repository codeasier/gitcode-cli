# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-12-30

本次发布以官方 gh 2.108.0 为基准补齐命令面与参数面：可见命令路径 84 → 170、逐命令统计的匹配参数 360 → 816（其中 727 项登记为已实现），146 个叶命令中 130 个已实现或提供受限替代；新增隔离式 CLI OAuth 登录、gh 风格模板与 JSON 投影、有界搜索与社区命令、Actions 证据与构件提取、Issue/PR 扩展操作以及本地工具命令组。本次发布没有移除任何命令或参数，依赖与 Python 版本要求不变。

### Added

- 输出层按 `--json` 请求的字段先投影再交给 `--jq` 并保留字段顺序；`--template` 改用 gh 风格的 Go text/template JSON 子集（`range`/`with`/`if-else`、变量绑定、`printf`、`index`、`len`、`pluck`/`join`、`tablerow`、颜色与链接等）；应用上下文不再在其表示中包含令牌 ([#278](https://github.com/codeasier/gitcode-cli/pull/278))
- 新增显式 gitcode.com 账号选择与浏览器辅助的 PAT 替换、`gc auth refresh`、`gc auth setup-git`（仅在显式调用时改写全局 Git 配置）、本地偏好设置 `gc config get/list/set/clear-cache`、类型化 REST 字段与 JSON 输入、私有 GET 缓存与清除、`gc help` 主题、`gc licenses` 与 shell 补全 ([#279](https://github.com/codeasier/gitcode-cli/pull/279), [#253](https://github.com/codeasier/gitcode-cli/pull/253))
- 仓库与 Release 新增创建/派生/设置/归档流程、模板、选定 JSON 字段、Release 准备与附件处理；`repo clone --upstream-remote-name` 显式验证父仓；`repo view` 暴露 `stargazerCount` ([#280](https://github.com/codeasier/gitcode-cli/pull/280), [#277](https://github.com/codeasier/gitcode-cli/pull/277), [#242](https://github.com/codeasier/gitcode-cli/pull/242))
- 新增默认分支的代码与提交搜索（限单仓库、结果有界）、`gc status`、`gc browse`、任务标签与讨论更新，以及索引结果的更多过滤 ([#281](https://github.com/codeasier/gitcode-cli/pull/281))
- Actions 新增原生 run 与 step 投影、有界过滤器、watch 与 check 模式与已校验构件提取；`run view` 暴露原生 status；`workflow view --yaml --ref` 支持固定的完整提交 SHA ([#282](https://github.com/codeasier/gitcode-cli/pull/282), [#246](https://github.com/codeasier/gitcode-cli/pull/246), [#275](https://github.com/codeasier/gitcode-cli/pull/275))
- Issue 新增开发分支、恢复草稿、mention 过滤、文件附件、同组织看板关联（`gc project`）与 `gc issue related-prs`；`issue view` 暴露 `closed` ([#283](https://github.com/codeasier/gitcode-cli/pull/283), [#274](https://github.com/codeasier/gitcode-cli/pull/274), [#243](https://github.com/codeasier/gitcode-cli/pull/243))
- PR 新增 review 与编辑选项、附件、看板链接、更丰富的投影、checkout 与 worktree 处理、`pr checkout` 的 `co` 别名，以及本地 PR 轮询预设（`gc event`） ([#284](https://github.com/codeasier/gitcode-cli/pull/284))
- 新增本地工具命令组：`gc alias`（展开参数但不经过 shell）、`gc extension`/`gc ext`/`gc extensions`（下载的扩展脚本只是审阅副本）、`gc skill`、`gc ssh-key`、`gc ruleset`（映射到分支保护）与 `gc preview` ([#285](https://github.com/codeasier/gitcode-cli/pull/285))
- 新增隔离式 CLI OAuth 登录：浏览器配对、回调与同意、broker start/redeem、原生 HTTPS 客户端、fail-closed 凭据存储、终端编排与独立 broker 服务入口；Windows 凭据库只保存显式账号选择元数据 ([#255](https://github.com/codeasier/gitcode-cli/pull/255), [#258](https://github.com/codeasier/gitcode-cli/pull/258), [#259](https://github.com/codeasier/gitcode-cli/pull/259), [#260](https://github.com/codeasier/gitcode-cli/pull/260), [#261](https://github.com/codeasier/gitcode-cli/pull/261), [#262](https://github.com/codeasier/gitcode-cli/pull/262), [#263](https://github.com/codeasier/gitcode-cli/pull/263), [#264](https://github.com/codeasier/gitcode-cli/pull/264), [#265](https://github.com/codeasier/gitcode-cli/pull/265), [#267](https://github.com/codeasier/gitcode-cli/pull/267), [#268](https://github.com/codeasier/gitcode-cli/pull/268))
- 新增可复现的原生 gh 参考采集与差异清单（保留 2.89.0 夹具），校验公开解析器、可见别名、取值元数、JSON 字段名与登记分类，并新增 `docs/gh-2.108.0.md` ([#286](https://github.com/codeasier/gitcode-cli/pull/286))

### Changed

- `--json ... --jq` 的字符串结果不再加引号，并逐个流式输出；独立 `-q` 仍返回单个 JSON 文档 ([#278](https://github.com/codeasier/gitcode-cli/pull/278))
- `--json` 在输出被重定向时改为单行 JSON，终端仍输出缩进格式 ([#278](https://github.com/codeasier/gitcode-cli/pull/278))
- `--template` 仅对简单字段替换保留 gc 的逐行隐式迭代与行尾换行；其他模板按显式换行（如 `println`）渲染，不再自动追加换行 ([#278](https://github.com/codeasier/gitcode-cli/pull/278))
- 语法错误、未知函数、越界索引与非法 `printf` 的模板现在以 `template error` 非零退出，不再把无法识别的动作原样输出 ([#278](https://github.com/codeasier/gitcode-cli/pull/278))
- `--jq` 与 `--template` 同时给出时报错，不再只取其一；`--jq` 的安装提示改为 `pip install jq` ([#278](https://github.com/codeasier/gitcode-cli/pull/278))
- `pr status` 对重复或矛盾的个人范围选择器在发请求前失败关闭 ([#244](https://github.com/codeasier/gitcode-cli/pull/244), [#276](https://github.com/codeasier/gitcode-cli/pull/276))
- `pr diff --exclude` 支持用反斜杠转义 `*`、`?`、`[`、`]`，仍拒绝字符类、逗号与双引号 ([#247](https://github.com/codeasier/gitcode-cli/pull/247))
- `repo clone` 的上游父仓验证改为显式 `--upstream-remote-name`，`-u` 保留给原生 Git upload-pack ([#277](https://github.com/codeasier/gitcode-cli/pull/277))
- 私有 CA 信任只作用于单个显式 OAuth broker ([#270](https://github.com/codeasier/gitcode-cli/pull/270))

### Fixed

- Release 在已观测的小写元数据中保留附件 ([#257](https://github.com/codeasier/gitcode-cli/pull/257))
- 固定 GitCode OAuth 身份请求的边界，并在首次写入凭据库前绑定预期登录名 ([#266](https://github.com/codeasier/gitcode-cli/pull/266), [#269](https://github.com/codeasier/gitcode-cli/pull/269))

## [0.2.0] - 2026-11-26

本次发布大幅扩展直连 GitCode 的命令面，新增 `gc api`、`gc release`、Actions 查看与运行、全站搜索、任务标签、组织与讨论、仓库文件/目录读取等命令，并补齐多项 `gh` 兼容参数与结构化 JSON 投影；同时收紧写操作的目标校验、附件完整性检查和代理/鉴权失败路径。

### Added

- 新增 `gc api`，直连固定 origin 的 GitCode REST v5/v8 JSON 接口，不提供 GraphQL、重定向或透明代理路由 ([#192](https://github.com/codeasier/gitcode-cli/pull/192))
- 新增 `gc release` 的 list/view/create/edit、下载与附件 upload/delete-asset，写入前后验证元数据，并按 SHA-256 比对本地附件 ([#194](https://github.com/codeasier/gitcode-cli/pull/194), [#226](https://github.com/codeasier/gitcode-cli/pull/226))
- 新增 GitCode Actions 命令：`gc workflow list/view/run`、`gc run list/view/watch/rerun/cancel/artifacts/download` 与 `gc pr checks`，区分 v5 门禁与 exact-head v8 证据，并支持 run/workflow 的选定 JSON 字段 ([#193](https://github.com/codeasier/gitcode-cli/pull/193), [#204](https://github.com/codeasier/gitcode-cli/pull/204), [#208](https://github.com/codeasier/gitcode-cli/pull/208), [#213](https://github.com/codeasier/gitcode-cli/pull/213), [#217](https://github.com/codeasier/gitcode-cli/pull/217), [#224](https://github.com/codeasier/gitcode-cli/pull/224), [#225](https://github.com/codeasier/gitcode-cli/pull/225), [#229](https://github.com/codeasier/gitcode-cli/pull/229), [#230](https://github.com/codeasier/gitcode-cli/pull/230), [#238](https://github.com/codeasier/gitcode-cli/pull/238))
- 新增全站搜索 `gc search repos/issues/prs/users`，并验证 fork 与隐私过滤语义 ([#195](https://github.com/codeasier/gitcode-cli/pull/195), [#214](https://github.com/codeasier/gitcode-cli/pull/214), [#222](https://github.com/codeasier/gitcode-cli/pull/222), [#234](https://github.com/codeasier/gitcode-cli/pull/234))
- 新增仓库任务标签 `gc label list/create/edit/clone/delete`（支持按名称排序）、组织列表 `gc org list`，以及仓库讨论的 list/view/replies/create/edit/comment ([#195](https://github.com/codeasier/gitcode-cli/pull/195), [#205](https://github.com/codeasier/gitcode-cli/pull/205), [#209](https://github.com/codeasier/gitcode-cli/pull/209), [#239](https://github.com/codeasier/gitcode-cli/pull/239))
- 新增 `gc repo read-file` 与 `gc repo read-dir`：单请求读取文件、分页读取目录、固定 tree 校验、选定 JSON 字段与 `--clobber` 原子本地替换 ([#199](https://github.com/codeasier/gitcode-cli/pull/199), [#202](https://github.com/codeasier/gitcode-cli/pull/202), [#206](https://github.com/codeasier/gitcode-cli/pull/206), [#207](https://github.com/codeasier/gitcode-cli/pull/207), [#212](https://github.com/codeasier/gitcode-cli/pull/212), [#219](https://github.com/codeasier/gitcode-cli/pull/219), [#223](https://github.com/codeasier/gitcode-cli/pull/223), [#235](https://github.com/codeasier/gitcode-cli/pull/235))
- 新增 `repo sync-status`、`repo clone --no-upstream`、`repo list` 归档状态过滤，并在 `repo status` 中报告 PR 冲突 ([#197](https://github.com/codeasier/gitcode-cli/pull/197), [#215](https://github.com/codeasier/gitcode-cli/pull/215), [#218](https://github.com/codeasier/gitcode-cli/pull/218), [#220](https://github.com/codeasier/gitcode-cli/pull/220))
- `gc pr` 新增个人状态范围、只读提交更新计划与冲突检查分页 ([#203](https://github.com/codeasier/gitcode-cli/pull/203), [#211](https://github.com/codeasier/gitcode-cli/pull/211), [#224](https://github.com/codeasier/gitcode-cli/pull/224))
- PR 人员编辑改用原生 assignee/approval reviewer 端点，标签编辑改用定向增删端点，并支持用编号或标题设置 milestone ([#176](https://github.com/codeasier/gitcode-cli/pull/176), [#179](https://github.com/codeasier/gitcode-cli/pull/179), [#180](https://github.com/codeasier/gitcode-cli/pull/180))
- 补齐 7 项 gh 兼容参数：`auth status --json/--jq/--template`（单 host 验证且不导出 token）、`pr reopen --comment`、`pr diff --name-only` 与 `pr checkout --detach/--force`；同步兼容性登记表、中英文说明及离线回归测试 ([#166](https://github.com/codeasier/gitcode-cli/pull/166))
- 补齐剩余 5 项占位参数：`pr comment --edit-last/--create-if-none/--delete-last/--yes` 仅管理当前用户最新普通评论，验证完整历史与归属并默认确认删除；`pr diff --patch` 返回服务端按提交划分的邮件格式补丁，拒绝非补丁响应 ([#166](https://github.com/codeasier/gitcode-cli/pull/166))
- `gc auth` 新增可选命名账号（`login --account`、`switch`、按账号 logout），默认单 token 行为保持不变 ([#196](https://github.com/codeasier/gitcode-cli/pull/196))
- `@me` 在 issue/PR 列表过滤与 issue 指派中解析为已验证的当前账号登录名 ([#181](https://github.com/codeasier/gitcode-cli/pull/181))
- issue/PR 的创建、列表与查看统一响应式 JSON 投影，`issue view --json comments` 返回已验证的评论行 ([#172](https://github.com/codeasier/gitcode-cli/pull/172), [#177](https://github.com/codeasier/gitcode-cli/pull/177), [#231](https://github.com/codeasier/gitcode-cli/pull/231))

### Changed

- 未验证契约的 `gc issue close --reason` 与 `gc pr edit --remove-milestone` 在发请求前失败关闭；`repo sync` 在写入前要求目标确为 fork，且请求始终显式携带分支 ([#182](https://github.com/codeasier/gitcode-cli/pull/182), [#183](https://github.com/codeasier/gitcode-cli/pull/183))
- `gc issue list` 默认只列 open issue，与 `gh` 默认一致 ([#237](https://github.com/codeasier/gitcode-cli/pull/237))
- `gc issue status` 只读取仓库范围内指派或创建的 issue，不再读取全站 feed；mention 过滤按不可用处理 ([#210](https://github.com/codeasier/gitcode-cli/pull/210))

### Fixed

- 修复 Windows 管道与文件重定向下 CLI 帮助输出的编码问题 ([#198](https://github.com/codeasier/gitcode-cli/pull/198))
- 修复 gh 代理在显式 host/位置参数下的目标路由，以及无效 HTTP 代理配置引发的非预期异常 ([#200](https://github.com/codeasier/gitcode-cli/pull/200), [#241](https://github.com/codeasier/gitcode-cli/pull/241))
- 修复 `repo view` 归档状态回读、组织仓库创建可见性确认、`repo fork --org` 目标组织校验与 repository search 的 Bearer-only 鉴权 ([#173](https://github.com/codeasier/gitcode-cli/pull/173), [#201](https://github.com/codeasier/gitcode-cli/pull/201), [#221](https://github.com/codeasier/gitcode-cli/pull/221), [#228](https://github.com/codeasier/gitcode-cli/pull/228))
- 修复 `pr checkout`/分支删除未绑定已验证源仓库与 head SHA 的问题，并拒绝改写远端 URL 的 Git 配置 ([#172](https://github.com/codeasier/gitcode-cli/pull/172))
- 修复 PR 文件变更集合在返回 100 个或更多文件时误判为重复分页而失败，并为 `pr diff` 增加排除模式（含单字符模式） ([#170](https://github.com/codeasier/gitcode-cli/pull/170), [#216](https://github.com/codeasier/gitcode-cli/pull/216), [#236](https://github.com/codeasier/gitcode-cli/pull/236))
- 修复 `pr merge --delete-branch` 在未确认合并成功时清理分支、`pr ready` 非幂等以及最终标签删除失败的问题 ([#169](https://github.com/codeasier/gitcode-cli/pull/169), [#174](https://github.com/codeasier/gitcode-cli/pull/174), [#175](https://github.com/codeasier/gitcode-cli/pull/175))
- 修复 issue/PR JSON 投影在状态、milestone 与 URL 字段上的不一致，回读失败时不再用请求值伪造输出 ([#172](https://github.com/codeasier/gitcode-cli/pull/172), [#176](https://github.com/codeasier/gitcode-cli/pull/176), [#177](https://github.com/codeasier/gitcode-cli/pull/177))

## [0.1.7] - 2026-10-29

本次发布新增 `gc repo` 仓库命令组，补齐 `gh` 的仓库管理能力，并引入文件读写服务基元与独立维护的 GitCode MCP 运行时，让仓库操作与 MCP 集成场景更完整。

### Added

- 新增 `gc repo` 命令组，补齐 `gh` 仓库命令缺口：`repo view`（含 README 展示与 `--json/-q/-t`）、`repo list`（分页及可见性/语言/fork/source 客户端过滤）、`repo create`（支持 org 创建、`--public/--private`、`--add-readme`、模板与 `--clone`）、`repo clone`、`repo fork`（`--clone`/`--org`）、`repo edit`、`repo rename`（同步更新本地 origin 远端）、`repo delete`、`repo sync`（基于 GitCode fork 同步 API） ([#145](https://github.com/codeasier/gitcode-cli/pull/145))
- gh proxy 现支持 `repo` 子命令的位置参数主机路由，并将已实现的 repo 子命令纳入 GitCode 目标白名单；`archive`/`unarchive`/`deploy-key`/`set-default` 等在注册表中按 GitCode API 实况标记为不可用并注明原因 ([#145](https://github.com/codeasier/gitcode-cli/pull/145))
- 新增 `FileService`、`RepoService` 与 `RepoAdapter`，为 GitCode Contents API 提供无凭据的单文件读写基元，并封装 `repo` 命令所需的仓库接口 ([#160](https://github.com/codeasier/gitcode-cli/pull/160))
- 仓库新增独立维护的 `codeasier-gitcode-mcp` 0.3.0 运行时（31 个工具，支持 stdio、Streamable HTTP 与 OAuth），采用独立的 `mcp-v*` 发布标签与变更日志，不随 `pygitcode` 安装 ([#157](https://github.com/codeasier/gitcode-cli/pull/157), [#159](https://github.com/codeasier/gitcode-cli/pull/159))

### Changed

- 仓库及 Contents 相关请求在 `access_token` 之外补充 `private-token` 请求头，兼容 GitCode 仓库接口的鉴权要求 ([#145](https://github.com/codeasier/gitcode-cli/pull/145))
- 新增架构导向的 `AGENTS.md` 层级与 MCP 部署、OAuth、迁移文档，明确 CLI 与 MCP 两个分发包的边界 ([#144](https://github.com/codeasier/gitcode-cli/pull/144), [#157](https://github.com/codeasier/gitcode-cli/pull/157))

## [0.1.6] - 2026-09-12

本次发布修复 `pr comment --line` 的行内评论锚定问题，并新增回复已有 review discussion 的能力，让 PR 评论交互更准确完整。

### Added

- `pr comment` 新增 `--discussion-id` 选项，通过 GitCode 专属回复接口对已有 review discussion 发表回复，输出新评论的 `noteId`，且禁止与 `--path`/`--position`/`--line`/`--side`/`--commit-id`/`--commit`/`--web` 同时使用 ([#153](https://github.com/codeasier/gitcode-cli/pull/153))

### Fixed

- 修复 `pr comment --line` 将绝对文件行号误换算为 diff 序号导致行内评论位置错误的问题，改为校验后原样发送行号；同时保留显式 `--position 0`，避免静默退化为普通评论。`--side` 仅用于 diff 校验，LEFT 侧锚定不保证准确 ([#152](https://github.com/codeasier/gitcode-cli/pull/152))

## [0.1.5] - 2026-09-07

本次发布聚焦于补齐 `issue`/`pr` 在分页与数据映射上的兼容缺口，新增 PR 合并就绪度审计与可选的 `gh` 命令代理集成，让大规模仓库与 `gh` 混合使用场景更可控。

### Added

- 新增 `gc pr audit` 命令，基于合并就绪规则对 PR 进行审计，支持 `--limit`、`--only-fail` 与 `--fail-exit` 等选项，便于在 CI 中对 PR 做合并前检查 ([#146](https://github.com/codeasier/gitcode-cli/pull/146))
- 新增 `gc setup gh-proxy` 可选集成，安装受管代理后可将 `gh` 命令按仓库 host/origin 自动路由到 GitCode 或原生 GitHub，并支持 `--configure` 配置 shell PATH 与 OpenCode 指令 ([#141](https://github.com/codeasier/gitcode-cli/pull/141))

### Fixed

- 修复 `issue list` 仅获取首页导致超出 API 默认页（20 条）的结果不可达的问题，现在会跨页拉取直到满足 `--limit` 或返回空页，多标签 AND 过滤时 `--limit` 仍按匹配项计数 ([#142](https://github.com/codeasier/gitcode-cli/pull/142), [#143](https://github.com/codeasier/gitcode-cli/pull/143))
- 修复 `pr view --json` 缺少 commit OID 字段的问题，将 GitCode 返回的 SHA 映射为与 `gh` 一致的 `headRefOid`/`baseRefOid` 等字段 ([#147](https://github.com/codeasier/gitcode-cli/pull/147), [#148](https://github.com/codeasier/gitcode-cli/pull/148))

## [0.1.4] - 2026-08-10

本次发布继续完善 `gc pr` 的 `gh` 兼容行为，补齐关联 issue 查询与评论分页，并将兼容状态纳入仓库统一维护，使命令能力与兼容性进度更清晰、可靠。

### Added

- `pr view --json closingIssuesReferences` 新增关联 issue 查询支持，使用 GitCode 服务端关系数据返回将由 PR 关闭的 issue ([#136](https://github.com/codeasier/gitcode-cli/pull/136))
- 新增 `gc compat report`、`gc compat stats` 与 `gc compat list` 命令，并引入声明式兼容性注册表，便于查看和维护 `gc` 与 `gh` 的命令及参数支持状态 ([#138](https://github.com/codeasier/gitcode-cli/pull/138))

### Fixed

- 修复 PR 评论仅获取第一页的问题，确保查看和处理评论时保留完整分页结果 ([#134](https://github.com/codeasier/gitcode-cli/pull/134))
- 修复 `pr edit --base` 在 GitCode 不支持修改目标分支时仍继续请求的问题，改为明确报告不支持的能力 ([#137](https://github.com/codeasier/gitcode-cli/pull/137))

## [0.1.3] - 2026-06-04

本次发布聚焦于继续补齐 `gc issue` 与 `gc pr` 的 `gh` 兼容行为，完善 PR 查询与评论能力，并修正多处参数解析、输出格式与边界条件问题，让日常命令行使用与脚本集成更加稳定可预期。

### Added

- `pr list` 新增按合并时间筛选能力，便于在较长时间范围内筛选已合并 PR，并补齐 PR 评论行号映射支持，改善 review/comment 相关场景的可用性 ([#128](https://github.com/codeasier/gitcode-cli/pull/128), [#129](https://github.com/codeasier/gitcode-cli/pull/129))

### Fixed

- 修复 `pr list` 搜索状态解析与分页行为，减少带筛选条件时结果异常或翻页不一致的问题 ([#131](https://github.com/codeasier/gitcode-cli/pull/131))
- 修复 `issue` 命令在状态筛选、列表作者解析、查看输出、评论、关闭、重新打开、编辑参数校验与里程碑处理等方面的兼容性缺口，降低与 `gh` 使用习惯不一致带来的困扰 ([#96](https://github.com/codeasier/gitcode-cli/pull/96), [#98](https://github.com/codeasier/gitcode-cli/pull/98), [#102](https://github.com/codeasier/gitcode-cli/pull/102), [#113](https://github.com/codeasier/gitcode-cli/pull/113), [#114](https://github.com/codeasier/gitcode-cli/pull/114), [#115](https://github.com/codeasier/gitcode-cli/pull/115), [#116](https://github.com/codeasier/gitcode-cli/pull/116), [#117](https://github.com/codeasier/gitcode-cli/pull/117), [#118](https://github.com/codeasier/gitcode-cli/pull/118), [#119](https://github.com/codeasier/gitcode-cli/pull/119), [#120](https://github.com/codeasier/gitcode-cli/pull/120), [#121](https://github.com/codeasier/gitcode-cli/pull/121), [#122](https://github.com/codeasier/gitcode-cli/pull/122))
- 修复 `jq` CLI fallback 多项输出解析问题，以及 review 语义、模板和重复 close 近似处理等边界行为，提升脚本化与兼容模式下的稳定性 ([#89](https://github.com/codeasier/gitcode-cli/pull/89), [#91](https://github.com/codeasier/gitcode-cli/pull/91), [#95](https://github.com/codeasier/gitcode-cli/pull/95))

### Changed

- 持续收敛 `gh` 兼容层语义，补充 pending/unsupported 标志的显式反馈，并将部分能力检查前移到命令层，使兼容行为更清晰可维护 ([#88](https://github.com/codeasier/gitcode-cli/pull/88), [#90](https://github.com/codeasier/gitcode-cli/pull/90), [#97](https://github.com/codeasier/gitcode-cli/pull/97))
- 忽略本地生成文件并整理中英文文档结构，减少仓库噪音并提升用户文档可读性 ([#81](https://github.com/codeasier/gitcode-cli/pull/81), [#99](https://github.com/codeasier/gitcode-cli/pull/99), [#100](https://github.com/codeasier/gitcode-cli/pull/100), [#123](https://github.com/codeasier/gitcode-cli/pull/123))

## [0.1.2] - 2026-05-05

本次发布聚焦于提升 `gc` 与 `gh` 的交互兼容性、修复常见命令边界行为，并补齐发布链路自动化，使日常使用与后续发版流程更加稳定顺畅。

### Added

- `help` 输出按 `gh` 风格重新分组与对齐，提升常用命令的可发现性 ([#77](https://github.com/codeasier/gitcode-cli/pull/77))

### Fixed

- 修复 `issue`/`pr` 多个 pending 命令流在 `gh` 兼容场景下的行为不一致问题，降低脚本化调用时的意外结果 ([#73](https://github.com/codeasier/gitcode-cli/pull/73))
- 修复编辑 issue 最后一条评论后接口返回空 payload 时的崩溃问题 ([#75](https://github.com/codeasier/gitcode-cli/pull/75))
- 修复 PR review 评论语义与评论投递方式，减少 review/comment 行为偏差，并补齐 `pr checkout`、`issue close/reopen` 等边界场景处理 ([#61](https://github.com/codeasier/gitcode-cli/pull/61), [#62](https://github.com/codeasier/gitcode-cli/pull/62), [#66](https://github.com/codeasier/gitcode-cli/pull/66), [#55](https://github.com/codeasier/gitcode-cli/pull/55))
- 修复认证、网络与参数冲突等错误场景的退出码和错误反馈，改善命令行可预期性 ([#41](https://github.com/codeasier/gitcode-cli/pull/41), [#42](https://github.com/codeasier/gitcode-cli/pull/42), [#43](https://github.com/codeasier/gitcode-cli/pull/43), [#51](https://github.com/codeasier/gitcode-cli/pull/51))
- 修复 issue 创建、查看、编辑与状态切换相关边界问题，并移除不受支持的 issue 删除功能，避免误导性入口 ([#37](https://github.com/codeasier/gitcode-cli/pull/37), [#38](https://github.com/codeasier/gitcode-cli/pull/38), [#39](https://github.com/codeasier/gitcode-cli/pull/39), [#46](https://github.com/codeasier/gitcode-cli/pull/46), [#50](https://github.com/codeasier/gitcode-cli/pull/50), [#63](https://github.com/codeasier/gitcode-cli/pull/63))
- 修复 `pr create`、`pr close`、`pr merge` 与 rebase merge 错误处理等边界行为，减少非常规输入下的失败方式 ([#45](https://github.com/codeasier/gitcode-cli/pull/45), [#48](https://github.com/codeasier/gitcode-cli/pull/48))

### Changed

- 引入 gh-to-gitcode 适配层并扩展兼容性测试基线，为后续命令语义对齐和回归验证打下基础 ([#59](https://github.com/codeasier/gitcode-cli/pull/59), [#67](https://github.com/codeasier/gitcode-cli/pull/67), [#72](https://github.com/codeasier/gitcode-cli/pull/72))
- 发布流程改为在 PyPI 发布成功后自动创建 GitHub Release，减少手工发版步骤 ([#78](https://github.com/codeasier/gitcode-cli/pull/78))

## [0.1.2a0] - 2026-04-29

### Added

- `auth` 命令组新增 `logout`/`status`/`token` 子命令 ([#10](https://github.com/codeasier/gitcode-cli/issues/10))
- `issue create --label` 改为可重复参数（`multiple=True`） ([#10](https://github.com/codeasier/gitcode-cli/issues/10))
- `issue close` 新增 `--comment` 和 `--reason` 选项 ([#10](https://github.com/codeasier/gitcode-cli/issues/10))
- `issue edit` 新增 `--body-file`/`--milestone`/`--remove-milestone` 选项 ([#10](https://github.com/codeasier/gitcode-cli/issues/10))
- `pr view` 新增 `--comments` 标志 ([#10](https://github.com/codeasier/gitcode-cli/issues/10))
- `pr comment` 新增 `--body-file`/`--editor`/`--web` 选项 ([#10](https://github.com/codeasier/gitcode-cli/issues/10))
- `pr merge` 新增 `--delete-branch` 选项 ([#10](https://github.com/codeasier/gitcode-cli/issues/10))
- `pr edit` 新增 `--body-file`/`--milestone`/`--remove-milestone` 选项 ([#10](https://github.com/codeasier/gitcode-cli/issues/10))
- `PullRequestService` 新增 `list_comments()` 方法 ([#10](https://github.com/codeasier/gitcode-cli/issues/10))

### Fixed

- 修复 API 响应缺少 `number` 字段时 `pr close`/`issue close` 崩溃的问题 ([#12](https://github.com/codeasier/gitcode-cli/issues/12), [#15](https://github.com/codeasier/gitcode-cli/pull/15))
- 修复 `pr create` 响应缺少 `html_url` 字段时崩溃的问题 ([#13](https://github.com/codeasier/gitcode-cli/issues/13), [#18](https://github.com/codeasier/gitcode-cli/pull/18))
- 修复 Windows GBK 代码页下 Unicode 输出崩溃的问题，新增 `safe_echo()` 工具函数和 `_configure_stdout_encoding()` 自动配置 ([#14](https://github.com/codeasier/gitcode-cli/issues/14), [#16](https://github.com/codeasier/gitcode-cli/pull/16))

### Changed

- `safe_number()` 改用显式键存在性检查，避免 falsy 值陷阱（如 `number=0`）

## [0.1.0] - 2025-04-28

### Added

- Add `gitcode` as an alternative console script entry point to resolve PowerShell `gc` alias conflict with `Get-Content` ([#1](https://github.com/codeasier/gitcode-cli/issues/1))
- Add "Windows PowerShell Users" troubleshooting section in README
