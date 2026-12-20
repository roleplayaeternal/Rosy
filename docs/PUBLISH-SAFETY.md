# Publish safety, posted-link ledger and full server export

## /publish now asks before touching earlier work

Before a job is created, Rosy checks the pass you uploaded against its saved
records and against Discord. If it finds anything from an earlier run, it
replies with a summary, attaches a full report, and shows buttons:

| Button | What happens |
| --- | --- |
| **Continue** | Keep everything and publish as before. Saved posts that match are reused. |
| **Overwrite** | Back up and clear this pass's records (messages, section links, forum thread mappings), retire unfinished jobs for it, then publish fresh copies. Old posts stay on Discord. |
| **Overwrite + delete old posts** | Same, but first delete Rosy's old posts for this pass: the forum threads Rosy created and Rosy's messages. A second button confirms the exact counts. Only Rosy-authored messages and Rosy-created threads are deleted. |
| **Cancel** | Nothing changes. |

What the check finds:

- saved posts that are unchanged, have different text, or were deleted
- saved forum threads that were deleted, or that have **a thread mapping with no
  starter record** (the "reconcile before resuming" error)
- **old Rosy posts that are not in the records**: Rosy-created forum threads with
  the same title as one this pass would create, and Rosy messages in this pass's
  channels/threads (typical after `/publish_reset`, which never deletes posts)
- unfinished earlier jobs for the same pass
- messages in other passes that link into this pass

If nothing is found, publishing starts straight away as before.
Every overwrite writes a backup folder in `publication_state/backups/overwrite-*`
with the old registry, ledger, retired jobs, the check report and an
`overwritten-*.json` archive of every removed link.

## Posted-link ledger and /publish_export

Every message Rosy posts is also written to `publication_state/posted-ledger.json`,
grouped by pass (the uploaded file name, or `source.pass_id` if the JSON sets one).

- Passes keep their links when other passes are published or overwritten, so the
  links can be pulled into later passes and exported at any time.
- Overwriting a pass archives and erases that pass's entries.
- `/publish_reset` archives the whole ledger into the reset backup and starts it empty.
- `/publish_export [pass_name]` downloads JSON (per-document link lists and forum
  threads) and CSV (one row per message) for one pass or all passes.

## /server_export_everything

Starts a full background export of the server:

- every category and channel, with **channel descriptions (topics)**, slowmode, NSFW
- **forum channels**: guidelines, tags, required-tag flag, default reaction, sort and layout
- every **thread**: active and archived, public, announcement and **private threads**
- every **forum post**, with its starter message
- message history (default: all; set `message_limit`), plus emoji images

Rosy sends a private note when it finishes. Download with
`/server_export_status export_id:<id>`. The ZIP contains `content-index.md`
(readable tree of categories > channels > threads with descriptions and tags),
`content-index.json`, `template.json` and the raw JSON pages under `archive/`.
Large exports are saved on the VPS under
`server_manager_state/<guild>/exports/<id>/` if Discord cannot attach them.

### Message text from other people

Discord only gives bots the text of other people's messages with the privileged
**Message Content Intent**. Without it, the export still saves everything else
(and Rosy's own posts in full), but other people's message text is blank. To turn it on:

1. Discord Developer Portal > your Rosy application > **Bot** > enable **Message Content Intent**.
2. Add `ROSY_MESSAGE_CONTENT_INTENT=true` to Rosy's `.env` and restart Rosy.

Do step 1 before step 2, or Discord refuses Rosy's connection.

## Checkpoint links are found automatically

At a checkpoint that needs a message link (for example the YAGPDB age
verification button in Server Info), post the YAGPDB message and run
`/publish_resume`. Rosy looks in that channel for the one bot message posted
after its own last post and links it for you. `/publish_bind` is only needed if
there is no such message or more than one.
