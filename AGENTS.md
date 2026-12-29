# AGENTS.md · AI 智能体协作与维护规范

欢迎接手维护 **PersonalBrain**。无论你是 Claude Code、Codex、WorkBuddy 还是 DeepSeek Harness，在阅读、分析或修改本仓库前请遵守以下铁律：

1. **先读架构文档**：动手修改前请先阅读 [`PersonalBrain/ARCHITECTURE.md`](PersonalBrain/ARCHITECTURE.md) 与 [`README.md`](README.md)，理解双层 Scope（`global` + `<project>`）、二阶段版本演化与双仓库分离设计，切勿推倒重来。
2. **严禁硬编码本机路径或泄露隐私**：
   - 任何提交进本仓库（功能包仓库）的代码、脚本或文档中**不得出现任何开发者个人家目录路径**（如 `/Users/<name>`）、API Key、Token 或真实记忆内容。
   - 提交或打包前可执行 `./PersonalBrain/pack-share.sh` 自动触发隐私路径扫描门禁。
3. **坚守数据安全不变量**：
   - 凭据脱敏 `brain.clean()` 必须在任何落盘、向量化或外部请求之前执行；`[private]` 前缀对话整轮不记录。
   - 自然衰减（`decay`）与软归档（`forget` / `memory_archive`）**绝不能删除 JSONL 原文**（仅用户显式确认的 `purge --yes` 物理擦除命令例外）。
   - 多端同步只能通过 `events-*.jsonl` 与 `oplog-*.jsonl` 幂等分片进行，**严禁直接同步 SQLite `.db/.wal` 文件**。
4. **不覆盖用户全局配置**：客户端挂载脚本（`install.sh`）对 `~/.workbuddy-ai/mcp.json`、`~/.dsh/profiles/desktop/cordis.patch.yml` 等文件只能做备份后的增量合并，不得抹除用户原有配置。
5. **五套回归测试全绿门禁**：修改任何 Python 或脚本逻辑后，必须完整运行 `PersonalBrain/ARCHITECTURE.md` 第 6 节列出的 5 套隔离测试（`check.py`、`check_p5.py`、`check_p6.py`、`check_p5_2.py`、`check_p7.py`）且全部 `PASS` 后方可提交。
