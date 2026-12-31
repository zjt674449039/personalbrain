#!/bin/bash
# 在联网的 Mac 上制作「离线安装包」，供内网 / 无外网 Mac 使用。
# 用法：./PersonalBrain/pack-offline.sh [输出目录，默认 ~/Desktop/PersonalBrain-Offline]
set -euo pipefail

PB="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$PB/.." && pwd)"
OUT="${1:-$HOME/Desktop/PersonalBrain-Offline}"
PY="$PB/.arm64/bin/python"

[ -x "$PY" ] || { echo "错误：找不到 $PY（请先在本机装好 PersonalBrain）"; exit 1; }
ARCH="$(uname -m)"
if [ "$ARCH" != "arm64" ]; then
  echo "警告：当前机器是 $ARCH；离线包里的 Ollama 运行时和 wheels 只适配本机架构，目标机必须同架构。"
fi

mkdir -p "$OUT/wheels" "$OUT/ollama-bin" "$OUT/models"

echo "==> [1/5] 打包纯净代码包（不含个人记忆/密钥/模型权重）..."
"$PB/pack-share.sh" "$OUT/PersonalBrain-Share.zip"

echo "==> [2/5] 下载 Python 依赖 wheels（目标机 Python 需同小版本：$("$PY" -V 2>&1 | awk '{print $2}')）..."
"$PY" -m pip download -q -d "$OUT/wheels" "openviking==0.6.0" fastapi uvicorn mcp cryptography

echo "==> [3/5] 复制 Ollama 运行时（$(du -sh "$PB/bin" 2>/dev/null | cut -f1)）..."
rm -rf "$OUT/ollama-bin"; mkdir -p "$OUT/ollama-bin"
ditto "$PB/bin" "$OUT/ollama-bin"

echo "==> [4/5] 复制本地模型 bge-m3 + qwen2.5:3b（$(du -sh "$HOME/.ollama/models" 2>/dev/null | cut -f1)）..."
if [ -d "$HOME/.ollama/models" ]; then
  rm -rf "$OUT/models"; mkdir -p "$OUT/models"
  ditto "$HOME/.ollama/models" "$OUT/models"
else
  echo "    警告：本机 ~/.ollama/models 不存在，跳过（目标机需自备模型）"
fi

cat > "$OUT/离线安装说明.txt" <<'TXT'
PersonalBrain 离线安装（目标机：内网 / 无外网 macOS）

前提：
  1) 目标机为 Apple Silicon（uname -m = arm64）——本离线包按打包机架构制作；
  2) 目标机有 Python 3.11+（推荐 3.13）。没有的话，先在能联网的地方下载 python.org 的
     macOS 安装包带过来安装；或目标机已装 WorkBuddy 国际版——安装脚本会自动用它自带的 Python。

步骤（把整个 PersonalBrain-Offline 目录拷到目标机，例如 ~/PersonalBrain-Offline）：
  cd ~
  unzip ~/PersonalBrain-Offline/PersonalBrain-Share.zip -d ~/PersonalBrain-Kit
  bash ~/PersonalBrain-Kit/PersonalBrain/install.sh --offline-bundle ~/PersonalBrain-Offline

说明：
  - 全程不联网：pip 用 wheels/ 离线安装；Ollama 运行时取 ollama-bin/；模型从 models/ 复制到 ~/.ollama/models。
  - 安装完在 WorkBuddy 连接器管理页 → 自定义连接器 → 对 personalbrain 点 Trust；
    看板：~/PersonalBrain-Kit/PersonalBrain/bin/pb-dashboard
  - 数据目录在目标机自己的 ~/Library/Application Support/PersonalBrain/v01/，是一套全新空白记忆库，
    不包含打包机的任何记忆与密钥。
TXT

echo "==> [5/5] 完成：$OUT（$(du -sh "$OUT" | cut -f1)）"
echo "    下一步：把 $OUT 整个目录拷到目标机，按其中的 离线安装说明.txt 操作。"
