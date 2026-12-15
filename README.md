# WorkBuddy 账号数据迁移工具

把 A 账号的 WorkBuddy 数据（会话、空间、自动化、身份文件、记忆、技能、设置、MCP、任务与产物）
整体搬迁到另一台机器或另一个账号。

WorkBuddy 自带的「设置 → 数据导入」只支持 ChatGPT / Cursor / Claude Code / Claude Cowork，
不识别 WorkBuddy 自己的数据；自带的「电脑数据迁移」需要应用内的 Host 环境，无法离线直接调用。
所以这里用三个脚本直接操作数据目录与 SQLite。

---

## 方式一：直接下载 / 双击 exe（推荐）

到 [Releases](https://github.com/WangChengJin666/workbuddy-account-exporter/releases) 页面
下载附件 **`WorkBuddy-account-migrator-v0.1.0.exe`**（无需安装 Python），
或自行运行 `build_exe.bat` 后取 `dist/` 下的 exe。双击运行，出现窗口后：

**导出**
1. 「WorkBuddy 数据目录」会自动填好（也可点「浏览…」改指某个数据目录）；
2. 「要导出的账号」下拉框里选要导出的账号（默认最近活跃的那个）。下拉框显示的是
   可辨认的标签：`个人/历史账号 · 391 个会话（207 个未归档）· 最近 12-15 11:36 ·
   「最近会话标题」 [id …8ff566]`——本地不保存账号昵称（已加密），所以用会話数、
   最近活跃时间、最近会話标题和 id 尾部来帮你认；
3. 「导出到目录」选一个存放位置（默认 `桌面\WorkBuddy迁移`，可改）；
4. 点 **开始导出**。下方日志会滚动显示进度，完成后弹出迁移包的路径。

**导入**
1. 先退出 WorkBuddy；
2. 在「导入」页选好「迁移包目录」（会自动显示包里的源账号、会话数、体积）；
3. 「目标数据目录」默认是当前数据目录，一般不用改；
4. 「目标账号」选**另一个**账号（**不要选当前正在用的账号**，有保护见下）；
5. 冲突策略保持默认「合并，冲突时以导入内容为准」即可；
6. 想先看效果就勾「仅预览（dry-run）」；确定后点 **开始导入**，完成后重启 WorkBuddy。

> ⚠️ 安全保护：如果「目标账号」就是**当前登录账号**，或与迁移包源账号相同，
> 程序会先弹确认框（默认按钮为「否」），避免误把数据合并回你正在用的账号。
> 命令行 `import_account.py` 同样默认阻止，确实要合并回原账号时需显式加
> `--force-same-account`。

**命令行模式**：exe 也支持不带界面地直接跑，适合脚本化：

```bat
WorkBuddy账号迁移工具.exe export --out D:\wb-transfer
WorkBuddy账号迁移工具.exe import --package D:\wb-transfer\wb-migrate-xxx --user-id 目标uid
WorkBuddy账号迁移工具.exe convert --package D:\wb-transfer\wb-migrate-xxx --claude-root C:\wb-transfer\claude-source
```

重新打包（改了脚本后）：双击 `build_exe.bat` 即可，产物在 `dist\`。

---

## 目录

| 文件 | 作用 |
| --- | --- |
| `common.py` | 公共工具：数据目录探测、JSON 读写、cwd → projects 目录名编码等 |
| `export_account.py` | 导出 A 账号 → 迁移包目录 |
| `import_account.py` | 把迁移包导入目标账号（合并 + 冲突以导入为准） |
| `convert_to_claude_source.py` | 可选：转成 Claude Code 数据源，走原生「数据导入」界面 |
| `wb_migrate_gui.py` | 图形界面入口（tkinter），打包成 exe 的入口文件 |
| `build_exe.bat` | 一键用 PyInstaller 打包 exe |
| `dist/WorkBuddy账号迁移工具.exe` | 本地打包产物（build_exe.bat 生成；Release 附件名为 `WorkBuddy-account-migrator-v0.1.0.exe`） |

Python 3.9+，无第三方依赖。

---

## 一、导出（在 A 账号所在机器上）

```bat
python export_account.py --out E:\wb-transfer
```

会生成 `E:\wb-transfer\wb-migrate-<uid前8位>-<时间戳>\`，典型结构：

```
wb-migrate-xxxxxxxx-20261215-105556/
  manifest.json          迁移包清单（账号、计数、大小、迁移范围）
  db/account.json        按 user_id 过滤后的数据库记录
  sessions/<sid>/        会话正文 jsonl + 工具结果 + meta/acp/rollback 附加文件
  user/                  身份文件、user-<uid>-personal、storage 头像等
  memory/                账号记忆 md
  config/                settings.json、mcp.json、models.json、appearance-resources
  reference/skills/      技能（23 个左右）
  tasks/ plans/          任务清单与计划
  artifacts/             artifact / changes 索引
  attachments/           剪贴板图片、blobs 等
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--user-id` | 指定要导出的账号，默认取最近活跃会话的 user_id |
| `--config-dir` | 数据目录，默认 `~/.workbuddy`（本机是指向真实目录的软链，脚本会 resolve） |
| `--no-tasks` | 不导出任务与计划 |
| `--no-artifacts` | 不导出产物索引 |
| `--no-reference` | 不导出技能等参考资源 |

导出前会对 `workbuddy.db` 做快照复制（连 `-wal`/`-shm` 一起），避免运行中锁库。

---

## 二、导入（在目标账号上）

**先退出 WorkBuddy**，否则数据库被占用、界面不刷新。

```bat
:: 1) 先看一遍会写什么，不落盘
python import_account.py --package E:\wb-transfer\wb-migrate-xxxxxxxx-20261215-105556 --dry-run

:: 2) 正式导入
python import_account.py --package E:\wb-transfer\wb-migrate-xxxxxxxx-20261215-105556
```

导入完成后重启 WorkBuddy 生效。

### 冲突策略（默认：合并 + 以导入为准）

目标端已有同名目录/文件时**合并**，同名冲突**以导入内容为准**：

| 内容 | 默认行为 |
| --- | --- |
| 会话 / 空间 / 自动化 | `user_id` 改写为目标账号；同 id 时更新记录，保留会话 id 与 cwd |
| 会话正文 | 按 cwd 写入 `projects/<slug>/<sid>.jsonl`；同名覆盖先备份 |
| 技能 | 同名**覆盖**（原目录先备份）；目标端独有技能保留 |
| `settings.json` | 按同名键**递归合并**；同名插件/配置以导入为准，目标端独有键保留 |
| `mcp.json` | 按**服务名**合并；同名服务以导入为准，目标端独有服务保留 |
| `SOUL/IDENTITY/USER` | 导入覆盖（原件备份） |
| 账号记忆 | 导入覆盖（原件备份） |
| 任务 / 计划 / 产物 | 按 sid / 文件 id / 文件名前缀匹配写入 |

反向策略：`--merge-mode target` 保留目标端、只补空缺；`--merge-mode merge` 用于记忆等文本追加。

其他参数：

| 参数 | 说明 |
| --- | --- |
| `--user-id` | 目标账号，默认自动探测当前登录账号 |
| `--rewrite-home` | 换机时改写会话 cwd，如 `--rewrite-home C:\Users\新用户`（仅换机且主目录变了才需要） |
| `--keep-skills` | 同名技能保留目标端，不覆盖 |
| `--remove-bootstrap` / `--keep-bootstrap` | 导入后是否删除 BOOTSTRAP.md |
| `--only db,sessions,user,settings,skills,misc` | 只导入指定模块 |

### 备份与报告

- 备份目录：`<数据目录>/_migrate-backup/<时间戳>/`，含 `workbuddy.db` 与所有被覆盖的配置文件、
  身份文件、记忆、技能目录。
- 导入报告：`<数据目录>/_migrate-backup/import-report-<时间戳>.json`，记录新增/更新/跳过明细。

**出问题就还原**：把备份目录里的文件复制回数据目录同名位置即可。

---

## 三、不做迁移的内容（设备级）

这些和本机/本设备绑定，必须在目标账号重新登录或授权：

- 登录态：`auth/`、`credentials/`、keyblob、usage 日志
- 插件本体缓存：`plugins/`（`installed_plugins.json` 里只是记录，重启后会按需重装）
- MCP / 连接器的授权令牌 → 导入后到连接器面板重新「信任 / 授权」
- 云端同步数据（对话历史、云端技能）

会话里的**工具调用中间过程、图片附件**只保留迁移包中已导出的部分；缺失的 28 个会话是原会话
本身没有正文文件（已归档/未落盘），属于正常情况，导出报告会列出数量。

---

## 四、可选路线：走原生「数据导入」界面

如果只想搬会话、不想直接动数据库：

```bat
python convert_to_claude_source.py --package E:\wb-transfer\wb-migrate-xxxx --claude-root C:\wb-transfer\claude-source
```

然后在目标账号：**设置 → 数据导入 → 从 Claude Code 导入**（若该功能未开放，说明本版本没有
`DataImport` 特性开关）。转换只保留「用户提问 + 助手最终回复」，会自动剔除 `<user_info>`、
`<identity_context>` 等注入上下文。导入完可删掉临时目录。

---

## 五、安全保护（防止误伤当前账号）

- 导入时如果目标账号是**当前登录账号**或**与迁移包源账号相同**，默认阻止/二次确认。
- 导入前自动备份数据库与配置文件到 `<数据目录>/_migrate-backup/<时间戳>/`，不动真实数据就不产生备份。
- 建议验证流程：**导出**（只读，安全）→ 把迁移包复制到**另一台机器或另一份数据目录**再**导入**；
  不要在本机当前账号上直接导入。
- 命令行 `--dry-run` 可以先看清单不落盘。

## 六、注意事项

- 导入前**务必退出 WorkBuddy**。
- 首次在目标账号执行不要带 `--dry-run` 以外的参数乱试；先 dry-run 看清单。
- 同一台机器上两个账号互相导入时，`sessions` 表按 id 更新，表现是「A 的会话数减少、目标账号增加」，
  这是预期行为（同一份会话只会属于一个账号）。
- `projects` 目录名编码与客户端一致：盘符小写、`:` 和 `\` 都换成 `-`，
  如 `C:\Users\someuser\WorkBuddy\x` → `c-Users-someuser-WorkBuddy-x`。
