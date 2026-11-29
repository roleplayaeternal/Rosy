ROSEHAVEN — ISO & OFFERING / COMMISSIONS MERGE
25 November 2026

CONTENTS
- scripts/merge_commissions_into_iso.py — local, idempotent manifest updater
- scripts/commission_section_source.json — original Commissions policy text for insertion
- Rosehaven-ISO-Commissions-Full.json — reference copy of the complete updated publication JSON
- YAGPDB-CC274-ISO-Commission-Merged.txt — proposed replacement for CC #274 Response 1
- YAGPDB-CC274-Changes.patch — exact text diff from the Nov 20 YAGPDB export

WHAT CHANGED
- Full former standalone Commissions forum rules now appear as a distinct
  COMMISSION RULES heading INSIDE the ISO & Offering document, immediately
  after PAID OFFERS and before SAFETY, with the correct divider.
- Existing Community Policies Paid Work and Commissions section stays intact.
- No Commissions forum destination, standalone resource, or separate
  yagpdb_commissions_post checkpoint remains.
- ISO & Offering retains a SINGLE YAGPDB checkpoint (yagpdb_iso_offering_post),
  now explicitly including commission information.
- The CC #274 proposed replacement merges the former commission-only sticky
  message content into the ISO & Offering message and removes the dead
  separate-Commissions branch from that custom command. The old commissions
  forum ID was not selected in CC #274's dashboard channel settings in the
  Nov 20 exported configuration, so no dashboard channel setting changes
  were necessary for that CC.

INSTALL THE JSON UPDATER (recommended; preserves local forum tag selections)
1. Stop the bot with Ctrl+C.
2. Download the ZIP in ChatGPT.
3. Extract the ZIP into C:\Users\trego\RosehavenBot using the PowerShell file
   picker command supplied in ChatGPT (or use Extract All manually).
4. Run:

   cd "C:\Users\trego\RosehavenBot"
   py scripts\merge_commissions_into_iso.py --dry-run
   py scripts\merge_commissions_into_iso.py

The updater makes a timestamped backup of your local publication JSON,
retains your existing forum tags and other destinations, and never touches
.env, publication_state, or the Discord server. It accepts both the old
visual manifest (which still has Commissions) and the previous no-commissions
manifest. Running it twice does not add duplicate sections.

YAGPDB CC #274 (separate manual dashboard step)
The YAGPDB command is NOT changed by editing publication JSON. The attached
CC #274 text was adapted from the November 20, 2026 custom-command export.

- Open your current CC #274 in the YAGPDB dashboard, save a copy of its live
  response text and compare it against the exported November 20 version.
- If your live CC has not changed, replace Response 1 with the supplied text.
  Otherwise apply only the changes in the .patch file to your current CC.
- Do not overwrite a more recent working custom command without reviewing it.
- This patch is NOT live-tested against YAGPDB. Test ISO advertising/limits
  after saving and keep a rollback copy.
- The separate commission YAGPDB link must NOT be bound to the publisher.
  At the ISO checkpoint, bind only the new/correct ISO YAGPDB information post.

TEST THE ENTIRE PUBLISHER
- Run py main.py from the bot directory.
- In Discord: /publish_preview, upload the UPDATED local publication JSON,
  channel=ALL, phase=all.
- Check 0 blocking errors, then run /publish using the same file/parameters.
- This version compiles to 748 messages, 20 resources, 15 destinations and 8
  manual/YAGPDB pause checkpoints in offline tests. Live Discord/YAGPDB
  publishing has not been tested.
- If ISO & Offering has already been published, the insertion requires a
  managed rebuild of that resource; Discord cannot insert messages earlier
  in an existing post. Do not reset all registry state unless you really
  intend to rebuild all published materials.
