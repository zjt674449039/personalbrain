# PersonalBrain · 跨客户端本地个人长期记忆系统

PersonalBrain 是一个**独立于具体大模型和客户端**的本地优先（Local-First）个人长期记忆引擎。它让 **Claude Code、Codex、WorkBuddy、DeepSeek Harness**（及任意支持 MCP / CLI / Hooks 的智能体）共享同一套个人长期记忆，同时支持同一个人跨多台电脑无冲突同步，以及多人各自物理隔离使用。

---

## 核心设计原则（9 条红线）

1. **原始对话永久保留，敏感凭据前置脱敏**：私钥、`sk-*`、`ghp_*`、Bearer Token、密码字段在落盘前自动脱敏；以 `[private]` 开头的对话轮次整轮不记录。
2. **实时写入与后台深度整理分离**：前台钩子毫秒级写入 SQLite WAL + 追加式 JSONL；后台 `worker` 守护进程异步完成提炼、归类与**主题聚类（`cluster`）**。
3. **分层召回（压缩记忆优先，按需下钻原文）**：日常提问优先返回高信噪比的压缩记忆卡；询问“原话/逐字”或证据不足时自动回溯原始记录。
4. **保留“当时为什么这么想”（Why-Recall）**：提炼时专门提取决策背后的痛点、假设与权衡依据（`rationale`）；询问“为什么这么定 / 之前怎么想的”时，自动联查**历史被取代版本演进链（`history`）+ 当时那一轮原始对话**。
5. **时间衰减、强化、置顶与无损软遗忘**：召回命中自动强化权重；自然遗忘（60/180 天低权零命中自动归档）与手动软归档（`forget`）**绝不删除 JSONL 原文**；新事实取代旧事实时保留 `v1 → v2` 历史链，并内置否定词/数值反转防误判保护。
6. **全局层 + 项目层双层隔离**：跨项目个人偏好/编码规范自动路由至 `global` 层全工作区共享；具体项目的端口、选型与待办严格隔离在各自 `<project_scope>` 层，绝不串库。
7. **功能包与记忆实例双仓分离**：引擎代码仓库可公开分享；个人记忆数据仅保存在本机系统目录，可通过**个人私有 Git 仓库**对脱敏 JSONL + `oplog` 分片做多机幂等同步，且分片**默认端到端加密（AES-256-GCM，密钥只存本机 `sync.key` / `PB_SYNC_KEY`，不进入任何仓库）**（严禁直接同步 SQLite 二进制）。
8. **记忆独立于模型，索引随时可重建**：底层真相源仅为 JSONL 与 SQLite 表；FTS5 全文索引与 OpenViking 向量索引均为可丢弃派生视图，支持一键 `rebuild` / `sync` 重建，同时支持本地原生模型与可选云端大模型混合整理。
9. **不擅自上传个人对话**：默认 100% 本机回环运行（`127.0.0.1`），无云端遥测。

---

## 双仓库隔离模型（功能包 vs 记忆实例）

```text
[ 仓库 1：功能包仓库 (Public / 共享) ]  —— 纯代码与安装器，不含任何个人数据与密钥
         │
         ├── 下载安装 ──▶ 你的主力 Mac  ◀──┐
         ├── 下载安装 ──▶ 你的副机 Mac  ◀──┼── 双向 git-sync ──▶ [ 仓库 2A：你的记忆实例 (Private) ]
         │
         └── 下载安装 ──▶ 家人 / 同事电脑 ─────────────────────▶ [ 仓库 2B：他的独立记忆实例 (本地/私库) ]
```

---

## 一键安装指南（macOS，推荐 Apple Silicon）

> 环境前提：macOS 13+，已安装 `git` 与 `Python 3.11+`（若无 Python 3.11+ 可先执行 `brew install python@3.13`）。

### 方式 A：全新独立安装（给自己首次装，或发给家人 / 同事）

自动创建本地独立虚拟环境、拉取原生 ARM64 Ollama 与 `bge-m3` / `qwen2.5:3b` 模型、生成全新的本地密钥与空白记忆库，并自动接入本机已安装的客户端：

```bash
git clone https://github.com/zjt674449039/personalbrain.git ~/PersonalBrain-Kit
~/PersonalBrain-Kit/PersonalBrain/install.sh
```

### 方式 B：你自己的其他 Mac 安装（自动绑定你的私有记忆实例库）

提前在 GitHub 创建一个你个人的 **Private（私有）** 仓库存放记忆分片，在新电脑安装时传入 `--sync-repo`：

```bash
git clone https://github.com/zjt674449039/personalbrain.git ~/PersonalBrain-Kit
~/PersonalBrain-Kit/PersonalBrain/install.sh --sync-repo https://github.com/<你的账号>/<你的私有记忆库>.git
```

### 方式 C：内网 / 无外网 Mac（离线包安装）

在能联网的 Mac（已装好 PersonalBrain）上制作离线包，把整个目录拷到内网机器后离线安装：

```bash
# 联网机：生成离线包（代码 zip + Python wheels + Ollama 运行时 + 本地模型，约 4~5 GB）
~/PersonalBrain-Kit/PersonalBrain/pack-offline.sh ~/Desktop/PersonalBrain-Offline

# 内网机：解压代码包并离线安装（全程不访问外网）
unzip ~/PersonalBrain-Offline/PersonalBrain-Share.zip -d ~/PersonalBrain-Kit
bash ~/PersonalBrain-Kit/PersonalBrain/install.sh --offline-bundle ~/PersonalBrain-Offline
```

前提：内网机为 Apple Silicon、有 Python 3.11+（推荐 3.13；没有可带 python.org 安装包，或装 WorkBuddy 国际版用其自带 Python）。离线安装是全新独立空白记忆库，不含打包机的记忆与密钥。

---

## 四大客户端使用方式

`install.sh` 运行后会自动检测并增量挂载（不覆盖原有配置）：

| 客户端 | 接入机制 | 使用说明 |
|---|---|---|
| **WorkBuddy** | `~/.workbuddy-ai/mcp.json` + 全局 Skill | 首次安装后打开 **连接器管理页 → 右上角“自定义连接器”**，对 `personalbrain` 点击 **Trust** 即可激活 7 个 MCP 工具 |
| **DeepSeek Harness** | `~/.dsh/profiles/desktop/cordis.patch.yml` + Skill | 保持在默认的 **Agent / Standard（编程/智能体）模式**（勿用无工具纯 Chat 模式），重启应用或新建会话即生效；终端也可用 `PersonalBrain/bin/pb-deepseek` |
| **Claude Code** | Hooks 自动捕获注入 + 7 个 MCP 工具 | 在任意项目目录下运行 `PersonalBrain/bin/pb-claude`（可加入 `PATH` 别名） |
| **Codex CLI** | Hooks 自动捕获注入 + MCP + 原生本地模型 | 在任意项目目录下运行 `PersonalBrain/bin/pb-codex` |

---

## 常用运维与管理命令

可直接双击根目录 **`PersonalBrain.command`** 打开交互菜单，或通过命令行调用：

```bash
PB_PY=~/PersonalBrain-Kit/PersonalBrain/.arm64/bin/python
PB_CLI=~/PersonalBrain-Kit/PersonalBrain/brain.py

# 1. 打开本地运行看板（Token 鉴权 + PWA；默认全项目总览：服务健康 / 整理队列与 ETA / 记忆健康度 / 主题簇 + 收件箱 / 批量归档 / 改簇 / 跨库语义搜索）
~/PersonalBrain-Kit/PersonalBrain/bin/pb-dashboard

# 2. 查看当前工作区与全局层状态
"$PB_PY" -E -s "$PB_CLI" status

# 3. 检索记忆（含“当时为什么这么想”意图识别）与单条深度回溯
"$PB_PY" -E -s "$PB_CLI" context "当时为什么这么决定"
"$PB_PY" -E -s "$PB_CLI" trace <m...记忆卡ID或事件ID>

# 4. 在线安全热备份与校验恢复
"$PB_PY" -E -s "$PB_CLI" backup
"$PB_PY" -E -s "$PB_CLI" restore-backup <备份快照目录>

# 5. 误输入敏感信息后的物理彻底擦除（同步清理 JSONL / SQLite / FTS / 向量库）
"$PB_PY" -E -s "$PB_CLI" purge --match "敏感词" --yes

# 6. 多台个人 Mac 双向增量幂等同步（分片默认 AES-256-GCM 加密；密钥在 v01/sync.key，换机需先拷贝该文件）
"$PB_PY" -E -s "$PB_CLI" git-sync
```

---

## 仓库目录与二次开发导航

- **深度架构、表结构与优化指南**：[`PersonalBrain/ARCHITECTURE.md`](PersonalBrain/ARCHITECTURE.md)
- **阶段演进与运行手册**：[`PersonalBrain/HANDOFF.md`](PersonalBrain/HANDOFF.md)
- **AI 协作维护规范**：[`AGENTS.md`](AGENTS.md)
- **全量回归验收测试门禁**：依次运行 `check.py`、`check_p5.py`、`check_p6.py`、`check_p5_2.py`、`check_p7.py`（全部使用临时目录与合成数据，绝不污染真实个人库）。
