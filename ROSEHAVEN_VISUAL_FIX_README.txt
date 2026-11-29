ROSEHAVEN DOCUMENTATION - HEADER / FOOTER / DIVIDER / EMOJI FIX
Revision 2026-11-25

WHAT WAS FIXED
- 130 new divider image blocks, one immediately before every ## heading.
- New divider art URL from the supplied attachment ID.
- Header/footer images correctly paired for the named policies/staff manuals.
- Footer art displayed after document navigation and credits.
- Decorative backticks removed from headings; linked title text now renders
  as ordinary Discord Markdown rather than literal code.
- Rosehaven custom emoji :rh...: names converted to real Discord emoji markup.
  Missing emoji names block preview; no raw placeholder is knowingly posted.
- Embed Links permission checked wherever image URL blocks are published.
- All 21 resources have footer artwork. Content paragraphs are otherwise retained.
- Full plan: 753 messages, 0 compilation issues, 0 compilation warnings.
- Moderation Tiers only: 27 content + 1 index + 1 footer = 29 messages.

INSTALLATION
1. Stop the Discord bot (Ctrl+C).
2. Download this ZIP and overlay it onto C:\Users\trego\RosehavenBot.
   Use Expand-Archive with the ZIP's ACTUAL saved path, not an assumed download path.
3. From that folder, run:
      py scripts\apply_visual_update.py --dry-run
      py scripts\apply_visual_update.py
   This patches your EXISTING publication JSON and backs it up. Forum tag IDs
   and policy body text are preserved; .env and publication_state are untouched.
4. If you have already published the old Moderation Tiers test, inspect the
   cleanup instructions below. Otherwise skip to step 5.
5. Start the bot: py main.py
6. Upload your LIVE full JSON from publication\rosehaven_publication_full_from_live_policies.json
   using /publish_preview channel=policies_moderation_tiers phase=all.
   Expect 29 messages, 0 blocking issues, correct guild emoji resolution.
7. Publish with exactly those settings if the preview passes and you are ready
   to create an actual Discord post.

ALREADY-PUBLISHED MALFORMED MODERATION TIERS
- Discord cannot insert divider messages in between messages already sent.
- Stop the bot before resetting local publication bookkeeping.
- Preview: py scripts\rebuild_single_document.py --resource moderation-tiers
- Apply:   py scripts\rebuild_single_document.py --resource moderation-tiers --apply
- Type "REBUILD moderation-tiers" at the prompt to authorize a targeted reset.
- It creates a registry backup and refuses when other documents are published.
- It DOES NOT remove the existing Discord post. Keep that post until the new
  correct post is verified, then delete/archive the old one MANUALLY.
- Existing job logs remain. Do not manipulate publication_state files by hand.

IMPORTANT PHASE BEHAVIOR
- phase=content only posts substantive content: NO index or footer.
- phase=navigation posts link indexes and footers after content exists.
- phase=all for one self-contained moderation document does both in order.
- Many other documents contain cross-document URL placeholders and require
  their dependencies to have been published in the documented order.

TAG CONFIGURATION
- Eight advertising forums require real forum tags. If unconfigured, run:
      py scripts\configure_forum_tags.py
- This tag helper is retained in this ZIP from the prior patch. Do not invent
  tag IDs. The visual update does NOT erase existing selected tag IDs.

ARTWORK AVAILABILITY
- Asset links use Discord CDN attachment paths without short-lived media proxy
  signatures. Their actual delivery could not be validated offline.
- When verifying the new post, check header/footer/divider embeds and the
  clickable title hyperlink. Enable the bot's Embed Links permission if denied.

CONTENTS
- rosehaven_core.py, rosehaven_extension.py
- publication/rosehaven_publication_example.json
- publication/rosehaven_publication_publish_order.txt
- publication/rosehaven_publication_visual_reference.json (inspection only)
- scripts/apply_visual_update.py
- scripts/rebuild_single_document.py
- scripts/configure_forum_tags.py
- relevant offline regression tests
- this readme

No token, .env, main.py, QOTD content/state, or publication_state files included.
