#!/usr/bin/env bash
# Let Rosy resolve any custom emoji name (not only :rh...: ones) on the VPS.
# Patches rosehaven_core.py and rosehaven_extension.py in place, so local
# uncommitted edits are kept. Backs up first, restores on any failed check,
# then restarts Rosy in tmux "Rosy".
set -euo pipefail
R="$HOME/repos/Rosy"
BRANCH="rosehaven/any-emoji"
PY="$HOME/.pyenv/versions/3.12.16/bin/python"
cd "$R"

rosy_pids() {
  for p in /proc/[0-9]*; do
    [ "$(readlink "$p/cwd" 2>/dev/null)" = "$R" ] || continue
    grep -q python "$p/comm" 2>/dev/null || continue
    tr '\0' ' ' < "$p/cmdline" 2>/dev/null | grep -q 'main.py' && echo "${p#/proc/}"
  done
  return 0
}

git fetch -q personal "$BRANCH"
REF="personal/$BRANCH"
echo "update: $(git rev-parse --short "$REF")"
B="$HOME/rosy-backups/$(date +%Y%m%d-%H%M%S)-any-emoji"
mkdir -p "$B"
cp -p rosehaven_core.py rosehaven_extension.py "$B"/
echo "Backup: $B"
restore() {
  echo "Check failed, restoring the backup..."
  cp -p "$B"/rosehaven_core.py "$B"/rosehaven_extension.py .
  echo "Restored. Rosy was not restarted."
  exit 1
}
git show "$REF:scripts/apply_any_emoji.py" > scripts/apply_any_emoji.py
"$PY" scripts/apply_any_emoji.py "$R" || restore
grep -q "ROSY-ANY-EMOJI" rosehaven_core.py || restore
grep -q "ROSY-ANY-EMOJI" rosehaven_extension.py || restore
"$PY" -m py_compile rosehaven_core.py rosehaven_extension.py || restore
"$PY" -c "
import rosehaven_core as c, rosehaven_extension
n = c.custom_emoji_names(':MythOSPremium: :rhredrose: <:Kept:1> \\\\:plain:')
assert n == {'MythOSPremium', 'rhredrose'}, n
print('emoji check ok:', sorted(n))
" || restore
rm -f rosehaven_core.backup-*-any-emoji.py rosehaven_extension.backup-*-any-emoji.py

tmux kill-session -t Rosy 2>/dev/null || true
for _ in $(seq 20); do [ -z "$(rosy_pids)" ] && break; sleep 1; done
[ -z "$(rosy_pids)" ] || { echo "STOP: Rosy still running ($(rosy_pids)); files are updated, restart by hand."; exit 1; }
mkdir -p "$HOME/rosy-logs"
tmux new-session -d -s Rosy -c "$R" "\"$PY\" main.py 2>&1 | tee -a \"$HOME/rosy-logs/rosy.log\""
sleep 12
echo "Rosy processes now: $(rosy_pids | wc -l) (should be 1)"
grep -E "Publish safety installed|Synced [0-9]+ slash commands" "$HOME/rosy-logs/rosy.log" | tail -n 2 || true
echo "DONE"
