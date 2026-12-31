# TTS Bot

A Discord bot that waits in one voice channel, comes to you when asked, and reads chat aloud.

## Commands

Type these as normal messages. Only the owner and members with a role in `TTS_ROLE_IDS` can use them.

| Command | What it does |
| --- | --- |
| `.tts start` | The bot joins your voice channel and reads that text channel and the voice channel's chat. |
| `.tts stop` | Stops reading and returns to the fixed channel. |
| `!switch` | Switches between the Thanglish (Indian) and English (American) accent. Starts as Thanglish after a restart. |

When everyone leaves (bots don't count), TTS stops and the bot returns to the fixed channel.

It reads messages, emoji names and sticker names, not the sender's name. Bot messages are ignored, links are read as "link", and messages are cut at 400 characters. The text is sent to Microsoft's online speech service (through `edge-tts`), or to Google's (through `gTTS`) as a backup.

## Thanglish

Thanglish is read as typed by the Indian English voice. If you set `TTS_THANGLISH=tamil`, messages containing common Thanglish words are instead converted to Tamil script (using Google Input Tools, an unofficial endpoint) and read by a female Tamil voice. To add words that should trigger this, edit `HINTS` in `thanglish.py`.

## Settings

| Variable | Setting |
| --- | --- |
| `DISCORD_TOKEN` | Bot token (required) |
| `OWNER_ID` | Your user ID (required) |
| `RETURN_CHANNEL_ID` | Fixed voice channel. Empty: the bot leaves voice when TTS is off. |
| `TTS_ROLE_IDS` | Allowed role IDs, comma-separated |
| `TTS_ENGINE` | `edge` (default, Google as backup) or `google`. The voice settings below apply to Edge only. |
| `TTS_VOICE` | Voice (default `en-IN-NeerjaExpressiveNeural`) |
| `TTS_TAMIL_VOICE` | Voice for Tamil script (default `ta-IN-PallaviNeural`) |

## Run

Turn on **Message Content Intent** in the Developer Portal (Bot page). The bot needs View Channel, Send Messages, Connect and Speak.

```sh
pip install -r requirements.txt
python bot.py
```

On Render, set the variables under **Environment**.

To compare female voices, run `python voices.py "your sentence"`.
