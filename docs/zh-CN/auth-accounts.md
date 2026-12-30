# 本地 GitCode 多账号

直接调用 `auth` 子命令可传 `-h/--hostname gitcode.com`，帮助用 `--help`。登录时 `--git-protocol https|ssh` 设置克隆和新增远端的协议。`--skip-ssh-key`、`--insecure-storage` 明示默认行为：登录不上传密钥，凭据以明文保存。status/token 的 `--no-refresh` 和 logout 的 `--no-revoke` 同样明示默认行为。若已保存两个账号且有生效账号，`gc auth switch` 切换到另一个。

`gc auth setup-git` 修改 **Git 全局配置**，仅对 `https://gitcode.com` 覆盖原有凭据助手。Git 使用时读取 `GC_TOKEN` 或生效的本地凭据，未命名令牌需查询身份。Git 配置不写入令牌。`--force` 允许登录前配置，须带 `--hostname`。修改前先检查现有助手。

默认的 `gc auth login` 保留旧版单 token 离线登录。需要切换 gitcode.com 账号时：

```console
gc auth login --account
gc auth login --account
gc auth status
gc auth switch --user alice
gc auth status --active --json hosts
gc auth logout --user bob
```

如需显式指定主机，使用 `gc auth login --hostname gitcode.com`（或 `-h gitcode.com`）。仅接受该裸主机名，不区分英文大小写；API 地址、存储方式和 PAT 登录流程不变。查看登录帮助请用 `gc auth login --help`。

两次登录分别在隐藏输入框输入各自账号的个人访问令牌。脚本可通过 `--with-token` 从标准输入读取，不要把令牌写在命令行、示例文件或日志里。具名登录使用本次输入的令牌访问 `GET /user`，仅采用响应中的 login；核验失败不保存。再次登录同名账号只替换该账号的本地令牌。

- 全局 `--token` 优先于 `GC_TOKEN`，二者都优先于本地选中的账号。临时覆盖不自动落盘；登录只保存明确输入的值。有覆盖时，status 只报告实际生效的凭据；如需 switch、logout 或 `auth token --user`，请先取消覆盖。
- 文本 status 仅显示本地状态，不显示令牌或前缀，不代表远端核验通过。JSON 按列出的账号核验，核验失败记录在结果中（退出码 0），不输出原始接口错误。`--active` 仅查看生效账号。只有显式调用 `auth token` 才输出凭据；`--user LOGIN` 要求已保存的精确账号名，请勿在日志中使用。
- logout 只移除本地凭据，不撤销服务端 PAT。删除生效账号后，即使仅剩一个账号也不自动切换，需再次执行 switch。切换与登出不访问网络。
- 旧版单 token 配置可直接读取。首次具名登录会保留原 token 为 `@legacy`：`auth switch --legacy` 可显式切回，`auth logout --user @legacy` 可移除。普通 login 只替换这个未命名槽位并选中它；不要用旧版客户端对多账号配置执行登录或登出。
- 凭据仍以本地私有文件存储，不使用系统钥匙串。更新以原子替换方式写入（POSIX 目录 0700、文件 0600；Windows 使用用户目录 ACL）。并发写入会被拒绝；进程被强制终止后，只有确认没有其他认证写入任务时，才移除空的 `~/.config/gc/.auth-update.lock` 目录。

**浏览器辅助登录：**`gc auth login --web` 打开 GitCode 令牌页面。创建 PAT 后，在 CLI 隐藏输入框粘贴。CLI 核验登录名后保存并选中具名账号。`--web` 与 `--with-token` 互斥。

**手动替换：**先取消 `GC_TOKEN`，不传全局 `--token`，再运行 `gc auth refresh`。命令打开 PAT 页面，只接受当前已保存账号的同名新令牌。未命名账号需先用旧令牌查明身份。账号不同或保存期间凭据被并发修改时停止替换。权限范围和有效期在 GitCode 管理；旧令牌不会自动撤销，确认新令牌可用后再单独撤销旧令牌。

**OAuth 可用性：**GitCode [支持免密钥的 PKCE（S256）](https://docs.gitcode.com/docs/apis/oauth/)。专用应用实测完成前，所有平台均未开放原生 OAuth 登录。原 `--web` 用户继续粘贴 PAT；SSH、容器和无浏览器环境可用 `--with-token` 从标准输入读取 PAT。两个入口均不使用 GitHub 设备码流程或 [MCP 服务端](../gitcode/oauth.md)。

开放前需在浏览器和 CLI 所在的同一台机器上验证 `http://127.0.0.1:<port>/callback` 注册及端口匹配规则。现有受保护存储后端仅面向 Windows。需实测免密钥换码、Bearer `GET /user`、最小权限和增减权限、过期时间、续期轮换及 CLI 和代理登录，只记录脱敏结论。离线实现仅允许 `auth status --json hosts` 用 OAuth 访问 API；Git HTTPS 和令牌输出仍仅支持 PAT。
