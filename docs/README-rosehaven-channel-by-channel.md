> COMBINED BUILD NOTE (2026-11-21): The integrated Rosehaven + Amity package is WRITE-ONCE. Earlier descriptions below of automatic in-place editing are outdated. A repeated identical block is skipped; changed content for an existing published block raises an error and is never edited or reposted. See ../README.md for the current behavior.

# Rosehaven JSON-driven Discord publisher — PyCharm integration

This is a **non-destructive extension** of your existing discord.py configuration export/import bot. The existing `/export_ids`, `/import_preview`, and `/import_apply` code stays in place. The added functionality lives in two independent Python modules and uses JSON supplied by you or another AI. **There is no DOCX-to-JSON converter in this release.**

## Install in PyCharm

1. Unzip `rosehaven-json-publisher.zip` into **the same folder** as your existing Discord bot `.py` file. Keep `rosehaven_extension.py` and `rosehaven_core.py` there.
2. In the **existing bot script**, add these two lines **near the bottom, before** `if __name__ == "__main__":` and its `client.run(...)` call:

   ```python
   from rosehaven_extension import register_rosehaven
   register_rosehaven(client, GUILD_ID)
   ```

   `client` is your already-existing `ExportClient` instance and `GUILD_ID` is your existing configured numeric Discord server ID. Do **not** create a second bot or replace the original exporter/importer.
3. In PyCharm's **Terminal**, using your project's interpreter, run:

   ```powershell
   python -m pip install --upgrade "discord.py>=2.6,<3" python-dotenv
   ```

4. Restart the existing bot with PyCharm's **Run** control. The extension registers commands on the same `client.tree` before the bot syncs slash commands.
5. The bot requires **Send Messages, View Channels, Read Message History, Manage Threads** for publishing; **Manage Channels** for channel creation/deletion; and **Manage Messages/Manage Threads** for relevant pinning. The bot must have access to private staff destinations. Slash commands require a guild administrator.

## New slash commands

| Command | Purpose |
| --- | --- |
| `/publish_preview file:<json> channel:<key-or-ID> phase:<phase>` | Preview one channel/forum/thread destination (or all, if omitted) without sending |
| `/publish file:<json> channel:<key-or-ID> phase:<phase>` | Publish one chosen destination or all; returns a resumable job ID |
| `/publish_status job_id:<id>` | Show message progress, checkpoint status, and errors |
| `/publish_pause` | Stop the active publisher after the current operation |
| `/publish_resume job_id:<id>` | Continue after a manual YAGPDB step or bot restart |
| `/publish_bind job_id:<id> key:<name> message_url:<url>` | Save the link produced manually at a pause checkpoint |
| `/publish_reconcile job_id:<id> message_url:<url>` | Recover an uncertain sent message after a crash without posting a duplicate |
| `/publish_links` | Export a JSON registry of **all message IDs/URLs, header anchors, and created forum-thread IDs** |
| `/channels_preview file:<json> operation_id:<id>` | Preview one named create/delete operation or the complete file |
| `/channels_apply file:<json> operation_id:<id>` | Apply one named operation or a batch; deletion requires explicit confirmation |

The old configuration commands remain unaffected.

## NEW: Publish one channel at a time

Keep **one complete JSON publication manifest** containing all Rosehaven resources. Supply the optional `channel` argument when running `/publish_preview` or `/publish`; the bot posts **only** the resources assigned to that destination, not all channels. You can use either the JSON key under `destinations` (recommended) or the numeric Discord channel/forum/thread ID.

Examples of selections with the bundled example JSON:

```text
/publish_preview  file:rosehaven_publication_example.json  channel:policies  phase:all
/publish          file:rosehaven_publication_example.json  channel:policies  phase:all
/publish          file:rosehaven_publication_example.json  channel:roleplay_rules  phase:content
/publish          file:rosehaven_publication_example.json  channel:345678901234567890  phase:navigation
/publish          file:rosehaven_publication_example.json  channel:server_info  phase:master
```

The actual Discord UI provides **separate fields** for `file`, `channel`, and `phase`; these examples show which values go in them. Upload the **same complete JSON** each time. Leaving `channel` blank preserves the old **all-channel** behavior. If you enter a forum's parent ID, **all JSON destinations under that forum** are selected; enter a specific destination key to publish only one dedicated rules thread there.

### `phase` choices

| Phase | What is published | Recommended use |
| --- | --- | --- |
| `all` (default) | Substantive content + that channel's indexes + that channel's footers; also the master index **if its destination is selected** | A self-contained channel when its cross-channel dependencies already exist |
| `content` | Only title/banner/heading/body/divider messages and manual pause checkpoints | First pass through channels in the deployment guide's dependency order |
| `navigation` | Only automatically generated tab indexes and separate footer blocks for that channel | Second pass after all substantive messages have stable URLs |
| `master` | Only the global master index, if assigned to the selected destination | Final pass, after all policy and guide resources have been published |

**For the full Rosehaven collection**, follow your deployment guide: run `phase:content` on each destination in dependency order, run `phase:navigation` on each destination to create local indexes/footers, then run `phase:master` for the Server Info directory destination. For a self-contained, dependency-free channel you can simply run `phase:all` once. If a message references a resource that has not been published yet, preview reports its missing anchor and **nothing is posted** by that job.

### Link registry and safe updates

All single-channel jobs share the same existing `publication_state/published-links.json`. **You do not need to upload that registry** each time. `/publish_links` exports the combined URLs from all completed and in-progress channel jobs. Existing block IDs cause in-place edits rather than duplicate posts when the published message structure is unchanged.

The job saves its `channel` and `phase`, so `/publish_resume job_id:<id>` resumes **only that original channel and phase**, even after a restart. Manual YAGPDB checkpoints are preserved when that channel is selected; use `/publish_bind`, followed by `/publish_resume`, as before.

**Discord cannot insert a message above existing newer posts.** If a previously completed resource gains additional heading/body messages after its index or footer has already been posted, the bot blocks the structural insertion. Edits that preserve existing block IDs and message chunks are supported. To add an entirely new section in the middle, use a fresh channel/thread or carry out a carefully planned rebuild rather than silently corrupting the display order.

### Creating or deleting just one channel

For channel-creation/deletion JSON, use the stable `id` of an entry under `channel_operations`:

```text
/channels_preview file:rosehaven_channel_operations_example.json operation_id:create-reference-channel
/channels_apply   file:rosehaven_channel_operations_example.json operation_id:create-reference-channel
```

To target a deletion operation, you can also supply its existing numeric `channel_id`. Omit `operation_id` to use the old batch behavior; `max_ops:1` processes the next uncompleted operation. **Deletion still requires `confirm:"DELETE"` inside the JSON and `confirm_deletions:true` on `/channels_apply`**. Single-operation and batch runs share the same persisted checkpoints.

## JSON format

See `rosehaven_publication_example.json` for a complete *format demonstration*. **Its guild/channel IDs, URLs, and policy paragraphs are placeholders, not live deployment data. Replace them before using `/publish`.**

The manifest contains:

- `schema_version`: `1`
- `guild_id`: your numeric Discord server ID as a string
- `settings`: `message_character_limit` (500–2,000; default **1,900**) and `message_delay_seconds` (0.5–60; default **3**)
- `assets`: named HTTP(S) banner/divider-image URLs
- `external_links`: known, existing URLs such as a real ban appeal form
- `manual_links`: names of URLs that will be supplied when a human operates YAGPDB
- `destinations`: named Discord channels/threads/forums
- `resources`: **ordered** documentation tabs, each with exact Discord Markdown message blocks
- `master_index`: optional global index, always published last

### Destinations

A destination can point to:

```json
"policies": { "type": "channel", "channel_id": "234567890123456789" }
```

Or an existing thread:

```json
"forum_rules": { "type": "thread", "thread_id": "345678901234567890" }
```

Or a forum where the bot creates a **single dedicated pinned documentation thread**:

```json
"forum_rules": {
  "type": "forum",
  "forum_id": "456789012345678901",
  "create_thread": { "name": "Forum Rules", "pin": true, "tag_ids": [] }
}
```

A new forum thread's starter message is the first substantive JSON block for that resource, **not an extra blank post**. The newly created thread ID is persisted immediately. To use an existing forum thread with an explicit parent, set `"type":"forum"`, `"forum_id":...`, `"thread_id":...` instead of `create_thread`.

### Message blocks

Use stable lowercase `id` values. Never regenerate or reorder their IDs merely because wording changes. Each resource must have `id`, `title`, `destination`, optional `audience` (`public`/`staff`), `make_index`, and a `blocks` array.

| Block `type` | Fields | Behavior |
| --- | --- | --- |
| `title` | `id`, `text` | Publishes the exact styled/Unicode Discord Markdown as a separate message |
| `heading` | `id`, `text`, `index_label`, optional `in_index:false` | Publishes each `#`, `##`, or `###` heading in its **own** message; generates a header anchor |
| `body` / `text` | `id`, `text` | Splits long bodies at **full paragraph** boundaries (`\n\n`), never above configured limit; exceptionally long individual paragraphs split at natural whitespace |
| `image` / `divider` | `id`, `asset` | Posts the configured image URL as a separate message |
| `pause` | `id`, `message`, optional `binds` | Saves progress and stops; run your YAGPDB command and `/publish_resume` |

**Markdown is passed to Discord verbatim.** The JSON is not interpreted as a Word document, and Discord Markdown heading syntax is not inferred from plain text. The AI generating the manifest must tag each heading as a `heading` block, preserve custom emojis/Unicode/formatting, and use paragraph breaks within body blocks. Large blocks are split conservatively; complex code-fence or nested Markdown should be broken into separate blocks manually.

To make a Unicode heading link to a banner, author the title text explicitly:

```json
{
  "type": "title", "id": "title",
  "text": "# > :rhredrose: ***__[𝙍𝙤𝙨𝙚𝙝𝙖𝙫𝙚𝙣]({{asset:red_banner}})__*** :rhredrose:"
}
```

Then place an `image` block using `red_banner` directly after the title. Use `divider` blocks between sections. To link a footer back to its completed index, place the `{{url:resource-id.index}}` reference in a **footer** block (not substantive content).

### Internal links and indexes

For a resource `moderation-tiers` with heading block `tier-zero`, the publisher records:

- `{{url:moderation-tiers}}`: the first message of the resource
- `{{url:moderation-tiers.tier-zero}}`: the heading message itself
- `{{url:moderation-tiers.index}}`: the generated index message (available only after all substantive resources are published)
- `{{asset:red_divider}}`: configured divider image URL
- `{{external:ban_appeal_form}}`: configured external URL
- `{{manual:yagpdb_roleplay_post}}`: URL registered at the manual checkpoint

Use references directly inside original Discord Markdown, e.g.:

```json
"text": "Read the [Moderation Tiers]({{url:moderation-tiers}}) before proceeding."
```

The JSON compiler checks **every internal link** before publishing: a substantive message cannot link to a future message; unknown references and empty `[text]()` links are blocking errors. Keep all custom Markdown in the JSON, not in a separate DOCX. Discord's underlying API still imposes its maximum message length. Using `message_character_limit:1900` gives headroom for links and Unicode.

Set `"make_index": true` and give each `heading` an `index_label` (clean text without Discord formatting) to generate a **single** index. Subheadings you do not want in the top-level index should use `"in_index": false`. The bot posts **all substantive resource messages first**, then **tab indexes**, then **navigation footers**, then **the global master index**. This follows the supplied Rosehaven deployment instructions. `Server Info` and `Full Staff Index` should not be given extra indexes unless your document calls for them.

For footers, add a separate `footer` array to each resource:

```json
"footer": [
  { "id": "back", "type": "text",
    "text": "[Back to index]({{url:moderation-tiers.index}})" }
]
```

The master index's `include_staff:false` excludes staff-only resources. `include_staff:true` requires that the chosen master-index destination **not be visible to @everyone**; public document directories should not expose private staff manual links. The bot checks the destination's @everyone visibility before starting.

### YAGPDB handoff

Put this block **exactly where the human command must happen**:

```json
{
  "id": "yagpdb-checkpoint",
  "type": "pause",
  "message": "Run the relevant YAGPDB roleplay setup command, then continue.",
  "binds": ["yagpdb_roleplay_post"]
}
```

Declare `"manual_links":["yagpdb_roleplay_post"]` at the manifest root if a later message references the bot's post. When `/publish_status` shows **paused**, execute YAGPDB manually. If its post is to be referenced, use `/publish_bind` with the saved job ID, the binding key, and **the actual Discord message URL** from that command; then `/publish_resume`. If no manual message URL is needed, omit `binds` and simply resume.

A manual link must not be referenced before its checkpoint. Bindings are job-specific, so an updated deployment will require a fresh manual handoff if it contains that checkpoint.

### Deployment phase order

The publication engine uses the exact order of `resources[]` as the substantive dependency order. When another AI converts Rosehaven Usage Policies, instruct it to use the **supplied Pasted text deployment guide**: Moderation Tiers; Partnerships and Advertising; Artists; All-Ages RP Server Ads; 18+ RP Server Ads; 18+ Personal RP Ads; All-Ages Personal RP Ads; Non-English Servers; ISO & Offering; Non-RP Advertising; Advertising Thread Guide; Community Policies; Terms/Privacy; Ironworks Oversight; Manager; Moderator; Ambassador; Community Team; Union Representative; Staff Overview; Full Staff Index; Server Info; Getting the Most out of Rosehaven. **No first-pass indexes or navigation footers** belong inside `blocks[]`.

The AI should resolve missing links to `{{url:...}}`, `{{external:...}}`, or existing `<#channel_id>` references and preserve all existing wording. It must not invent destinations or leave empty `[text]()` placeholders.

### Publishing and recovery

1. Save the fully authored JSON and run `/publish_preview` first, optionally selecting `channel` and `phase`. Fix errors and review the destination/security report.
2. Use `/publish` with **the same JSON, channel, and phase**, record the returned job ID, and check `/publish_status` as needed.
3. The bot sends at the configured delay, saves each successfully sent message link to `publication_state/published-links.json`, and persists each job under `publication_state/jobs/`.
4. After completion (or during deployment), use `/publish_links` to obtain a `.json` file with the **IDs and permalinks of every message, section heading, resource, forum thread, index, and master index**.
5. If the bot or PyCharm is restarted, use `/publish_resume` with the saved job ID. If a send might have completed immediately before a crash, the bot tries to match the message against recent history. If it cannot establish what happened safely, it blocks and allows `/publish_reconcile` with the actual message URL.

**Updating previously published documentation:** if a new import uses the same stable block IDs, destination IDs, and message chunk layout, the bot edits its original messages in place and preserves their permalinks. If edits require extra messages, remove chunks, or move an existing message to a different channel, the bot **refuses an in-place reorder**, because Discord cannot insert messages between earlier posts. Use fresh channels/threads or manually plan the replacement; do not delete earlier linked messages without accounting for their URLs. Out-of-band edits to a bot-authored message are detected and not silently overwritten.

### Channel/category creation and deletion

See `rosehaven_channel_operations_example.json`. This is a **separate explicit operation**; `/publish` never deletes channels or creates arbitrary extra channels from this list. You can put `channel_operations` in the same JSON as your publication (or in its own file) and run `/channels_preview` followed by `/channels_apply`. Copy created IDs from the result report into publication `destinations` before publishing.

Supported creation types: `category`, `text`, `forum`, `voice`, `stage`. Each `create` entry needs `action`, `type`, and `name`, plus optional `category_id`, `topic`, `position`, permissions, tags, and relevant settings. For permissions, use named `allow` and `deny` flag arrays on each role/member target.

Deletion requires **both** `"confirm":"DELETE"` in the JSON **and** `/channels_apply confirm_deletions:true`. The bot refuses deletion if `expected_name` / `expected_type` does not match the current channel. Nonempty categories require `allow_nonempty_category:true`; a channel already holding publisher-managed messages requires `allow_delete_published:true`. These actions are irreversible and can break saved message permalinks.

`/channels_apply` uses short batches and checkpoints successful operations under `publication_state/executed-channel-operations.json`. If PyCharm crashes during a channel creation, a `pending` record is deliberately left for manual investigation rather than blindly creating a duplicate.

## Limits and important safeguards

- **No DOCX conversion or Discord message extraction** is performed by the extension; all publishable text comes from your imported JSON.
- The bot never creates hyperlinks for unresolved destinations, and never invents missing banner URLs, external forms, or forum posts.
- Staff/public destinations must have correct Discord permissions; a simple @everyone visibility check is not a substitute for a complete permission audit.
- Private messages and message attachments are not part of the JSON publication engine; `image` blocks post hosted image URLs.
- Discord rate limits are handled by discord.py; a 3-second delay reduces burst traffic but cannot guarantee that no 429 responses occur.
- The publication state directory may contain confidential staff documentation. Protect that directory appropriately on Windows and back up its JSON registry.
- Only the administrator invoking these slash commands can see their command responses, but publication messages are sent to the **specified Discord channels**.
- The example JSON is a schema demonstration, **not** a conversion of the 109-page Rosehaven Usage Policies document.
- Offline tests exist in `rosehaven_tests/`; run `python -m pytest rosehaven_tests` if pytest is installed. **A full live Discord deployment has not been performed.** Test in a private channel before publishing to production.
