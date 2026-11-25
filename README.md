# Rosehaven Discord Bot

Source code for the Rosehaven Discord bot: Discord guild configuration export/import, a resumable policy/documentation publisher, and the integrated Amity QOTD/art scheduler.

This repository was assembled from Rosehaven project files available on **2026-11-25**. It is **not** a live clone of the user’s Windows PyCharm folder. Compare any subsequent local edits before replacing a running deployment.

## Features

- Guild configuration export and controlled import with preview.
- Forum-aware publication from a private publication manifest (not included in this public repository), including square opening art, horizontal banners, section dividers, index dividers and footer art.
- `/publish_preview`, `/publish`, checkpoint notification, `/publish_bind` and `/publish_resume` with automatic job selection when unambiguous.
- **`/publish_reset confirm: RESET`**: administrator-only backup and reset of publisher records without deleting Discord posts or channel-operation history.
- Channel operation preview/apply commands.
- Optional Amity QOTD/art integration (off by default) with persisted posting state.
- Docker image and Compose configuration for a long-running server.

## Quick start (Windows / Python)

Use Python 3.12 or newer.

```powershell
py -m pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env and enter your own DISCORD_BOT_TOKEN.
py scripts/check_publication.py
py main.py
```

Use `/publish_preview` in Discord before any live publication. Set `channel: ALL` and `phase: all` for the ordered complete plan. When paused, complete the YAGPDB step, run `/publish_bind` with the message URL, and then `/publish_resume`.

**Forum tags:** The real publication manifest is **not checked in** because it includes internal policies and staff guidelines. Copy it privately to `publication/rosehaven_publication_full_from_live_policies.json` on your deployment machine; do not commit it. The included `publication/rosehaven_publication_example.json` is an example only. If your forum requires tags, run `py scripts/configure_forum_tags.py` on the deployed machine. Replacing a working manifest without copying those selections can make the full preview fail.

## Deploy to a VPS

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for Docker Compose, persisted state, safe upgrades and backups. GitHub stores the source; it does not run the Discord bot continuously.

```bash
cp .env.example .env
# Add DISCORD_BOT_TOKEN and review settings in .env.
docker compose up -d --build
docker compose logs -f rosehaven-amity-bot
```

The Compose file mounts `publication_state`, `exports` and Amity state so a rebuild does not erase publishing progress. Run **one instance only**. Before switching from Windows to the server, migrate publication-state files from the live installation if you intend to continue an active publication.

## GitHub

This repository is **public**. Never commit `.env`, bot tokens, webhook URLs, X secrets, raw exports, or saved publication-state files. The `.gitignore` excludes common local secrets and state.

Canonical repository: https://github.com/roleplayaeternal/Rosy. Do not check in operational state, restricted staff documentation, or credentials.

## Testing

```bash
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q tests
python scripts/check_publication.py
```

Offline tests do not send to Discord or X; a live `/publish_preview` is still required for channel permissions, forum tags, custom emojis and link resolution.

**Source limitations:** The optional Amity integration comes from the last available integrated project bundle; review its schedule/environment settings against your current deployment before enabling it. The YAGPDB CC #274 code lives in YAGPDB, not in this Python bot; you must manage that command separately.

## Public-source scope

The internal staff/policies publication JSON, YAGPDB command exports, forum tag choices, stored messages, job IDs and raw guild exports are deliberately **excluded**. The bot can run with its `.env` configured, but complete documentation publication requires the private manifest copied to the host. To publish the private content to the same GitHub repository, first change its visibility to **private**.
