#!/bin/bash
# Register / refresh the PersonalBrain launchd user services.
# Can be run from Terminal, or via `open PersonalBrain/runtime/PBInstaller.app`
# (LaunchServices runs it outside the WorkBuddy sandbox, where launchctl works).
set -u
PB="$(cd "$(dirname "$0")" && pwd)"
U="$(id -u)"
NAMES="ollama ov sync dashboard worker"
RETIRED="ollama-vlm ollama-chat bridge"
"$PB/.arm64/bin/python" -E -s "$PB/prepare.py"

# Remove retired services (old multi-instance Ollama and the Codex Responses bridge).
for n in $RETIRED; do
  launchctl bootout "gui/$U/local.personalbrain.$n" >/dev/null 2>&1 || true
  rm -f "$HOME/Library/LaunchAgents/local.personalbrain.$n.plist" "$PB/runtime/local.personalbrain.$n.plist"
done

for n in $NAMES; do
  cp "$PB/runtime/local.personalbrain.$n.plist" "$HOME/Library/LaunchAgents/"
  chmod 600 "$HOME/Library/LaunchAgents/local.personalbrain.$n.plist"
  launchctl bootout "gui/$U/local.personalbrain.$n" >/dev/null 2>&1 || true
done

# Wait until old instances are fully torn down (uvicorn/OpenViking can take a few seconds).
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  left=0
  for n in $NAMES $RETIRED; do
    if launchctl print "gui/$U/local.personalbrain.$n" >/dev/null 2>&1; then left=1; fi
  done
  [ "$left" -eq 0 ] && break
  /bin/sleep 1
done

fail=0
for n in $NAMES; do
  ok=0
  for try in 1 2 3 4 5; do
    if launchctl bootstrap "gui/$U" "$HOME/Library/LaunchAgents/local.personalbrain.$n.plist" >/dev/null 2>&1; then ok=1; break; fi
    /bin/sleep 1
  done
  if [ "$ok" -eq 1 ]; then echo "registered local.personalbrain.$n"; else echo "FAILED local.personalbrain.$n"; fail=1; fi
done
echo "done: ollama(11434 native arm64, embed+chat+vlm) ov(1933) dashboard(8765) worker sync(60s)"
exit "$fail"
