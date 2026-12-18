# Rosehaven access security update

The separately delivered private Apps Script package contains the complete replacement for the existing Rosehaven Access Portal. Preserve its URL, existing Script Properties and original forms/documents. If the new portal hasn't been deployed yet, follow the README.md inside that package to set it up. This revision includes the previously delivered private HTML viewer and the requested rose-colored theme.

The Rosy integration is built into the existing main.py access worker. After the GitHub update is merged:

1. Enable file storage by adding ROSE_AUDIT_ENABLED=true to /home/aeternal/repos/Rosy/.env. Keep existing ROSE_GATE_URL and ROSE_GATE_KEY. Records are kept until removed on request (see "Removing a person's records" below); ROSE_AUDIT_RETENTION_DAYS is no longer used.
2. Attach to the existing Rosy tmux session with tmux attach -t Rosy. Stop its Python process with Ctrl+C, then update and restart it:

       cd /home/aeternal/repos/Rosy &&
       git pull --ff-only origin main &&
       "$HOME/.pyenv/versions/3.12.16/bin/python" main.py

   Detach with Ctrl+B then D. No Docker or sudo is needed.

3. Replace the six Apps Script files with those in the private package and deploy a new version using the same /exec URL. After you update the privacy policy, set ACCESS_AUDIT_ENABLED=true. No IP URL is required for standard account visit tracking.
4. To add IP tracking, see the optional HTTPS proxy instructions in the private package README.md. The native listener defaults to 127.0.0.1:8788. Until a working public HTTPS proxy is configured, leave ROSE_AUDIT_ENDPOINT_URL and ROSE_AUDIT_PROXY_KEY unset.

Local files persist in rosehaven_security/. account_profiles.json contains unique profiles, per-resource counters, unique hashed network and browser identifiers, correlation flags, and temporary deduplication receipts. identifier.key is the secret that makes those hashes stable. Keep both files private. No SQL or external database server is required.

A match is a review lead, not proof of an alternate account; no automatic ban or staff ping is generated.

## Discord delivery handoff (staff applications and appeals)

The portal saves every submission to the private intake sheet first. When the Apps Script property `DISCORD_DELIVERY_VIA_ROSY=true` is set, the portal hands the finished Discord payloads to Rosy in its signed bridge reply, and Rosy posts them from the VPS (`rosy_delivery.py`).

- One checkpoint per submission in `rosehaven_delivery/` (ids, counters and Discord message ids only; no webhook URLs or answers). A re-sent submission never creates a second thread, message, poll or ping.
- HTTP 429 (including Cloudflare HTML blocks) is retried. 5xx, timeouts and a step that was in flight when Rosy stopped become "manual" and are never resent. The portal marks those rows "Review delivery manually".
- The handoff is OFF by default; Apps Script delivers to Discord itself. To use it, set `ROSE_DELIVERY_ENABLED=true` in `.env` and `DISCORD_DELIVERY_VIA_ROSY=true` in Script Properties. `ROSE_DELIVERY_DIR` overrides the checkpoint folder.

Rosy refuses to start a second copy from the same folder (`.rosy.lock`). Synthetic tests: `python gate/test_delivery.py`.

## Removing a person's records

Security records are never deleted automatically. To remove one person's records on request, run this on the VPS (Rosy can stay running):

    cd /home/aeternal/repos/Rosy && "$HOME/.pyenv/versions/3.12.16/bin/python" rose_forget.py <discord-id>

It shows what is stored (usernames, first/last seen, counts, number of alt-review flags; never hashes), then asks you to type the ID again before removing it. `--check` only shows; `--yes` skips the prompt. It removes the account's profile, every potential-alt flag that names it, and pending receipts. Alerts already posted in Discord are not affected; delete those in Discord.
