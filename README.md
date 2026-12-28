# Companion Bot

A small Discord bot that follows one configured user into voice channels.

## Behavior and privacy

- The bot follows only the Discord account configured by `OWNER_ID`.
- It joins the owner's current voice channel and leaves when the owner leaves voice.
- It joins self-deafened. It does not play, record, or transmit audio.
- It needs permission to view the voice channel and connect to it.
- The bot exposes `/health` for process liveness and `/ready` for Discord connection readiness.

## Run locally

Install the dependencies and create a `.env` file next to `bot.py`:

```dotenv
DISCORD_TOKEN=your-bot-token
OWNER_ID=your-numeric-discord-user-id
```

Then start the bot:

```sh
pip install -r requirements.txt
python bot.py
```

Keep the token private. For Render, set `DISCORD_TOKEN` and `OWNER_ID` as service environment variables. The included `render.yaml` configures `/health` as the service health check.
