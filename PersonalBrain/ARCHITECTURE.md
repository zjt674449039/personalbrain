# PersonalBrain 架构设计与维护优化指南（ARCHITECTURE）

本文档面向后续接手维护、排障或二次优化的人类开发者与 AI 智能体会话，完整记录系统的模块边界、存储契约、算法细节、历史踩坑经验与扩展切入点。

---

## 1. 模块职责拓扑

所有核心源码位于 `PersonalBrain/` 下，保持单职责、零重型框架耦合（核心存储仅依赖 Python 标准库 `sqlite3`）：

| 文件 | 行级职责边界 |
|---|---|
| `brain.py` | **存储与核心检索引擎**：动态项目根解析（`resolve_project`）、`global` 与 `<project_scope>` 双层 SQLite/FTS5/JSONL 读写、凭据脱敏（`clean`）、三层混合召回（`recall`）、`Why-Recall` 溯源与版本链遍历（`trace_target` / `version_chain`）、来源归档级联（`cascade_event_state`）、在线热备（`backup/restore-backup`）、物理擦除（`purge`）、分片幂等同步（`export-sync/import-sync/git-sync`，分片默认 AES-256-GCM 端到端加密）及统一 CLI/Hook 入口 |
| `consolidate.py` | **异步记忆整理与演化器**：批次提炼（提取 `kind`、`text`、`rationale`、`cluster`、`tags`、`refs`、`global`）、3B 小模型高优事件防漏兜底、否定词/数值反转冲突检测（`has_polarity_conflict`）、FTS5+向量候选召回后的二阶段 LLM 动作判定（`ADD / REINFORCE / SUPERSEDE`）、自然衰减（`decay`）、FTS5 全量重建（`rebuild`）及可选本地/云端混合模型路由（`llm.conf`） |
| `local_ov.py` | **OpenViking 语义向量适配层**：仅限回环（`LocalOnly` 禁重定向、禁代理），按 `viking://resources/pb-global` 与 `viking://resources/pb-<scope>` 隔离同步原始事件摘要与活跃压缩记忆卡（`m<hash>.md`），提供带分数的语义召回与物理删除接口 |
| `mcp_server.py` | **标准 MCP 2.x (stdio) 服务**：暴露 7 个工具（`memory_search`、`memory_remember`、`memory_trace`、`memory_list`、`memory_pin`、`memory_archive`、`memory_status`），全部支持显式传入 `project_dir` 与 `scope`（`auto | project | global`） |
| `worker.py` | **后台多作用域守护进程**：每 10s 遍历 `v01/` 下所有活跃 scope（`global` + 各项目库），消费 `jobs` 表中的 `consolidate / decay / rebuild` 任务，带指数退避重试（最多 3 次）与结构化统计落盘 |
| `dashboard.py` + `dashboard.html` | **本地可观测与管理端（`:8765`）**：随机令牌 `dashboard.token` 鉴权（支持 `X-PB-Token`、`Bearer` 与 `HttpOnly; SameSite=Strict` Cookie）；默认「全部项目」总览（`_scope_choice`，可切单项目库）；五服务健康探针 + OpenViking 顶层状态；整理队列统计（待整理数、吞吐、ETA、LLM/规则回退比，解析 `jobs.result`）；记忆健康度（从未召回、无来源卡、未分簇占比、平均权重）；主题簇聚合筛选、收件箱（今日新卡）过滤、记忆卡改簇（`POST /api/memory/{mid}/cluster`）与批量归档（`POST /api/memories/batch`）、事件按来源/角色筛选、全项目搜索逐作用域语义召回、记忆详情/版本链可视化、快速记入及移动端 PWA `/manifest.json`；原始 JSONL 在线查看（`/raw/event/{id}` 返回所在文件+行号+原始行，`/raw/file/{scope}/{name}` 返回原始文件，均走看板鉴权）；页面分「心智（默认）：当前焦点簇/今日新卡与改判/悬而未决/搜索与速记/记忆卡分页」与「系统：服务·统计·图表·事件流·原始文件」两个 Tab；服务端记忆接口 `/api/memories`（分页/簇/质检红旗/仅今日/仅未召回/未分簇/分组）、`/api/sync/status` 与 `/api/sync/run`、`/raw/event` 时间注释；统计卡/服务卡/分布条/14 天柱状图可点击下钻（`/api/day/{date}` 返回当天事件与新建记忆卡清单，任务卡弹出最近 consolidate 任务列表，作用域条点击切库） |
| `prepare.py` + `services.sh` | **macOS 守护编排**：幂等生成/迁移 `ov.conf` 与 5 个 `launchd` 用户服务定义（`ollama / ov / dashboard / worker / sync`），清理退役服务，并配合 `runtime/PBInstaller.app` 绕过应用沙箱 `launchctl bootstrap` 限制 |
| `install.sh` + `pack-share.sh` | **跨机器部署与纯净分发**：全动态路径探测安装、OpenViking 0.6 租户密钥自动初始化、客户端增量挂载，以及带隐私路径扫描门禁的分发包构建器 |

---

## 2. 数据目录与表结构契约

### 2.1 物理存储分层（独立于代码目录）

```text
~/Library/Application Support/PersonalBrain/
├── backups/                         # snapshot-YYYYMMDD-HHMMSS 热备快照（含 SHA256 manifest.json）
└── v01/
    ├── ov.conf                      # OpenViking 配置（含 server.root_api_key 与 client.user_key，0600）
    ├── dashboard.token              # 本地看板访问令牌（0600）
    ├── device_id                    # 当前设备随机短标识（用于多机同步分片命名）
    ├── llm.conf                     # [可选] 混合大模型整理配置（默认不存在，纯本地运行）
    ├── sync.key                       # 同步分片 E2EE 密钥（32B urlsafe-base64，0600，绝不入库）
    ├── sync-repo/                     # [可选] 个人私有 Git 同步工作区（仅存 AES-256-GCM 加密的 *.jsonl.enc 分片）
    ├── viking/                      # OpenViking 向量索引工作区（可随时重建）
    ├── global/                      # 全局跨项目偏好层（events.db + *.jsonl + oplog.jsonl）
    └── <16位项目路径SHA256前缀>/    # 各项目独立隔离层（events.db + *.jsonl + oplog.jsonl）
```

### 2.2 SQLite 核心表（每个 Scope 独立一份 `events.db`，WAL 模式）

1. **`events`（原始事件表）**
   - `id`（确定性 SHA256 前 24 位，保证多机导入天然幂等）、`ts`、`agent`（`claude/codex/workbuddy/deepseek/...`）、`session`、`role`、`text`（已脱敏原文）、`brief`（规则高优摘录）、`weight`、`importance`、`pinned`、`hits`、`last_hit`、`state`（`active | archived`）、`synced`、`processed`。
   - 配套虚拟表：`cards`（摘要 FTS5）、`fulltext`（全文 FTS5，中文二元切词 + 英文词元）。
2. **`memories`（压缩长期记忆与版本链表）**
   - `id`（`m` + 23 位哈希）、`ts`、`updated`、`kind`（`decision | preference | fact | task | note`）、`text`（≤80 字结论）、**`rationale`**（当时为什么这么想/权衡依据）、**`cluster`**（2–8 字主题簇）、`tags`（JSON 数组）、`sources`（精确关联的 `event_id` JSON 数组）、`weight`、`pinned`、`hits`、`last_hit`、`state`（`active | superseded | archived`）、`supersedes`（前序旧卡 ID）、`superseded_by`（后继新卡 ID）、`version`（从 1 递增）、`synced`。
   - 配套虚拟表：`memory_fts`（联合索引 `text + rationale + cluster + tags`）。
3. **`jobs` & `meta`**：持久化后台任务队列状态、重试次数、耗时统计与增量同步游标（`exported_event_ids` / `exported_oplog_lines` / `imported_shards`）。

---

## 3. 核心算法与防反噬设计

### 3.1 动态项目寻根与双层隔离
- **寻根优先级（`resolve_project`）**：显式传入的 `cwd / project_dir` > 环境变量 `PB_PROJECT` > `os.getcwd()`；向上寻找最近的 `.git` 或 `.workbuddy-ai`，**遇到 `$HOME` 立即停止向上穿透**（防止临时子目录误穿透到上层工作区）。
- **全局与项目分流**：仅当不含特定项目/端口/代码文件限定词且属于跨项目个人偏好（`preference` 或显式全局声明）时写入 `global` 库；其余一律留在当前项目库。`recall()` 查询时合并检索当前项目库与 `global` 库。

### 3.2 二阶段版本演化与极性反转保护
1. **阶段一（结构化提炼）**：将未处理事件编号 `[#0]..[#N-1]` 送入原生本地模型（JSON Schema 强约束），强制要求返回精确 `refs` 下标、`rationale` 与 `cluster`；若小模型漏掉 `weight >= 0.9` 的用户明确决定，自动单条补提炼。
2. **阶段二（关系判定）**：对每张新卡用 `FTS5 + OpenViking 向量检索` 召回 Top-5 活跃候选旧卡，交由模型判定 `ADD`（独立新增）、`REINFORCE`（同义强化）或 `SUPERSEDE`（事实更新，旧卡标 `superseded`，新卡 `version+1`）。
3. **防反噬双保险**：
   - **极性与数值冲突拦截（`has_polarity_conflict`）**：当检测到肯定/否定反转（如“启用云端嵌入”→“禁用云端嵌入”）、关键数值变化（如“8 个服务”→“5 个服务”）或替换词（`改用/切换为`）时，即使字面词重合度极高甚至小模型误判 `REINFORCE`，也强制升级为 `SUPERSEDE`，杜绝“越纠正越强化错误旧记忆”。
   - **唯一来源归档级联（`cascade_event_state`）**：用户手动 `forget` 某条事件时，若某张派生记忆卡的所有 `sources` 事件均已归档，该记忆卡自动级联归档（`restore` 时自动恢复）；而 60 天自然衰减 `decay` 仅归档低价值陈旧原事件，保留 180 天周期的压缩记忆卡由 OpenViking 向量索引独立支撑召回。

### 3.3 “回忆当时为什么这么想”（Why-Recall）
当查询命中 `WHY_RE`（`为什么|当时怎么想|初衷|背景|原因|演变|why|rationale` 等）时：
- 允许检索命中已作废的 `superseded` 旧卡，并自动顺藤摸瓜定位到最新活跃头节点；
- 自动调用 `version_chain()` 挂载完整 `v1 → v2 → ...` 思想演进时间线；
- 自动顺着精确 `sources` 与 JSONL 同轮会话标识 `(agent, session, turn)` 拉出当时的原始讨论上下文（`layer="source_turn"`）。

---

## 4. 关键历史踩坑备忘（维护者切勿回退）

1. **OpenViking 0.6 `api_key` 租户鉴权**：OpenViking 0.6 在 `api_key` 模式下拒绝使用 `server.root_api_key` 访问 `/api/v1/content/*` 与 `/api/v1/search/*`（返回 403），必须用 `root_api_key` 调用管理接口注册租户账号/用户拿到 `client.user_key`（`install.sh` 第 5 步已全自动处理）。
2. **Ollama 上下文窗口必须 ≥ 8192**：Codex 0.180+ 默认系统提示词（~3600 tokens）加上 7 个 MCP 工具 Schema（~850 tokens）共约 4455 tokens，若使用 Ollama 默认的 4096 窗口会导致流式请求直接断开；`prepare.py` 已固定 `OLLAMA_CONTEXT_LENGTH=8192`。
3. **macOS 混合架构陷阱**：在迁移过 Intel 备份的 Apple Silicon Mac 上，`/usr/local/bin/ollama` 往往是 Rosetta x86_64 旧版（推理慢 30 倍以上且 2 分钟超时）；`prepare.py` 与 `install.sh` 严格校验 `file` 包含 `arm64`。
4. **多机同步严禁碰 SQLite 二进制**：跨设备网盘或 Git 同步 `.db / .db-wal` 必然造成锁损坏；同步层只能传幂等的 `events-*.jsonl` 与 `oplog-*.jsonl` 分片，由各终端本地消费并各自派生 SQLite 与向量索引。

---

## 5. 后续可继续演进与优化的方向

1. **模型升级与混合路由调优**：在 32GB+ 内存机器上可将 `PB_CONSOLIDATE_MODEL` 从 `qwen2.5:3b` 平滑升级至 `qwen2.5:7b` 或 `qwen3:8b`（仅需 `ollama pull` 并改环境变量），或在 `v01/llm.conf` 开启脱敏后的混合大模型深度整理。
2. **专题级二级摘要（Cluster Overview）**：目前 `cluster` 已完成卡片级聚类归档，下一步可在 `worker.py` 增加每周任务，对同一 `cluster` 下超过 10 条的活跃卡片生成一张高层“专题综述卡”。
3. **同步分片端到端加密（E2EE，已实现）**：`export_sync` 默认用 AES-256-GCM 加密分片（文件头 `PBSYNC01` + 12B nonce + 密文/认证标签），密钥来自 `PB_SYNC_KEY`（urlsafe-base64）或 `HOME/sync.key`（首次导出自动生成 32B 随机密钥，0600）；`import_sync` 同时兼容明文 `*.jsonl` 与密文 `*.jsonl.enc`。换机/多机需先拷贝同一份 `sync.key`（或用同一 `PB_SYNC_KEY`）；`PB_SYNC_ENCRYPT=0` 可显式关闭加密（仅限本机临时调试）。加密后数据不可压缩，大仓库推送若遇 HTTP 400 请在 sync-repo 执行 `git config http.postBuffer 104857600`。
4. **自动定时同步**：需要全自动多机同步时，可在 `prepare.py` 中参照 `sync` 服务增加一个每 10 分钟执行 `brain.py git-sync` 的 `launchd` 任务。
5. **跨平台服务包装**：`brain.py` / `consolidate.py` / `mcp_server.py` 均为纯跨平台 Python；若需支持 Linux / Windows 原生自启，只需将 `prepare.py` 拆出 `systemd --user` unit 或 Windows Task Scheduler 生成器即可。

---

## 6. 修改后的强制验收门禁

任何修改提交前，必须在隔离环境下连跑以下 5 套测试并确认全部输出 `PASS`（测试内部已重定向临时 `HOME`，不会触碰真实个人数据）：

```bash
PB_ROOT="$(pwd)"
PY="$PB_ROOT/PersonalBrain/.arm64/bin/python"

PB_PROJECT="$PB_ROOT" "$PY" -E -s "$PB_ROOT/PersonalBrain/check.py"
PB_PROJECT="$PB_ROOT" "$PY" -E -s "$PB_ROOT/PersonalBrain/check_p5.py"
PB_PROJECT="$PB_ROOT" "$PY" -E -s "$PB_ROOT/PersonalBrain/check_p6.py"
"$PY" -E -s "$PB_ROOT/PersonalBrain/check_p5_2.py"
"$PY" -E -s "$PB_ROOT/PersonalBrain/check_p7.py"
```
