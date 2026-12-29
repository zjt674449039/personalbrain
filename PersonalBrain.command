#!/bin/bash
set -eu
cd "$(dirname "$0")"
if [ -d "$HOME/.workbuddy-ai/binaries/node/versions" ]; then
  WB_NODE="$(ls -1d "$HOME/.workbuddy-ai/binaries/node/versions/"*/bin 2>/dev/null | tail -n 1 || true)"
  [ -n "$WB_NODE" ] && export PATH="$WB_NODE:$PATH"
fi
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
export NODE_TLS_REJECT_UNAUTHORIZED=1
pb() { PersonalBrain/.arm64/bin/python -E -s PersonalBrain/brain.py "$@"; }
if [ $# -gt 0 ]; then pb "$@"; exit; fi
while true; do
  printf '\nPersonalBrain · 当前项目\n1  启动 Claude Code\n2  启动 Codex（本地原生模型）\n3  搜索记忆\n4  用 ID 追根溯源（支持记忆卡 m... 与事件）\n5  查看状态\n6  暂停记录与召回\n7  恢复记录与召回\n8  运行隔离自检\n9  按 ID 归档（不删除原文）\nr  恢复归档\n10 安装/修复后台服务（launchd）\n11 立即整理记忆（压缩/聚类/版本）\n12 重建本地索引\n13 打开本地运行看板（带鉴权 Token）\n14 创建全量安全热备份\n0  退出\n'
  read -r -p '选择：' choice || exit 0
  case "$choice" in
    1) PersonalBrain/bin/pb-claude || printf '客户端已退出，请留意上方提示。\n';;
    2) PersonalBrain/bin/pb-codex || printf '客户端已退出，请留意上方提示。\n';;
    3) read -r -p '关键词：' q; pb search "$q";;
    4) read -r -p '记忆或事件 ID：' q; pb trace "$q";;
    5) pb status;;
    6) pb pause; pb status;;
    7) pb resume; pb status;;
    8) PersonalBrain/.arm64/bin/python -E -s PersonalBrain/check.py;;
    9) read -r -p '归档 ID：' q; pb forget "$q";;
    r) read -r -p '恢复 ID：' q; pb restore "$q";;
    10) PersonalBrain/services.sh || open PersonalBrain/runtime/PBInstaller.app;;
    11) pb consolidate;;
    12) pb rebuild;;
    13) TOK="$(cat "$HOME/Library/Application Support/PersonalBrain/v01/dashboard.token" 2>/dev/null || true)"; open "http://127.0.0.1:8765/?token=$TOK";;
    14) pb backup;;
    0) exit 0;;
  esac
done
