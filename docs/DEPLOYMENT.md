# Deployment and GitHub setup

## 1. Required configuration

Copy `.env.example` to `.env`. Set `DISCORD_BOT_TOKEN` for the **Rosy** bot and verify `DISCORD_GUILD_ID`. Keep the `.env` file on the server only; never upload it to GitHub.

The private publication JSON is intentionally excluded from the public repository; it must be copied to the server separately. It includes Discord destination IDs and links but may omit configured forum-tag selections. If your server requires tags on forum posts, copy the current live JSON from the Windows installation before deploying, or use `python scripts/configure_forum_tags.py` after configuring `.env`. This configuration script reads live forum metadata and writes only after confirmation.

### Important: move runtime state when changing hosts

The following directories are excluded from GitHub intentionally:

- `publication_state/` — saved links, job IDs, resumes, and backups.
- `exports/` — server configuration exports.
- `amity_engagement/state/` — QOTD and art idempotency state.

To **continue** a live publication, copy these from the old machine to the server before starting it. To **start over**, ensure you have removed test posts and run `/publish_reset confirm: RESET` after starting the bot (it makes a backup of local publisher records but does not remove Discord posts). Do **not** run the same bot on your PC and server simultaneously.

## 2. Deploy with Docker Compose on a Linux VPS

```bash
git clone https://github.com/roleplayaeternal/Rosy.git
cd Rosy
cp .env.example .env
# Edit .env with a text editor; do not store secrets in Git.
python3 scripts/check_publication.py
docker compose up -d --build
docker compose logs -f rosehaven-amity-bot
```

`python3 scripts/check_publication.py` uses only standard-library modules and the bundled publisher core, so it can be used without installing the bot dependencies first.

To upgrade the bot, stop it, back up `.env`, `publication_state/` and `amity_engagement/state/`, then run:

```bash
docker compose down
git pull --ff-only
docker compose up -d --build
```

Do not automatically overwrite your locally configured publication JSON during upgrades unless you have preserved the forum tag IDs. For deployments managed through Git, consider keeping a local copy of the configured manifest outside the repository, and copying it back after code updates.

### Hosted container platforms

Use a long-running **worker** service rather than an HTTP-only free web service. Configure all secrets in the host's environment/secret manager. Attach persistent disk storage for `publication_state/` and `amity_engagement/state/`, otherwise jobs and posting history can be lost on redeployment. This repository does not include a host-specific auto-deploy action because no server/hosting credentials were supplied.

## 3. Publisher controls

- `/publish_preview`: preview the complete plan first (`channel: ALL`, `phase: all`).
- `/publish`: start publication. Checkpoint notifications include context and mention the initiating administrator when possible.
- `/publish_bind`: supply the YAGPDB message URL at a pause; job IDs and keys are optional when unambiguous.
- `/publish_resume`: resume a paused publication without a job ID when unambiguous.
- `/publish_status`: inspect the current/last applicable job.
- `/publish_reset confirm: RESET`: backs up and clears publication records; administrator only, does not remove Discord posts, does not erase channel-operation history, refuses while publication is running.

**Note:** `channel: ALL` uses the JSON's defined posting order. The private manifest is not checked in; the example is only a schema reference. Live Discord permissions and configured forum tags must be verified before publishing.

## 4. GitHub repository

Source: https://github.com/roleplayaeternal/Rosy. The repository is public. Keep production `.env`, private publication manifest and runtime state outside Git. To include restricted documents, switch the repo to private first.
