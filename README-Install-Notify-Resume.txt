ROSEHAVEN: PUBLISHER NOTIFICATIONS, ONE-COMMAND RESUME, AND VISUAL ORDER FIX
November 25, 2026

This is an offline-tested update, not a live change to your Discord bot.

WHAT CHANGES
- Rosy saves which administrator and command channel started each publication.
- At a YAGPDB checkpoint, requested pause, error, blocked send, or completion,
  Rosy mentions that administrator in the invoking Discord channel, shows the
  exact resource/step and publication cursor, and includes the last-posted link
  when available. If posting there fails, Rosy tries to DM the administrator.
- /publish_resume now accepts an OPTIONAL job_id. With one eligible job created
  by the invoking admin, /publish_resume works with no arguments, even after a
  bot restart. If multiple unfinished jobs exist, Rosy asks for an explicit ID.
- /publish_status accepts an OPTIONAL job_id and finds the newest owned job.
- /publish_bind accepts message_url as its only required argument; for a single
  binding at the paused checkpoint it infers both key and job ID. Manual key and
  job_id remain available as optional parameters.
- Long preflight errors are shortened, so Discord does not reject a response
  for exceeding its 2000 UTF-16 character limit.
- All 20 hero images are placed as the first message in each resource. The
  styled title follows immediately. The first major heading does not have a
  divider above it; dividers before later ## sections remain.
- Severity & Mercy's mitigating and aggravating factor lists become Markdown
  bullets. Its supplied updated tiers.png image URL becomes the first artwork.
- Angle-bracketed Markdown link wrappers ](<https://...>) become ](https://...).
- ISO & Offering includes the former Commissions rules and ONE existing YAGPDB
  checkpoint; no standalone Commissions destination is published.

HOW TO INSTALL (STOP ROSY FIRST USING CTRL+C)
1. Extract this ZIP INTO the existing bot folder:
       C:\Users\trego\RosehavenBot
   Overwrite rosehaven_extension.py and rosehaven_core.py. The archive includes
   no .env, tokens, registry state, or file at the LIVE publication JSON path.

2. In PowerShell:
       cd "C:\Users\trego\RosehavenBot"
       py scripts\merge_commissions_into_iso.py --dry-run
       py scripts\merge_commissions_into_iso.py
       py scripts\fix_visual_layout.py --dry-run
       py scripts\fix_visual_layout.py

   Both updaters save backups, operate on your local publication JSON, and
   preserve its configured forum tag IDs. Run the merge first; it is idempotent.

3. OPTIONAL FULL RESET FOR THIS TEST RUN (ONLY IF YOU WANT TO START FROM SCRATCH):
       $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
       if (Test-Path ".\publication_state") {
           Rename-Item -Path ".\publication_state" -NewName "publication_state.backup-$stamp"
       }
       New-Item -ItemType Directory -Path ".\publication_state" -Force | Out-Null

   This assumes the DEFAULT publication_state folder. The old state is moved to
   a timestamped backup, not destroyed. IMPORTANT: it DOES NOT DELETE Discord
   forum posts! Delete/archive the bad trial forum threads manually, or you
   will create duplicate documentation posts.

4. Restart:
       py main.py
   Allow the bot to sync the updated slash commands.

5. In the ADMIN-ONLY Discord channel where you want to get pinged, use:
       /publish_preview
       file: <attach latest publication/rosehaven_publication_full_from_live_policies.json>
       channel: ALL
       phase: all
   Expected OFFLINE counts: 20 resources, 728 messages, 8 manual checkpoints.
   The server can still report live permission, forum-tag, or emoji issues.
   DO NOT /publish until the live preview reports zero errors.

6. Start publication:
       /publish
       file: <same updated JSON>
       channel: ALL
       phase: all

WHEN ROSY PAUSES
- It pings you in the channel that invoked /publish, showing the resource,
  step, reason, needed link and last posted Discord message link.
- Perform the YAGPDB step it specifies.
- Link the YAGPDB message:
       /publish_bind message_url:<PASTE-DISCORD-MESSAGE-LINK>
  key and job_id are OPTIONAL when there is only one unambiguous paused job.
- Resume without copying the job ID:
       /publish_resume
- Status (job ID optional):
       /publish_status
- DO NOT start a second /publish to resume. Use /publish_resume.

ADDITIONAL NOTES
- A full phase:all publication sends all substantive content first, then
  indexes and footers, then the master directory. Because these navigation
  links depend on earlier published messages, an index may not appear right
  below a newly created forum post until the full content stage finishes.
- The original wrong forum posts must be removed separately; resetting the
  registry alone does not delete them. Existing posts can never have new
  messages inserted earlier in their Discord timeline.
- Source images are Discord CDN URLs. Their live accessibility and visual
  rendering still need to be checked after posting.
- The updated publisher was offline-tested, not deployed to your bot.
- If the invoking channel does not permit Rosy to send messages, it tries DM;
  Discord user notification preferences can still suppress push alerts.
- Do not call the OLD scripts/apply_visual_update.py after this update; that
  legacy formatter would reintroduce dividers above first ## headings.

ARCHIVE FILES
    rosehaven_extension.py          publisher and slash command changes
    rosehaven_core.py               matching compiler version
    scripts/merge_commissions_into_iso.py
    scripts/commission_section_source.json
    scripts/fix_visual_layout.py
    reference/Rosehaven-ISO-Visual-Full.json   reference only; DO NOT replace
                                              local JSON or you may lose tags
    tests/test_*.py                offline regression tests

VALIDATED: 44 offline tests passed; latest complete plan compiles with zero
structural issues/warnings. No live Discord or YAGPDB changes were made.
