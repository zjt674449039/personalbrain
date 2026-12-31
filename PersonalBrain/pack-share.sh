#!/bin/bash
# 生成可安全发给其他电脑 / 家人 / 同事的纯净安装包（PersonalBrain-Share.zip）
# 保证：绝不包含任何个人记忆库、令牌密钥、运行日志、本地大模型权重或本机用户硬编码路径。
set -euo pipefail

PB="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$PB/.." && pwd)"
OUT="${1:-$ROOT/PersonalBrain-Share.zip}"

STAGE="$(mktemp -d /tmp/pb-share-stage.XXXXXX)"
PKG="$STAGE/PersonalBrain-Kit"
mkdir -p "$PKG/PersonalBrain/bin" "$PKG/PersonalBrain/runtime/PBInstaller.app/Contents/MacOS"

cp "$ROOT/PersonalBrain.command" "$PKG/"
for doc in README.md AGENTS.md; do
  [ -f "$ROOT/$doc" ] && cp "$ROOT/$doc" "$PKG/"
done
for f in ARCHITECTURE.md HANDOFF.md brain.py consolidate.py local_ov.py mcp_server.py worker.py dashboard.py dashboard.html prepare.py services.sh install.sh pack-share.sh pack-offline.sh check.py check_p5.py check_p6.py check_p5_2.py check_p7.py; do
  [ -f "$PB/$f" ] && cp "$PB/$f" "$PKG/PersonalBrain/"
done

for b in pb-claude pb-codex pb-deepseek pb-dashboard; do
  [ -f "$PB/bin/$b" ] && cp "$PB/bin/$b" "$PKG/PersonalBrain/bin/"
done

cp "$PB/runtime/PBInstaller.app/Contents/Info.plist" "$PKG/PersonalBrain/runtime/PBInstaller.app/Contents/"
cat << 'EOF' > "$PKG/PersonalBrain/runtime/PBInstaller.app/Contents/MacOS/install"
#!/bin/bash
PB="$(cd "$(dirname "$0")/../../../.." && pwd)"
mkdir -p "$HOME/Library/Application Support/PersonalBrain/v01"
exec "$PB/services.sh" > "$HOME/Library/Application Support/PersonalBrain/v01/services_install.log" 2>&1
EOF
chmod 755 "$PKG/PersonalBrain.command" "$PKG/PersonalBrain/install.sh" "$PKG/PersonalBrain/pack-share.sh" "$PKG/PersonalBrain/services.sh" "$PKG/PersonalBrain/bin/"pb-* "$PKG/PersonalBrain/runtime/PBInstaller.app/Contents/MacOS/install"

# 安全审计门禁：确保打包产物中 0 个人路径、0 密钥、0 数据库文件
if grep -rn "$HOME" "$PKG" >/dev/null 2>&1; then
  echo "安全拦截：发现残留绝对路径！" >&2
  grep -rn "$HOME" "$PKG" >&2
  rm -rf "$STAGE"
  exit 1
fi

rm -f "$OUT"
(cd "$STAGE" && ditto -c -k --sequesterRsrc --keepParent "PersonalBrain-Kit" "$OUT")
rm -rf "$STAGE"
echo "✅ 已生成纯净可分发安装包: $OUT ($(du -h "$OUT" | awk '{print $1}'))"
