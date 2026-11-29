ROSEHAVEN FORUM TAG SETUP + SAFE INDEX FORMAT PATCH
November 25, 2026

LATEST PREVIEW:
- Old 7 forum-type destination errors are resolved in the reviewed patch.
- Eight advertising forums require a tag for each new post. The publication
  JSON intentionally does not guess tag IDs. Configure the real tags below.
- This revision also eliminates the Moderators & Administrators index
  Markdown-splitting warning while keeping all 634 message keys and contents.

INSTALL (overlay ZIP only; not a complete bot)
1. Stop Rosy with Ctrl+C in the PowerShell window running the bot.
2. Save this ZIP file anywhere on your PC.
3. In PowerShell, use a file picker to locate the saved ZIP:

   Add-Type -AssemblyName System.Windows.Forms
   $p = New-Object System.Windows.Forms.OpenFileDialog
   $p.Filter = 'ZIP files (*.zip)|*.zip'
   if ($p.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { throw 'No ZIP selected' }
   Expand-Archive -LiteralPath $p.FileName -DestinationPath "$env:USERPROFILE\RosehavenBot" -Force
   cd "$env:USERPROFILE\RosehavenBot"
   py -m pip install -r requirements.txt

4. Configure the 8 required advertising forum tags interactively:

   py scripts\configure_forum_tags.py

   The script reads available tags from Discord through the bot's .env token,
   shows names and IDs, and asks which should be applied. It asks for one
   final confirmation before updating the full publication JSON.
   No Discord channels/tags are created or changed by the script.
   If no suitable tag exists for a forum, create one manually in Discord.

   Optional inspection only: py scripts\configure_forum_tags.py --list
   To change choices later: py scripts\configure_forum_tags.py --reconfigure

5. Start the bot:

   py main.py

SINGLE-DOCUMENT TEST
- Discord: /publish_preview
- file: upload from
      C:\Users\trego\RosehavenBot\publication\rosehaven_publication_full_from_live_policies.json
- channel: policies_moderation_tiers
- phase: content
- Expected: 19 substantive messages, 0 blocking issues

FOR THE FULL SERVER:
- Repeat /publish_preview with channel blank and phase=all only after the
  tag helper has updated the JSON. Watch for any live permission errors.
- Publish content destination by destination, then navigation, then master,
  as described in publication/rosehaven_publication_publish_order.txt.
- /publish sends REAL messages; /publish_preview does not.

SAFETY
- The ZIP does NOT contain main.py, .env, QOTD/art data or saved publication_state.
- No bot token or user secrets are logged or embedded in this patch.
- This revision retains source policy text, channel IDs, 634 planned message
  keys, and write-once state compatibility. It adds one local-only setup script.
- Live tag metadata has not been queried from this environment. Selection
  must be made on the user's machine using the live Discord API.
