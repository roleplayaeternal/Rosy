# Rosehaven Discord access

Create a new standalone project at https://script.google.com with only trusted editors. Add Code.gs, Appeals.gs and Recruitment.gs as script files and View.html as an HTML file named View. Enable manifest editing under Project Settings and replace appsscript.json. Do not upload test files. Use a dedicated Google account limited to these files if possible. The web app runs as its owner.

1. Keep the handbook copy and member policy document Restricted and grant the deploying account read access. Default banned-user copy: 1W5A4gzp_7aV9M6oM8DfZ-KLFdozRMqeTIV4-t4B-0f0. Set HANDBOOK_ID to override. Set POLICY_ID to the private member document ID. Old public copies remain accessible until separately restricted.
2. Deploy > New deployment > Web app > Execute as Me > Anyone. Authorize and copy the /exec URL. In Rosy's Discord Developer Portal OAuth2 settings add exactly that URL as a redirect, without query string. Rosy needs Ban Members in Rosehaven for ban checks.
3. In Apps Script Project Settings > Script properties set the following values (never put credentials in source or logs).

| Property | Value |
|---|---|
| URL | Web app /exec URL |
| CLIENT_ID | Rosy's application ID |
| CLIENT_SECRET | Rosy's existing OAuth2 client secret |
| ROSE_GATE_KEY | Generate once on Nexus with openssl rand -hex 32 |
| POLICY_ID | Private policy document ID |
| HANDBOOK_ID | Optional alternate private handbook copy ID |
| ROSEHAVEN_INVITE | Current invite URL; defaults to https://discord.gg/UyAn8W5gtQ from the earlier Rosehaven Hub ad; check that it still works |
| STAFF_FORM_ID | Original staff application Google Form ID from its editor URL |
| APPEAL_FORM_ID | Optional override; defaults to 19J3WlAJX6S9atB0wX4qtURYLyhY1dTMNIKCG705rb9E |
| STAFF_WEBHOOK_URL | Existing staff application's DISCORD_WEBHOOK_URL Script Property |
| APPEAL_WEBHOOK_URL | Existing ban appeal CONFIG.WEBHOOK_URL; keep this in Script Properties |
| INTAKE_SHEET_ID | Private Google spreadsheet ID with tabs staff and appeal |

Do not reset the Discord client secret or bot token. Never put the bot token in Google. Remove any legacy BOT_TOKEN property if reusing a project.

4. In /home/aeternal/repos/Rosy/.env add ROSE_GATE_URL with the same /exec URL and ROSE_GATE_KEY with the same 64 lowercase hex digits. Run docker compose up -d --build --force-recreate rosehaven-amity-bot in that directory. No incoming port required. Leave both values absent to disable the worker. Keep the Nexus clock synchronized.
5. Append ?resource=policy or ?resource=staff for members who completed screening. Use ?resource=handbook or ?resource=appeal for currently banned accounts. Bare URL defaults to handbook. Denied users see the Rosehaven invite and a retry link, with special guidance for ban-only resources. Discord/API outages instead show a retry error. Test all four with appropriate accounts, including denial. A former member without a ban should receive none. The browser must remain open during each check. Signed polling every 15 seconds uses about 5,760 Apps Script executions/day while idle. Cache eviction, missing permissions or outages can require fresh login. The PDF can be saved or redistributed by approved viewers.
6. Forms: the protected page reads the original Google Forms questions and sections, required flags, standard text/paragraph, choice/list/checkbox/scale and date/time items and choice-based forward navigation. It fills recognizable Discord identity fields from OAuth and supplies verified identity directly to the Discord handlers. Unsupported items fail closed. Images/videos and custom Google Forms response validation are not reproduced; review these and test every original branch before publishing. The existing ban appeal handler preserves its route tags, role pings, notices and 168-hour polls. The staff handler preserves role selection, section summaries, manager pings and 72-hour polls. It uses the same original form metadata. No direct submission is made to Google Forms, as programmatic form submission does not fire its normal trigger. Responses are instead backed up to the restricted intake spreadsheet before invoking the original handler directly. Each row contains date, submission ID, verified account, delivery status and JSON keyed by question ID. A pending or review-delivery row indicates staff should check Discord before manually recovering; automatic retries could create duplicate posts. Restrict the sheet to authorized staff. Close the original public Google Forms to outside responders after validating the protected pages; otherwise their original public URLs bypass the check. Keep the old triggers and original scripts until testing is complete. Do not turn off public access to the old handbook until its replacement works.
7. After edits deploy a new version under Manage deployments to retain the URL. Retire any old viewer deployment after testing. To roll back the gate remove both ROSE_GATE variables and recreate the service, then archive the web deployment. Reopen the old public forms only if you deliberately want to restore their previous access model.

Local tests: node gate/test.cjs and python gate/test_worker.py from the repository root with project dependencies installed. They mock external services. A live Discord OAuth callback, form contents and webhook delivery require your deployed environment.
