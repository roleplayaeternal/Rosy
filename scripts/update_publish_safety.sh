#!/usr/bin/env bash
# Update an already-installed publish-safety to the latest branch version.
# Only replaces files this feature owns (rosy_publish_safety.py and its patcher)
# and adds any missing hooks to rosehaven_extension.py. Backs up first.
set -euo pipefail
R="$HOME/repos/Rosy"
BRANCH="rosehaven/publish-safety"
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
grep -q "ROSY-PUBLISH-SAFETY" rosehaven_extension.py || { echo "STOP: publish safety is not installed yet; run install_publish_safety.sh"; exit 1; }
echo "update: $(git rev-parse --short "$REF")"
B="$HOME/rosy-backups/$(date +%Y%m%d-%H%M%S)-publish-safety-update"
mkdir -p "$B"
cp -p rosehaven_extension.py rosy_publish_safety.py scripts/apply_publish_safety.py "$B"/
echo "Backup: $B"
restore() {
  echo "Check failed, restoring the backup..."
  cp -p "$B"/rosehaven_extension.py "$B"/rosy_publish_safety.py .
  cp -p "$B"/apply_publish_safety.py scripts/
  echo "Restored. Rosy was not restarted."
  exit 1
}
git show "$REF:rosy_publish_safety.py" > rosy_publish_safety.py
git show "$REF:scripts/apply_publish_safety.py" > scripts/apply_publish_safety.py
"$PY" scripts/apply_publish_safety.py rosehaven_extension.py || true
grep -q "ROSY-AUTO-BIND" rosehaven_extension.py || restore
"$PY" -m py_compile rosy_publish_safety.py rosehaven_extension.py || restore
"$PY" -c "import rosy_publish_safety, rosehaven_extension; print('imports ok')" || restore

tmux kill-session -t Rosy 2>/dev/null || true
for _ in $(seq 20); do [ -z "$(rosy_pids)" ] && break; sleep 1; done
[ -z "$(rosy_pids)" ] || { echo "STOP: Rosy still running ($(rosy_pids)); files are updated, restart by hand."; exit 1; }
mkdir -p "$HOME/rosy-logs"
tmux new-session -d -s Rosy -c "$R" "\"$PY\" main.py 2>&1 | tee -a \"$HOME/rosy-logs/rosy.log\""
sleep 12
echo "Rosy processes now: $(rosy_pids | wc -l) (should be 1)"
grep -E "Publish safety installed|Synced [0-9]+ slash commands" "$HOME/rosy-logs/rosy.log" | tail -n 2 || true
echo "DONE"
