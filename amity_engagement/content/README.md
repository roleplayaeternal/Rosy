# Content files

The bot never generates prompts at runtime.

- `qotd_worldbuilding.json` — 365 approved worldbuilding/setting-participation QOTDs.
- `qotd_characters.json` — 365 approved character-writing/roleplay QOTDs.
- `art_prompts.json` — 12 approved monthly art packages and their trend prompts.

## Automatic QOTD selection

`QOTD_MODE=auto` is the production default.

1. A worldbuilding prompt marked `priority: true` always wins on its date. These are the approved named holidays/observances plus the approved Pride Month and Indigenous History/Awareness Month June prompts.
2. All other dates alternate Character / Worldbuilding deterministically.
3. The ordinary-date parity flips each calendar year. In 2026, the first non-priority date is Character; in 2027 it is Worldbuilding.
4. The choice is computed from the date, not `state.json`, so a restart or missed day cannot scramble the sequence.

For debugging or a temporary single-category run, `QOTD_MODE` can be set to `character` or `worldbuilding`.

Startup validation refuses to run if either QOTD calendar is not 365 entries or the art file is not 12 months.
