# PersonalBrain 全阶段结项与运行手册（P0–P7 全部验收通过）

> **更新时间**：2026-12-30  
> **核心目录**：`<PB>`（项目根目录，任意路径自适应）  
> **数据根目录**：`~/Library/Application Support/PersonalBrain/v01/`（含 `global/` 全局层、各 `<project_scope>/` 项目层、`ov.conf`、`dashboard.token`、`viking/`）  
> **备份目录**：`~/Library/Application Support/PersonalBrain/backups/`  
> **运行环境**：Apple M2 Pro 32GB，macOS 15.8.2，全链路原生 ARM64。

---

## 1. 全阶段完成总览（P0–P7）

| 阶段 | 状态 | 核心交付与实测指标 |
|---|---|---|
| **P0–P4 底座与双端联调** | 已完成 | OpenViking 0.6.0 arm64（`client.user_key` 租户鉴权）、`bge-m3` 1024 维嵌入、Claude Code 2.1.358 arm64、Codex 0.180.0 arm64；Hooks 自动捕获与注入跑通 |
| **P5.1 原生 ARM64 Ollama 收敛** | 已完成 | 安装原生 `Ollama 0.40.26`（`arm64` + Metal）至 `PersonalBrain/bin/ollama`，**单实例 11434（8192 上下文）同时驻留 `bge-m3` 与 `qwen2.5:3b`**，下线旧 `11435/11436/4000` 三个冗余服务；单批提炼耗时从 **Rosetta 90s 超时 → 原生 1.4–3.1s**（提速约 **30–60 倍**）；实库 36 条事件已完成无损清洗重整 |
| **P5.2 双层记忆 + Why-Recall + 聚类** | 已完成 | `global` + `<project_scope>` 双层隔离与动态 `cwd/PB_PROJECT` 寻根；补齐 **`rationale`（当时为什么这么想）**、**`cluster`（主题聚类）**、`Why-Recall` 意图自动联查 `superseded` 历史演变链与同轮原对话、否定词极性反转防误判、唯一来源 `forget` 归档联动、压缩记忆同步 OpenViking 向量索引、可选本地/云端混合整理路由（`llm.conf`） |
| **P6 全客户端全局收口** | 已完成 | MCP 扩展至 **7 个工具**（新增 `memory_trace`）；写入 `~/.workbuddy-ai/mcp.json` 与用户级 `~/.workbuddy-ai/skills/personalbrain/SKILL.md`；`bin/pb-claude` 与 `bin/pb-codex` 支持在**本机任意工作区目录**自动挂载 Hooks + MCP；非 `<PB>` 临时目录下的真实 Codex + 真实 Claude 跨项目联调通过 |
| **P7 安全鉴权、热备擦除与多端同步** | 已完成 | 看板启用 `dashboard.token`（`X-PB-Token` / `HttpOnly; SameSite=Strict` Cookie）鉴权 + PWA `/manifest.json` 移动端适配 + 快速记入与聚类筛选；实现 `backup / restore-backup`（SQLite 在线热备 + SHA256 防篡改校验）、`purge --yes`（物理销毁 JSONL/SQLite/FTS/OV）、`oplog.jsonl` + `export-sync / import-sync / git-sync`（多 Mac 幂等增量同步 + 可选 GitHub 私有仓库推送） |

---

## 2. 核心守护服务（5 个 launchd 用户服务，开机/登录自启）

| 服务标签 | 端口 | 职责 |
|---|---|---|
| `local.personalbrain.ollama` | `127.0.0.1:11434` | 原生 ARM64 Ollama 0.40.26（`MAX_LOADED_MODELS=2, NUM_PARALLEL=2, CONTEXT_LENGTH=8192`），承载 `bge-m3` 嵌入 + `qwen2.5:3b` 整理/VLM/Codex |
| `local.personalbrain.ov` | `127.0.0.1:1933` | OpenViking 0.6.0 语义向量检索（按 `pb-global` 与 `pb-<scope>` 隔离索引事件与压缩记忆） |
| `local.personalbrain.dashboard` | `127.0.0.1:8765` | 本地运行看板与移动端 PWA（受 `dashboard.token` 鉴权保护） |
| `local.personalbrain.worker` | 无端口 | 每 10s 遍历全部活跃 scope（含 `global`），执行异步提炼、二阶段版本判定与每日自然衰减 |
| `local.personalbrain.sync` | 每 60s | 将各 scope 未同步的活跃 `events` 与 `memories`（含 `cluster` 与 `rationale`）写入 OpenViking |

> **重启/修复服务**：终端运行 `<PB>/PersonalBrain/services.sh`，或在沙箱内执行 `open "<PB>/PersonalBrain/runtime/PBInstaller.app"`。

---

## 3. 日常使用入口速查

1. **WorkBuddy 全局使用**  
   - 已配置 `~/.workbuddy/mcp.json`（国内版）与 `~/.workbuddy-ai/mcp.json`（国际版），条目含 `type: "stdio"` 与 `cwd`（指向 `<PB>`）；同时写入两版用户级 `skills/personalbrain/SKILL.md`。
   - **首次激活提醒**：在 WorkBuddy **连接器管理页 → 右上角“自定义连接器”** 对 `personalbrain` 点击 **Trust（信任）**。信任记录在 `~/.workbuddy*/mcp-approvals.json`（配置变更后哈希会变，需重新信任）。
   - **已知问题（WorkBuddy 5.14.x 国内版 / 5.13.x 国际版）**：自定义 stdio MCP 由 harness 执行器物化，但这两个版本中 `personalbrain` 会一直停在 `MCP server personalbrain is unavailable`（宿主自身 probe 为 ready；`strictMcpConfig` 与此无关，harness 执行器在独立探针中可正常返回 7 个工具，问题在 WorkBuddy 主进程的运行时装配）。此时 **技能仍会自动加载并走 CLI 兜底**（`brain.py context/remember/trace`，读写同一本机库，召回与写入与 MCP 等价，仅少 `memory_pin/archive/trace` 的 MCP 快捷入口）。等 WorkBuddy 修复后无需改配置即可自动恢复 MCP 工具。
2. **Claude Code / Codex 任意目录启动**  
   - `<PB>/PersonalBrain/bin/pb-claude`（任意项目目录下运行，自动按当前仓库隔离项目记忆并共享全局偏好）  
   - `<PB>/PersonalBrain/bin/pb-codex`（任意项目目录下直连原生 ARM64 Ollama，含 Hooks + 7 个 MCP 工具）
3. **打开本地看板（自动携带鉴权令牌）**  
   - 双击 `<PB>/PersonalBrain.command` 选择 **`13`**，或执行：  
     `open "http://127.0.0.1:8765/?token=$(cat ~/Library/Application\ Support/PersonalBrain/v01/dashboard.token)"`
   - 看板 v2（2026-12-30）：默认打开「全部项目」总览（不再落到最近写入的小项目库）；统计卡显示整理队列吞吐/预计剩余时间、小模型提炼成功率（LLM / 规则回退）、从未召回 / 无来源卡 / 未分簇占比、OpenViking 状态；支持「今日新卡（收件箱）」与「只看从未召回」筛选、勾选批量归档、按主题簇一键归档、行内改簇（✎）；事件列表可按来源/角色筛选；全部项目搜索逐库做语义召回。
4. **“回忆当时为什么这么想”与追根溯源**  
   - 自然提问：`brain.py context "当时为什么禁用… / 之前是怎么想的"` 或 MCP `memory_search`（自动触发 `Why-Recall`，返回结论 + `rationale` + `history` 版本演进链 + 关联原对话）。  
   - 精确回溯：`brain.py trace <m...或事件ID>` 或 MCP `memory_trace(target_id="...")`。
5. **安全备份、隐私物理擦除与多 Mac / GitHub 私有库同步**  
   - 在线热备与校验恢复：`brain.py backup [目录]` / `brain.py restore-backup <快照目录>`  
   - 物理彻底擦除敏感记录：`brain.py purge <--match 词 | --session ID | 事件ID> --yes`  
   - 多端 / GitHub 私有库增量幂等同步：将 `~/Library/Application Support/PersonalBrain/v01/sync-repo` `git init` 并绑定私有 GitHub 远端后，运行 `brain.py git-sync`（绝不同步 SQLite 二进制；分片默认 **AES-256-GCM 端到端加密** `.jsonl.enc`，密钥在本机 `v01/sync.key` 或环境变量 `PB_SYNC_KEY`，不入库；换机前先拷贝 `sync.key`，否则新机无法解密旧分片）。
6. **可选云端混合大模型深度整理**  
   - 默认纯本地运行；如需启用混合云端大模型提炼（仅发送经 `clean()` 脱敏且非 `[private]` 的片段），新建 `~/Library/Application Support/PersonalBrain/v01/llm.conf`：  
     `{"enabled": true, "api_base": "https://api.xxx/v1", "api_key": "...", "model": "..."}`。

---

## 4. 自动化验收门禁结果（全绿）

- `check.py`：**PASS**（889ms，双向钩子、脱敏、`[private]` 忽略、归档恢复、暂停、作用域隔离）
- `check_p5.py`：**PASS**（压缩整理、去重强化、版本取代、分层召回、置顶、自然衰减保留原文、FTS 重建、任务队列）
- `check_p6.py`：**PASS**（MCP stdio 服务、通用 CLI、`hook deepseek`、WorkBuddy 标签）
- `check_p5_2.py`：**PASS**（`global`+`project` 双层隔离、否定词极性反转保护、`Why-Recall` + `memory_trace` 全链路、来源归档级联、事件衰减后压缩记忆独立 OpenViking 向量召回）
- `check_p7.py`：**PASS**（看板 `401` 鉴权与 `HttpOnly` Cookie + PWA、SQLite 热备与篡改拦截、`purge` 物理无残留擦除、双 Mac + Git 远端双向幂等同步收敛）
