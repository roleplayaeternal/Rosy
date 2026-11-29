# Rosehaven + Amity: one Discord bot process

This is a merge of two existing codebases into **one** `main.py` entry point:

- Rosehaven guild configuration export/import, safe preview/apply, channel management, and resumable policy JSON publishing.
- Amity's approved daily Question of the Day (QOTD) and monthly art prompts, publishing through its original Discord webhooks and X Community.

The Amity automation is an **integrated service**, NOT a second `discord.Client` or second login. One process uses `DISCORD_BOT_TOKEN` for Rosehaven; the webhook URLs decide where QOTD/art messages appear. The admin slash commands can optionally be registered in another guild.

## Start from PyCharm / Windows

**This is the private, preconfigured distribution.** The `.env` file already
contains the new Discord bot token supplied for this project, the two authorized
user IDs, and the original QOTD/art webhook and X credentials. There is no
need to run the Amity migration script or provide additional tokens. Keep this
archive and `.env` private.

Use Python 3.12 or newer. Open the extracted folder in PyCharm, using the project
root as the working directory. In the Terminal:

```powershell
py -m pip install -r requirements.txt
py main.py
```

**Do not copy `.env.example` over the included `.env`.** The included `.env`
uses `AMITY_ENABLED=true` and `DRY_RUN=true` initially. The integrated QOTD/art
scheduler and slash commands are active, but live QOTD/art sends are disabled
for testing. Check `/status`, `/preview-qotd`, and `/preview-art`. When ready
to send QOTD/art to X and the original configured Discord webhooks, set
`DRY_RUN=false` in `.env` and restart. The scheduler can publish due jobs
immediately after startup.

This is **one bot connection**; there is no second Amity bot process to run.
Stop the original QOTD/art bot if it is still running to avoid duplicates.
The user reported no prior posts, so no posting-state migration is needed.

### Existing Amity Docker state

The original Amity Compose service used a named volume `qotd_art_bot_state`, mounted at `/app/state`. Extract its current `state.json` before stopping/discarding that volume, then put a copy in `amity_engagement/state/state.json`. The **Docker Compose project prefix can change the actual volume name**, so use `docker volume ls` to identify your deployment's actual named volume. If there was no prior successful post, an empty state file can be created automatically; do not create one if you need to retain posting history.

### Docker alternative

```bash
docker compose up -d --build
docker compose logs -f rosehaven-amity-bot
```

The merged Compose file runs **one** service and bind-mounts `publication_state/`, `exports/`, and `amity_engagement/state/` so both systems keep their data across rebuilds. Set up `.env` before using Compose. Secrets are passed at runtime and excluded from the built image.

## Slash commands

| Rosehaven (configured guild) | Amity (configured command guild; allowlisted users only) |
| --- | --- |
| `/export_ids` | `/status` |
| `/import_preview`, `/import_apply` | `/preview-qotd`, `/preview-art` |
| `/publish_preview`, `/publish` | `/post-qotd`, `/force-qotd`, `/post-art` |
| `/publish_status`, `/publish_pause`, `/publish_resume`, `/publish_bind`, `/publish_reconcile`, `/publish_links` | |
| `/channels_preview`, `/channels_apply` | |

The Rosehaven commands still require the configured guild and administrator permission. Amity commands require explicit inclusion in `DISCORD_ALLOWED_USER_IDS`, regardless of administrator status; `/status` and previews are ephemeral. If `AMITY_COMMAND_GUILD_ID` differs from `DISCORD_GUILD_ID`, the same bot application **must be invited/installed in both guilds**. The QOTD/art webhook posts still go to their configured URLs, irrespective of admin-command guild.

## Schedules and behavior

The original QOTD/art schedule was preserved: QOTD daily **12:00 America/Chicago**, art package on the **first of every month at 10:00 America/Chicago**, with a check every 60 seconds. The scheduler catches up when starting after its scheduled time. `/force-qotd` posts today's daily job early; `/post-qotd` and `/post-art` use the same saved idempotency state. An async lock now serializes manual vs scheduled publishing for each job type within this one process. If DRY_RUN=true, X/Discord sends are suppressed, but original publishing logic is exercised.

X art-prompt posts (including the thread header, monthly prompt, and each trend prompt) automatically use `#artmoots #art #drawing`. Daily QOTD posts are unchanged.

Content remains in `amity_engagement/content/` with 365 worldbuilding QOTDs, 365 character QOTDs, and 12 monthly art prompts. The separate QOTD state is `amity_engagement/state/state.json`. The original source's X `X_CLIENT_ID`, `X_CLIENT_SECRET`, `X_BEARER_TOKEN` are intentionally omitted because the current publisher uses the X OAuth 1.0a keys only.

## Rosehaven publication data

Upload `publication/rosehaven_publication_full_from_live_policies.json` to `/publish_preview` first, then publish by the destination and phase specified in `publication/rosehaven_publication_publish_order.txt`. The JSON contains the 9 planned YAGPDB checkpoints in advertising forums and Server Info, with `publish_bind` and `publish_resume` for manual steps. Keep the **same JSON** between phases. Forum thread creation uses its configured forum ID; it does not select forum destinations by channel name.

Saved per-message links, jobs, and forum-thread IDs live in `publication_state/`, separately from Amity's state. Preserve this folder when upgrading. The merged publisher is now **write-once**: rerunning an unchanged message skips it without editing, and changed content for an existing message ID stops the job with an error rather than altering or duplicating that message. Publish the ordered content/navigation phases to ensure all links are resolved before sending. Corrections to an already posted message require a separate, explicitly planned procedure. See `publication/rosehaven_publication_publish_order.txt`.

## Verification

From project root:

```bash
python -m pytest -q tests
python scripts/validate_content.py
python scripts/preview_schedule.py 2026-11-21 --days 7
```

These checks do not post to Discord or X. Use `/publish_preview` before live Rosehaven publishing. Live Discord permissions, OAuth credentials, webhook delivery, and scheduled network posting must be verified in the deployed environment.

## Security

**This private distribution intentionally includes `.env` with the supplied new bot token and the earlier X/webhook credentials, as requested.** Do not upload this ZIP, `.env`, or its contents to public repositories or channels. `.env` is excluded by `.gitignore` and `.dockerignore` from ordinary source/image publishing.

## New bot checklist

1. Discord Developer Portal → this new application → Bot: enable **Server Members Intent**. `main.py` requests member access for configuration export; Message Content Intent is not requested.
2. Install the new bot in the Rosehaven server with **bot** and **applications.commands** scopes. Grant View Channels, Send Messages, Read Message History, Create Public Threads, Send Messages in Threads, Manage Threads, and relevant management permissions for config updates.
3. The private ZIP already contains `.env` populated with the new bot token, original X/webhook configuration, guild ID, and authorized user IDs. Do not overwrite it with `.env.example`.
4. Install dependencies and run `main.py` in PyCharm. Test `/status`, `/preview-qotd`, and `/preview-art` while `DRY_RUN=true`.
5. Set `DRY_RUN=false` and restart only when ready for scheduled live QOTD/art posting. Daily QOTD and monthly art jobs use separate webhook destinations. X art messages include `#artmoots #art #drawing`.
6. Upload the publication JSON to `/publish_preview`, then use `/publish` according to the included publication order. Publishing docs is always an explicit action, unaffected by the QOTD dry-run flag.

The original QOTD/art subsystem was previously named Amity. The name in module paths is retained for compatibility; it is not a separate running bot.
