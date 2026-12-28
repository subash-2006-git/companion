# Companion Bot

A small Discord bot that follows the configured owner, with optional friend mode and customizable social features.

## Behavior and privacy

- By default, the bot follows only the account configured by `OWNER_ID`.
- In friend mode, it also follows allowlisted server members when the owner is not in voice.
- It joins self-deafened. It does not play, record, or transmit audio.
- It needs permission to view and connect to voice channels. Greetings are posted in the voice channel's chat; journey summaries and departure notices go to the selected text channel.
- Slash command settings are stored by server in `companion_settings.json`.
- The bot exposes `/health` for process liveness and `/ready` for Discord connection readiness.

## Slash commands

Only the configured owner can change settings or control the companion. Invite the application with the `bot` and `applications.commands` scopes.

| Command | What it does |
| --- | --- |
| `/companion mood text` | Set custom presence text, or use `auto` to show the current voice channel or waiting state. |
| `/companion greeting text` | Enable an arrival message in the voice channel's chat. Separate choices with `|` to pick a random greeting each time. |
| `/companion greeting-off` | Disable arrival messages. |
| `/companion journey-channel channel` | Send departure notices and a session duration/channel route to the selected text channel. |
| `/companion journey-off` | Disable journey summaries. |
| `/companion return-channel channel` | Choose the voice channel the bot moves to when the owner or a followed friend leaves voice. |
| `/companion return-off` | Clear the return voice channel; the bot leaves when nobody it follows is in voice. |
| `/companion mode owner/friends` | Follow only the owner, or the owner plus allowed friends. |
| `/companion friend-add user` | Add a server member to the friend allowlist. |
| `/companion friend-remove user` | Remove a member from the allowlist. |
| `/companion friend-list` | Show the allowlist. |
| `/companion summon` | Join the owner's current voice channel and resume following. |
| `/companion dismiss` | Leave voice and pause automatic following. |
| `/companion resume` | Resume automatic following. |
| `/companion status` | Show current settings and voice state. |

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

Keep the token private. For Render, set `DISCORD_TOKEN` and `OWNER_ID` as service environment variables. The included `render.yaml` configures `/health` as the service health check. Render's filesystem may reset on redeploy; use a persistent disk if you need slash-command settings to survive redeploys.
