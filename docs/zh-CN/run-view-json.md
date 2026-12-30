# 读取一次工作流运行的元数据

`gc run view RUN -R OWNER/REPO --json workflowName,attempt,headSha,status` 只输出一个 JSON 对象。可任选字段，输出顺序与选择顺序一致：

| 字段 | 类型 | [GitCode v8 运行详情](https://docs.gitcode.com/docs/apis/get-api-v-8-repos-owner-repo-actions-runs-run-id/)字段 |
| --- | --- | --- |
| `attempt` | 整数 | 原样使用 `attempt`（包括 0） |
| `headSha` | 字符串 | `head_sha`，完整提交 SHA |
| `workflowName` | 字符串 | `workflow_name`，不是运行标题或 YAML 文件名 |
| `status` | 字符串 | GitCode 原生运行状态，不等同于 GitHub `conclusion` |
| `databaseId`、`workflowDatabaseId` | 字符串 | 运行与工作流 ID |
| `number`、`startedAt` | 整数、字符串 | 运行序号、UTC 开始时间 |
| `event`、`headBranch`、`displayTitle`、`name` | 字符串 | 事件、分支、标题、工作流名称 |
| `conclusion`、`createdAt`、`updatedAt`、`url` | null | 无已核实映射 |
| `jobs` | 数组或 null | 详情内嵌作业与步骤快照，最多 100 个作业和 100 个步骤。超过限制请用 `--with-steps` 分页。 |

只读取一次当前运行详情，在同一份响应中检查运行 ID、完整 SHA 和 attempt。如须核对已知值，添加 `--attempt N --commit FULL_SHA`。身份不完整、与指定值不符或无法提供选中的工作流名称时，命令非零退出，标准输出为空。不会另外查询作业、工作流定义或日志。

字段名与 [gh run view](https://cli.github.com/manual/gh_run_view) 对应，但不支持历史 attempt 查询、其他 gh 输出字段或 gh 代理转发。原有作业、步骤和日志模式不变；这些模式的分页、排序选项不能与本次元数据选择合用。

`--json` 可配合 `--jq` 或 `--template`。可选元数据可能为 null；选中 `status` 但字段缺失或无效时，命令报错，不输出 JSON。读取成功默认退出 0。加 `--exit-status` 时，`FAILED`/`CANCELED` 退出 1，`IGNORED` 退出 3，运行中仍退出 0。退出 0 不能单独证明 CI 通过。
