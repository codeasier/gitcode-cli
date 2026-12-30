# 尚无已验证契约的写入选项

以下两个选项仍在发出请求前拒绝，即使同时提供其他写入选项：

- `gc issue close --reason ...`：[官方 Issue 更新 body](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-issues-number/) 未列出关闭原因字段，发送 `state_reason` 不代表平台会保存它。
- `gc pr edit --remove-milestone`：[官方 PR 更新 body](https://docs.gitcode.com/docs/apis/patch-api-v-5-repos-owner-repo-pulls-number/) 只有整数 `milestone_number`，没有已验证的清空约定；不猜测 `0`、`null` 或空字符串。

命令层和直接调用的 adapter 均在请求前拒绝。与评论、重复 Issue 提示、标题、标签、人员或其他里程碑选项组合也不会执行部分修改。选项仍显示在帮助中，兼容注册表标注为当前不支持。

省略 `--reason` 可正常关闭且不记录原因。`--duplicate-of` 先发评论，随后关闭失败时评论可能保留。省略 `--remove-milestone` 可修改其他 PR 字段；仍支持按正整数编号或标题设置里程碑并回读核验。`issue edit --remove-milestone` 仅用于 Issue。

## 附件与看板关联

创建 Issue 或 PR 时用 `--project TITLE`，编辑时用 `--add-project TITLE` 和 `--remove-project TITLE`。上传前先在仓库所属组织中解析所有看板标题。每个精确标题只传一次，已关闭与打开的可见看板同名也会产生歧义。完成 Issue 或 PR 写入后再更新关联，先添加后移除。失败即停止后续操作，不回滚。

可重复传 `--attach FILE`，最多 **10 个非空普通文件，单个不超过 20 MiB，合计不超过 50 MiB**，拒绝符号链接。先核对文件内容和仓库可见性。CLI 先为整批文件制作快照，依次上传并追加经核验的 Markdown 链接。编辑时默认追加到现有正文，显式提供新正文则追加到新内容。后续上传或写入失败时，已上传文件可能保留。

- Issue：支持创建、编辑单个 Issue 和评论。创建时附件与 `--recover`、`--template` 互斥。`comment --edit-last` 可以在原评论后追加链接。网页提交和删除评论不支持上传。
- PR：上传或变更看板时，创建须指定 `-R OWNER/REPO`，已有 PR 须明确提供 PR URL 或编号加 `-R`。创建时上述选项与 `--web`、`--dry-run` 互斥。评论上传仅支持新建普通评论；评审上传须用 `--comment`，且不能传 `--force`。

重试前先核对附件、Issue 或 PR 及其看板关联。[创建分支、关联与 SSH 推送](gh-compatibility.md#命令指南)失败后也可能保留远端变更。使用合成凭据的离线检查不等同于线上验收。
