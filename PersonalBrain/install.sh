#!/bin/bash
# PersonalBrain 一键安装与多客户端自动挂载脚本（适用于新 Mac / 家人 / 同事电脑）
# 用法：
#   1) 全新独立安装（家人/同事，创建完全隔离的空白记忆库）：
#      ./PersonalBrain/install.sh
#   2) 自己的另一台 Mac（安装后自动绑定私有 Git 同步库拉取自己的记忆）：
#      ./PersonalBrain/install.sh --sync-repo git@github.com:你的账号/你的私有同步库.git
#   3) 内网/无外网 Mac（先用联网机执行 pack-offline.sh 制作离线包，拷过来后）：
#      ./PersonalBrain/install.sh --offline-bundle /path/to/PersonalBrain-Offline

set -euo pipefail

PB="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$PB/.." && pwd)"
SYNC_REPO=""
OFFLINE_BUNDLE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --sync-repo) SYNC_REPO="${2:-}"; shift 2 ;;
    --offline-bundle) OFFLINE_BUNDLE="${2:-}"; shift 2 ;;
    *) echo "未知参数: $1"; exit 1 ;;
  esac
done
if [ -n "$OFFLINE_BUNDLE" ] && [ ! -d "$OFFLINE_BUNDLE" ]; then
  echo "错误：离线包目录不存在: $OFFLINE_BUNDLE"; exit 1
fi

echo "==> [1/6] 检测系统架构与 Python 3.11+ 环境..."
if [ "$(uname -s)" != "Darwin" ]; then
  echo "提示：当前一键脚本针对 macOS (launchd + Apple Silicon/Intel)。Linux/Windows 可手动创建 venv 安装 openviking fastapi uvicorn mcp 后运行 brain.py / mcp_server.py。"
  exit 1
fi

ARCH="$(uname -m)"
find_python() {
  for cand in \
    /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3 \
    "$HOME"/.workbuddy-ai/binaries/python/versions/*/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
    /usr/local/bin/python3 python3; do
    [ -x "$cand" ] || cand="$(command -v "$cand" 2>/dev/null || true)"
    [ -n "$cand" ] && [ -x "$cand" ] || continue
    if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
      echo "$cand"; return 0
    fi
  done
  return 1
}

SYS_PY="$(find_python || true)"
if [ -z "$SYS_PY" ]; then
  echo "错误：未找到 Python 3.11+。请先执行: brew install python@3.13"
  exit 1
fi
echo "    使用 Python: $SYS_PY ($("$SYS_PY" -V))"

mkdir -p "$PB/bin" "$PB/runtime" "$ROOT/.claude" "$ROOT/.codex"
if [ ! -x "$PB/.arm64/bin/python" ]; then
  "$SYS_PY" -m venv "$PB/.arm64"
fi
PY="$PB/.arm64/bin/python"
if [ -n "$OFFLINE_BUNDLE" ]; then
  echo "    离线模式：从 $OFFLINE_BUNDLE/wheels 安装 Python 依赖..."
  "$PY" -m pip install -q --no-index --find-links "$OFFLINE_BUNDLE/wheels" "openviking==0.6.0" fastapi uvicorn mcp cryptography
else
  "$PY" -m pip install --upgrade pip -q
  "$PY" -m pip install -q "openviking==0.6.0" fastapi uvicorn mcp cryptography
fi

echo "==> [2/6] 检查本地原生 Ollama 运行时..."
if [ -n "$OFFLINE_BUNDLE" ] && [ ! -x "$PB/bin/ollama" ] && [ -d "$OFFLINE_BUNDLE/ollama-bin" ]; then
  echo "    离线模式：复制离线包里的 Ollama 运行时到 PersonalBrain/bin/ ..."
  mkdir -p "$PB/bin"
  ditto "$OFFLINE_BUNDLE/ollama-bin" "$PB/bin"
  chmod 755 "$PB/bin/ollama" 2>/dev/null || true
fi
need_ollama=1
for oc in "$PB/bin/ollama" "/Applications/Ollama.app/Contents/Resources/ollama" "/opt/homebrew/bin/ollama"; do
  if [ -x "$oc" ]; then
    if [ "$ARCH" != "arm64" ] || file "$oc" | grep -q "arm64"; then
      OLLAMA_BIN="$oc"; need_ollama=0; break
    fi
  fi
done
if [ "$need_ollama" -eq 1 ]; then
  if [ -n "$OFFLINE_BUNDLE" ]; then
    echo "错误：离线模式下未找到可用的 Ollama 运行时（需要 $OFFLINE_BUNDLE/ollama-bin 或本机已装原生 ARM64 Ollama）。"; exit 1
  fi
  echo "    未检测到原生 ARM64 Ollama，正在下载官方 Ollama-darwin.zip 到 PersonalBrain/bin/ ..."
  TMPZ="$(mktemp /tmp/ollama-darwin.XXXXXX.zip)"
  curl -fL -C - --retry 5 "https://github.com/ollama/ollama/releases/latest/download/Ollama-darwin.zip" -o "$TMPZ"
  TMPD="$(mktemp -d /tmp/ollama-unpack.XXXXXX)"
  ditto -x -k "$TMPZ" "$TMPD"
  cp -R "$TMPD/Ollama.app/Contents/Resources/"* "$PB/bin/"
  chmod 755 "$PB/bin/ollama"
  rm -rf "$TMPZ" "$TMPD"
  OLLAMA_BIN="$PB/bin/ollama"
fi
echo "    使用 Ollama: $OLLAMA_BIN"

echo "==> [3/6] 生成当前机器专属路径配置（零硬编码）..."
"$PY" -E -s -c "
import json, pathlib
pb = pathlib.Path('$PB')
root = pathlib.Path('$ROOT')
py = str(pb / '.arm64/bin/python')
brain = str(pb / 'brain.py')
srv = str(pb / 'mcp_server.py')

for cfg_path, agent in [(root/'.claude/settings.local.json', 'claude'), (root/'.codex/hooks.json', 'codex')]:
    cmd = f'\"{py}\" -E -s \"{brain}\" {agent}'
    hook_obj = {'hooks': {ev: [{'hooks': [{'type': 'command', 'command': cmd, 'timeout': 4}]}] for ev in ('SessionStart', 'UserPromptSubmit', 'Stop')}}
    cfg_path.write_text(json.dumps(hook_obj, ensure_ascii=False))

(pb/'runtime/mcp-claude.json').write_text(json.dumps({
    'mcpServers': {'personalbrain': {'type': 'stdio', 'command': py, 'args': ['-E', '-s', srv], 'cwd': str(pb), 'env': {'PB_AGENT': 'claude'}}}
}, indent=2, ensure_ascii=False))

(pb/'runtime/dsh-headless-pb.yml').write_text(
    f'''- id: mcp-resources
  insert:
    - id: mcp-manager
      name: \"@deepseek-ai/dsh-mcp-manager\"
      config:
        servers:
          personalbrain:
            transport: stdio
            command: \"{py}\"
            args:
              - \"-E\"
              - \"-s\"
              - \"{srv}\"
            env:
              PB_AGENT: \"deepseek\"
            enabled: true
            toolLoading: eager
''')
"

echo "==> [4/6] 启动五大后台守护服务并拉取本地模型（bge-m3 + qwen2.5:3b）..."
chmod 755 "$PB/services.sh" "$PB/bin/"pb-* "$ROOT/PersonalBrain.command" 2>/dev/null || true
if ! "$PB/services.sh"; then
  open "$PB/runtime/PBInstaller.app"
  sleep 5
fi

if [ -n "$OFFLINE_BUNDLE" ] && [ -d "$OFFLINE_BUNDLE/models" ] && [ ! -d "$HOME/.ollama/models/blobs" ]; then
  echo "    离线模式：复制离线包里的本地模型到 ~/.ollama/models（约 2.9GB）..."
  mkdir -p "$HOME/.ollama"
  ditto "$OFFLINE_BUNDLE/models" "$HOME/.ollama/models"
fi
for i in $(seq 1 20); do
  if curl -s http://127.0.0.1:11434/api/version >/dev/null 2>&1; then break; fi
  sleep 1
done
if [ -n "$OFFLINE_BUNDLE" ]; then
  echo "    离线模式：跳过 ollama pull（使用 ~/.ollama/models 中已有模型）"
else
  OLLAMA_HOST=127.0.0.1:11434 "$OLLAMA_BIN" pull bge-m3
  OLLAMA_HOST=127.0.0.1:11434 "$OLLAMA_BIN" pull qwen2.5:3b
fi

echo "==> [5/6] 自动初始化 OpenViking 0.6 独立租户密钥与客户端挂载..."
"$PY" -E -s -c "
import json, os, pathlib, time, urllib.request, urllib.error
home = pathlib.Path.home() / 'Library/Application Support/PersonalBrain/v01'
conf_path = home / 'ov.conf'
cfg = json.loads(conf_path.read_text())
if not cfg.get('client', {}).get('user_key'):
    root_key = cfg['server']['root_api_key']
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(20):
        try:
            with opener.open('http://127.0.0.1:1933/health', timeout=2) as r:
                if json.load(r).get('healthy'): break
        except Exception:
            time.sleep(1)
    user_key = None
    for url, payload in [
        ('http://127.0.0.1:1933/api/v1/admin/accounts', {'account_id': 'default', 'admin_user_id': 'default'}),
        ('http://127.0.0.1:1933/api/v1/admin/accounts/default/users', {'user_id': 'default', 'role': 'admin'}),
        ('http://127.0.0.1:1933/api/v1/admin/accounts/default/users/default/key', {}),
    ]:
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json', 'X-API-Key': root_key}, method='POST')
            with opener.open(req, timeout=5) as r:
                resp = json.load(r)
            res = resp.get('result', resp)
            user_key = res.get('user_key') or res.get('api_key') or res.get('key')
            if user_key: break
        except Exception:
            continue
    if user_key:
        cfg.setdefault('client', {})['user_key'] = user_key
        conf_path.write_text(json.dumps(cfg, indent=2))
        os.chmod(conf_path, 0o600)
        print('    已生成独立 OpenViking 租户密钥')

pb = pathlib.Path('$PB')
py = str(pb / '.arm64/bin/python')
srv = str(pb / 'mcp_server.py')
brain = str(pb / 'brain.py')
h = pathlib.Path.home()

# 1) WorkBuddy 国内版 (~/.workbuddy) 与国际版 (~/.workbuddy-ai) 自动增量挂载（不覆盖已有服务）
for wb_name in ('.workbuddy', '.workbuddy-ai'):
    wb_dir = h / wb_name
    if wb_dir.exists():
        mcp_f = wb_dir / 'mcp.json'
        try: data = json.loads(mcp_f.read_text()) if mcp_f.exists() else {}
        except Exception: data = {}
        data.setdefault('mcpServers', {})['personalbrain'] = {'type': 'stdio', 'command': py, 'args': ['-E', '-s', srv], 'cwd': str(pb), 'env': {'PB_AGENT': 'workbuddy'}}
        mcp_f.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        os.chmod(mcp_f, 0o600)
        sk_dir = wb_dir / 'skills/personalbrain'
        sk_dir.mkdir(parents=True, exist_ok=True)
        (sk_dir / 'SKILL.md').write_text(f'''---
name: personalbrain
description: PersonalBrain 本地长期记忆（与 DeepSeek Harness / Claude Code / Codex 共享同一个本机记忆库）。凡是涉及「用户是谁、用户偏好/习惯、个人资料、之前说过/决定过什么、当时为什么这么想、继续上次、记住某件事」，以及开始任何跨会话任务前，都必须先调用本技能检索记忆；用户表达偏好、习惯或重要决定时写入记忆。触发词：记忆、记住、偏好、习惯、个人资料、我的设置、之前、上次、当时为什么这么想、PersonalBrain。
---

# PersonalBrain 本地长期记忆（WorkBuddy 自动使用规则）

PersonalBrain 运行在本机回环（SQLite FTS5 + JSONL + 原生 ARM64 Ollama + OpenViking BGE-M3 向量索引），WorkBuddy 国内版、国际版、手机远控、Claude Code、Codex、DeepSeek Harness 读写同一个本机记忆库（数据在 ~/Library/Application Support/PersonalBrain/v01/，分 global 全局偏好层与 <project> 项目层）。

## 0. 自动使用规则（必须遵守）

- 先查再答：回答任何涉及用户个人信息、偏好、习惯、历史决定的问题前，先检索 PersonalBrain；不要只依赖 WorkBuddy 内置云记忆（两者是不同存储）。
- 自动沉淀：用户表达稳定偏好、习惯或做出重要决定时，主动写入 PersonalBrain（跨项目偏好 scope=\"global\"，项目决定 scope=\"project\"）。
- 优先级：PersonalBrain 与内置记忆冲突时，以 PersonalBrain（本机、最新）为准。

## 1. 优先通过 MCP 工具调用（personalbrain MCP 已加载时）

始终传入当前工作区绝对路径 project_dir：
- 召回：memory_search(query=\"...\", project_dir=\"<工作区>\")
- 追根溯源：memory_trace(target_id=\"m...\", project_dir=\"<工作区>\")
- 写入：memory_remember(text=\"...\", project_dir=\"<工作区>\", scope=\"project\"|\"global\")
- 置顶/软归档：memory_pin / memory_archive

## 2. CLI 降级方式（当前会话没有 personalbrain MCP 工具时必须用它，不要放弃）

PB_PY=\"{py}\"
PB_CLI=\"{brain}\"
# 召回（当前项目 + 全局）
PB_PROJECT=\"<工作区>\" \"\$PB_PY\" -E -s \"\$PB_CLI\" context \"<查询词>\"
# 写入（全局偏好加 PB_SCOPE=global）
PB_PROJECT=\"<工作区>\" PB_AGENT=workbuddy \"\$PB_PY\" -E -s \"\$PB_CLI\" remember \"<一句话决定与理由>\"
# 追根溯源
PB_PROJECT=\"<工作区>\" \"\$PB_PY\" -E -s \"\$PB_CLI\" trace \"<m...或事件ID>\"
''', encoding='utf-8')
        print(f'    已自动接入 {wb_name} (WorkBuddy 首次使用请在连接器管理页右上角自定义连接器点击 Trust；若该版本 harness 仍拦截自定义 stdio MCP，技能会自动走 CLI 兜底)')

# 2) DeepSeek Harness 自动增量挂载（先备份再追加）
dsh_patch = h / '.dsh/profiles/desktop/cordis.patch.yml'
if dsh_patch.exists():
    raw = dsh_patch.read_text(encoding='utf-8')
    if 'personalbrain:' not in raw:
        (dsh_patch.with_suffix('.yml.bak')).write_text(raw, encoding='utf-8')
        block = f'''
- id: mcp-manager
  name: \"@deepseek-ai/dsh-mcp-manager\"
  config:
    servers:
      personalbrain:
        transport: stdio
        command: \"{py}\"
        args:
          - \"-E\"
          - \"-s\"
          - \"{srv}\"
        env:
          PB_AGENT: \"deepseek\"
        enabled: true
        toolLoading: eager
'''
        dsh_patch.write_text(raw.rstrip() + block, encoding='utf-8')
    for sroot in [h / '.dsh/skills/personalbrain', h / '.agents/skills/personalbrain']:
        sroot.mkdir(parents=True, exist_ok=True)
        (sroot / 'SKILL.md').write_text(f'''---
name: personalbrain
description: PersonalBrain 跨客户端本地长期记忆。开始跨会话任务或回答过往决定/理由前检索，产生重要决定/偏好时写入。
---
优先调用 personalbrain MCP 工具（传入 project_dir）：memory_search / memory_remember / memory_trace / memory_pin / memory_archive。
''', encoding='utf-8')
    print('    已自动接入 DeepSeek Harness')

# 3) Codex 全局钩子（若存在 ~/.codex 且未配置 hooks.json）
codex_dir = h / '.codex'
if codex_dir.exists() and not (codex_dir / 'hooks.json').exists():
    cmd = f'\"{py}\" -E -s \"{brain}\" codex'
    (codex_dir / 'hooks.json').write_text(json.dumps({'hooks': {ev: [{'hooks': [{'type': 'command', 'command': cmd, 'timeout': 4}]}] for ev in ('SessionStart', 'UserPromptSubmit', 'Stop')}}))
    print('    已自动接入 Codex Hooks')
"

if [ -n "$SYNC_REPO" ]; then
  echo "==> [可选同步] 正在绑定你的私有同步仓库并拉取个人记忆..."
  SYNC_DIR="$HOME/Library/Application Support/PersonalBrain/v01/sync-repo"
  if [ ! -d "$SYNC_DIR/.git" ]; then
    rm -rf "$SYNC_DIR"
    git clone "$SYNC_REPO" "$SYNC_DIR"
  fi
  PB_PROJECT="$ROOT" "$PY" -E -s "$PB/brain.py" git-sync "$SYNC_DIR"
  PB_PROJECT="$ROOT" "$PY" -E -s "$PB/brain.py" consolidate
fi

echo "==> [6/6] 运行隔离自检验证安装完整性..."
PB_PROJECT="$ROOT" "$PY" -E -s "$PB/check.py"
TOK="$("$PY" -E -s -c "import sys; sys.path.insert(0,'$PB'); import dashboard; print(dashboard.get_token())")"
echo ""
echo "✅ PersonalBrain 安装完成！"
echo "   看板地址: http://127.0.0.1:8765/?token=$TOK"
echo "   日常菜单: 双击 $ROOT/PersonalBrain.command"
