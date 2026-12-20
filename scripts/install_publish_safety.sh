#!/usr/bin/env bash
# Install the publish-safety + full-export update on the VPS.
# Keeps uncommitted local edits: rosehaven_extension.py is patched in place by
# scripts/apply_publish_safety.py; other files come in as a patch that must
# apply cleanly. Everything is backed up first and restored if a check fails.
set -euo pipefail
R="$HOME/repos/Rosy"
BRANCH="rosehaven/publish-safety"
BASE="1b0d118"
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
echo "VPS HEAD: $(git rev-parse --short HEAD)   update: $(git rev-parse --short "$REF")"
if grep -q "ROSY-PUBLISH-SAFETY" rosehaven_extension.py; then
  echo "STOP: publish safety is already installed; nothing changed."; exit 1
fi
for f in main.py rosy_server_manager.py; do
  git diff --quiet HEAD -- "$f" || { echo "STOP: $f has local edits; nothing changed."; exit 1; }
done

TS="$(date +%Y%m%d-%H%M%S)"
B="$HOME/rosy-backups/$TS-publish-safety"
mkdir -p "$B"
cp -p main.py rosy_server_manager.py rosehaven_extension.py rosehaven_core.py "$B"/
[ -f publication_state/published-links.json ] && cp -p publication_state/published-links.json "$B"/
git diff "$BASE" "$REF" -- . ':(exclude)rosehaven_extension.py' > "$B/publish-safety.patch"
git apply --check "$B/publish-safety.patch" || { echo "STOP: update does not apply cleanly; nothing changed. Backup: $B"; exit 1; }
echo "Backup: $B"

restore() {
  echo "Check failed, restoring the backup..."
  cp -p "$B"/main.py "$B"/rosy_server_manager.py "$B"/rosehaven_extension.py "$B"/rosehaven_core.py .
  rm -f rosy_publish_safety.py scripts/apply_publish_safety.py tests/test_publish_safety.py \
        tests/test_content_index.py docs/PUBLISH-SAFETY.md
  echo "Restored. Rosy was not restarted."
  exit 1
}

git apply "$B/publish-safety.patch"
"$PY" scripts/apply_publish_safety.py rosehaven_extension.py || restore
"$PY" -m py_compile main.py rosy_server_manager.py rosy_publish_safety.py rosehaven_extension.py || restore
"$PY" -c "import rosy_publish_safety, rosy_server_manager, rosehaven_extension; print('imports ok')" || restore

tmux kill-session -t Rosy 2>/dev/null || true
for _ in $(seq 20); do [ -z "$(rosy_pids)" ] && break; sleep 1; done
[ -z "$(rosy_pids)" ] || { echo "STOP: Rosy still running ($(rosy_pids)); files are updated, restart by hand."; exit 1; }
mkdir -p "$HOME/rosy-logs"
tmux new-session -d -s Rosy -c "$R" "\"$PY\" main.py 2>&1 | tee -a \"$HOME/rosy-logs/rosy.log\""
sleep 12
echo "Rosy processes now: $(rosy_pids | wc -l) (should be 1)"
grep -E "Publish safety installed|Synced [0-9]+ slash commands|Traceback|Error" "$HOME/rosy-logs/rosy.log" | tail -n 5 || true
echo "DONE"
