# Changelog

本项目遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/) 和
[Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/) 格式。

## [Unreleased]

## [0.1.0] - 2026-12-15 · 首次发布

### 新增

- **导出**：按账号（`user_id`）导出 WorkBuddy 数据到迁移包目录，含
  会话正文、空间/工作空间、自动化、身份文件、账号记忆、技能、设置/MCP、任务/计划、产物与附件。
  - 导出前对 `workbuddy.db` 快照（连 `-wal`/`-shm`），避免运行中锁库。
  - 自动统计并提示缺失正文的会话（已归档/未落盘）。
- **导入**：把迁移包导入目标账号；`user_id` 自动改写为目标账号，冲突策略默认
  「合并 + 以导入为准」（`--merge-mode source`），可选 `target` / `merge`。
  - 同名技能默认覆盖（`--keep-skills` 可保留目标端）；`settings.json` 按同名键递归合并、
  `mcp.json` 按服务名合并；身份文件与记忆默认导入覆盖。
  - 导入前自动备份数据库与关键配置到 `<数据目录>/_migrate-backup/<时间戳>/`，
  并写 `import-report-<时间戳>.json`。
  - `--dry-run` 先看清单不落盘；`--rewrite-home` 换机时改写会话 cwd。
- **图形界面**：`wb_migrate_gui.py`（tkinter），导出/导入两个标签页，目录选择、
  账号下拉（显示类型·会话数·最近活跃·最近会话标题·id 尾部）、进度与日志。
  - 可用 `build_exe.bat` 打包为单文件 exe；exe 也支持 `export`/`import`/`convert` 命令行。
- **可选路线**：`convert_to_claude_source.py` 把迁移包转成 Claude Code 数据源，
  走 WorkBuddy 原生「设置 → 数据导入」界面。
- **安全保护**：目标账号若为当前登录账号、或与迁移包源账号相同，默认阻止
  （GUI 二次确认，命令行需显式 `--force-same-account`）。

### 已知限制

- 设备级数据不迁移：登录态（`auth/`、`credentials/`）、插件本体缓存、MCP/连接器授权令牌、
  云端同步数据；导入后需在目标账号重新登录并重新授权。
- 本地不保存账号昵称（加密），账号只能用会话特征辨认。

### 环境

- Python 3.9+，仅标准库（Windows 图形界面需 tkinter）。
- 打包 exe 需 PyInstaller（`build_exe.bat` 会提示安装）。
