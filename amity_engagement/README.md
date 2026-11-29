# Amity QOTD and Art integration

These are the original Amity prompt calendars, formatting, X client, webhook client, publisher, state manager, and scheduler, now imported as an isolated Python package. `integration.py` registers commands in the Rosehaven bot. Do not run the former standalone `app.py` alongside the merged bot: doing so can duplicate scheduled posts, especially if the two services do not share state.

QOTD and art continue posting to the configured Discord webhook URLs (which can be in a different guild), and X Community. The Discord bot login is the Rosehaven bot token only. State is isolated in `amity_engagement/state/state.json`. Prompt content remains in `amity_engagement/content/`.


In the combined private distribution, the original X and Discord webhook settings are already included in the project-root `.env`. Art posts on X use `#artmoots #art #drawing`.
