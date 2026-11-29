ROSEHAVEN FORUM-AWARE PUBLICATION FIX / REVIEWED EDITION
November 25, 2026

CONTENTS (overlay only, does not include the complete bot)
  rosehaven_core.py
  rosehaven_extension.py
  requirements.txt
  publication/rosehaven_publication_example.json
  publication/rosehaven_publication_full_from_live_policies.json
  publication/rosehaven_publication_publish_order.txt
  tests/test_rosehaven_auto_destinations.py
  ROSEHAVEN_PATCH_README.txt

WHAT CHANGED
1. Seven policy/staff destinations can publish into existing text channels,
   existing threads, or forum posts without changing server channel types.
2. Each policy forum selector is a separate documentation thread; the six
   staff manuals use separate forum posts if their destination is a forum.
3. Existing IDs and original publication wording, assets and 634-message plan
   are preserved. Publishing remains resumable and write-once.
4. Corrected a false permission blocker: creating a forum post requires
   Send Messages, not Create Public Threads. Replies need Send Messages in
   Threads. Existing staff-channel privacy validation stays intact.
5. Updated the generic example JSON to demonstrate type:auto. The example
   contains PLACEHOLDER Discord IDs; do not use it to publish Rosehaven.
6. Added Windows tzdata dependency so fresh installations work on Windows.
7. Expanded the publication order with forum-specific instructions.

INSTALL
- Download this ZIP from ChatGPT and save it on your PC.
- Stop the currently running Rosy bot with Ctrl+C.
- Open PowerShell, and use the Open File picker to select this ZIP:
    Add-Type -AssemblyName System.Windows.Forms
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    $dialog.Filter = 'Zip archives (*.zip)|*.zip'
    if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { throw 'No ZIP selected' }
    Expand-Archive -LiteralPath $dialog.FileName -DestinationPath "$env:USERPROFILE\RosehavenBot" -Force
    Set-Location "$env:USERPROFILE\RosehavenBot"
    py -m pip install -r requirements.txt
    py main.py

- The ZIP has no main.py, .env, tokens, QOTD content or publication_state.
  It replaces only the listed code, publication files and dependencies.
- You must upload the NEW full publication JSON from the installed folder
  when running /publish_preview and /publish. Discord uploads are not
  updated automatically when local files change.

SAFE FIRST TEST
  Discord: /publish_preview
  file: upload publication/rosehaven_publication_full_from_live_policies.json
  channel: policies_moderation_tiers
  phase: content
  Expected selected substantive messages: 19

Review the report's actual Discord destination type, mandatory tag checks,
permissions and zero blocking errors before sending real messages. If the
preview fails, DO NOT call /publish. Share its errors instead.

LIMITATIONS
- 634-message plan passes offline structural validation. The 16-step content,
  navigation, then master publication sequence has no unresolved internal
  link dependencies in offline simulation.
- One nonblocking warning: long Moderators & Administrators index split.
- Live Discord API behavior, channel IDs, permission settings and image URLs
  were not verified. No live Discord posts were made.
