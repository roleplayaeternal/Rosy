# Rosehaven access security update

The Apps Script files in gate/ are a complete replacement for the existing Rosehaven Access Portal. Preserve its URL, existing Script Properties and original forms/documents. If the new portal hasn't been deployed yet, follow gate/README.md to set it up. This revision includes the previously delivered private HTML viewer and the requested rose-colored theme.

The Rosy integration is built into the existing main.py access worker. After the GitHub update is merged and Docker is recovered on Nexus:

1. Enable file storage by adding ROSE_AUDIT_ENABLED=true to /home/aeternal/repos/Rosy/.env. Keep existing ROSE_GATE_URL and ROSE_GATE_KEY. Optional ROSE_AUDIT_RETENTION_DAYS=90 sets the retention period in days.
2. Run:

       cd /home/aeternal/repos/Rosy &&
       git pull --ff-only origin main &&
       docker compose up -d --build --force-recreate rosehaven-amity-bot &&
       docker compose logs --tail=60 rosehaven-amity-bot

3. Replace the six Apps Script files with those in gate/ and deploy a new version using the same /exec URL. After you update the privacy policy, set ACCESS_AUDIT_ENABLED=true. No IP URL is required for standard account visit tracking.
4. To add IP tracking, see the optional HTTPS proxy instructions in gate/README.md. Until a working public HTTPS proxy is configured, leave ROSE_AUDIT_ENDPOINT_URL and ROSE_AUDIT_PROXY_KEY unset.

Local files persist in rosehaven_security/. account_profiles.json contains unique profiles, per-resource counters, unique hashed network and browser identifiers, correlation flags, and temporary deduplication receipts. identifier.key is the secret that makes those hashes stable. Keep both files private. No SQL or external database server is required.

A match is a review lead, not proof of an alternate account; no automatic ban or staff ping is generated.
