# 组织与仓库讨论

`gc org list`（别名 `ls`）每行输出一个当前认证用户所属组织的登录名，无需进入仓库目录。默认最多 30 个，可用 `-L` 调整。

```sh
gc org list -L 50
gc discussion ls -R OWNER/REPO --search "构建" --state open --json number,title
gc discussion view 8 -R OWNER/REPO --comments --limit 10
gc discussion view 8 -R OWNER/REPO --comments --json comments
gc discussion replies 8 COMMENT_ID -R OWNER/REPO --page 1 --per-page 20 --json id,author,body
gc discussion create -R OWNER/REPO -c General -t "版本计划" -F roadmap.md
gc discussion edit 8 -R OWNER/REPO -c General -t "更新版本计划" -F roadmap.md
gc discussion comment 8 -R OWNER/REPO -b "计划在哪个版本交付？"
```

只操作仓库讨论，使用正整数讨论编号或 GitCode 讨论 URL；按编号操作时在根命令或子命令传入 `-R`，或使用当前 GitCode 仓库。创建须给出实际分类名称、标题和正文（`-b` 传文本，`-F` 读文件，`-F -` 读标准输入）。修改只提交明确提供的字段，并核对返回值。`comment` 默认新增顶层评论；用 `--comment-id ID` 或以 `#discussioncomment-ID` 结尾的 URL 选择经核实的顶层评论，可回复、替换正文（`--edit`）或删除（`--delete`，`--yes` 跳过确认）。写操作只发送一次；如果结果不确定，应先查看服务端状态。

列表默认仅显示未关闭的讨论，按最后更新时间倒序。GitCode 不支持服务端按更新时间排序，gc 会取完所有页再排序和截取；如只关心创建时间，可用 `--sort created` 按匹配数量提前停止。分页响应异常、重复或达到 100 页仍无法确定结果完整时，会报错而不是显示不完整的排序结果。作者登录名和分类名称精确匹配；`view --comments` 只显示顶层评论，默认最新在前。

用 `view --comments --json comments` 获取顶层评论 ID。`discussion replies NUMBER COMMENT_ID` 会先在指定仓库、指定讨论的顶层评论列表中按 ID 精确匹配父评论，按创建时间升序最多读取 10 页、每页 100 条。如果找不到父评论、父评论已隐藏或删除，或在上限内无法确认，命令以非零状态退出，不请求回复，也不切换讨论、仓库或账号。

验证后只读取一页回复，保留服务端顺序。`--page`（从 1 开始）与 `--per-page`（默认 20，范围 1–100）**只控制回复分页**。已确认父评论但所选回复页为空时，JSON 输出为 `[]`。官方回复行不回显父评论 ID；两次读取不构成固定快照。JSON 字段为 `id`、`author`（登录名）、`body`（Markdown）、`createdAt`、`hidden`、`deleted`；隐藏或已删除的回复显示状态；选中的作者和正文字段为 `null`。JSON 转义控制字符及非 ASCII 字符，解码后仍是原始 Markdown。

`list` 可按 `--answered` 和重复的 `--label`（全部匹配）筛选。`--after` 在过滤排序后的列表中使用讨论编号，在 `view --comments` 中使用顶层评论 ID。`list --web` 打开未筛选的列表，`view --web` 打开具体讨论。`--json` 可配合 `--jq` 或 `--template`。仍不支持标签写入、GraphQL 或 gh 代理转发。参见[英文说明和官方 API 文档链接](../en/community-commands.md)。

`gc project list --owner acme` 列出打开的组织看板，带 `--closed` 包含已关闭看板。`view`、`item-list` 和 `close`（`--undo` 重新打开）使用看板编号 `iid`。`field-list` 从可见条目提取 `name:NAME`，省略空列。`item-add` 关联同组织的 Issue 或 PR；`item-delete` 只解除关联。

## 列出组织看板

`gc org dashboards --org acme` 每行显示看板编号（iid）和名称。可单独指定页码和输出字段：

```sh
gc org dashboards --org acme --page 2 --per-page 20 --json id,iid,name,status,visibility
```

必须明确传入单段组织路径（首字符为 ASCII 字母或数字，其后可含字母、数字、点、下划线和连字符，最多 255 个字符），不接受网址、多级路径、仓库或 `-R`。命令只读取指定的一页（页码 1–10000，每页 1–100 条，默认 20 条），不返回全量或统计值。状态只接受 0（开启）或 1（关闭），可见性只接受 1（公开）或 2（私密）。组织是请求的范围，接口不会在每条看板记录中返回所属组织，CLI 无法独立验证每条记录的归属。不推测权限，不读取条目或执行写入。失败不输出部分结果。此为 GitCode 原生命令，不转发或等同于 `gh project`。

[GitCode 接口定义](https://docs.gitcode.com/docs/apis/get-api-v-5-org-owner-kanban-list/)；[AtomGit 244](https://atomgit-api-doc.atomgit.com/16.dashboard/244.get_the_list_of_organization_kanbans.html) 允许匿名访问或使用用户令牌，未列出必需的 OAuth scope。匿名请求明确传入 `visibility=1`，如果出现非公开或无法识别的看板，则拒绝整页。若已配置令牌，只通过 [GitCode Bearer 请求头](https://docs.gitcode.com/en/docs/guide/)发送；服务端允许时才可看到私密看板。不因失败改用其他鉴权方式，不跟随重定向或自动重试。匿名和认证访问仅按文档用模拟响应验证，未对真实 GitCode 组织做验证。

## 仓库标签按名称排序

`gc label list -R OWNER/REPO --sort name --order desc --limit 5 --json name` 仅读取仓库任务标签。
排序按 Unicode 码点区分大小写，不使用语言环境、也不做名称归一化；默认升序。
此模式核对所有编号页后才应用 `--limit`：每页最多 100 条、最多 10 个数据页（共 1,000 条），短页后也继续探测，直到空页。重复、分页矛盾、超限或远端错误时不输出部分结果。跨页读取不是原子快照。排序时同时指定全局和子命令 `-R` 时，两者必须指向同一仓库。
未指定排序时保留原有行为；排序不能与 `--search` 同用，不能单独使用 `--order`。接口未提供创建时间，不支持 `--sort created`，也不通过 gh 代理分派。
