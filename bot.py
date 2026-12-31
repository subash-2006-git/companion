"""TTS bot: waits in one voice channel, comes to you on `.tts start`, reads chat aloud.

Setup:
    pip install -r requirements.txt
    Copy .env.example to .env and fill it in.
    python bot.py
"""

import asyncio
import logging
import os
from collections import defaultdict
from pathlib import Path

import discord
from discord import app_commands
from aiohttp import web
from dotenv import load_dotenv

from tts import ENGLISH_MODE, TTSSession

load_dotenv(Path(__file__).with_name(".env"), override=False, encoding="utf-8-sig")


def env_ids(name: str):
    parts = os.environ.get(name, "").replace(",", " ").split()
    if not all(part.isdigit() for part in parts):
        raise SystemExit(f"{name} must be numeric Discord IDs separated by commas.")
    return [int(part) for part in parts]


def env_id(name: str):
    ids = env_ids(name)
    if len(ids) > 1:
        raise SystemExit(f"{name} takes only one ID.")
    return ids[0] if ids else None


TOKEN = os.environ.get("DISCORD_TOKEN", "").strip()
OWNER_ID = env_id("OWNER_ID")
FIXED_CHANNEL_ID = env_id("RETURN_CHANNEL_ID")  # where the bot waits
TTS_ROLE_IDS = set(env_ids("TTS_ROLE_IDS"))     # who else may use .tts
EMPTY_DELAY = 5  # seconds, so a quick rejoin doesn't end TTS

log = logging.getLogger("discord.ttsbot")

# Message Content is privileged: enable it in the Developer Portal
# under Bot -> Privileged Gateway Intents.
intents = discord.Intents.none()
intents.guilds = True
intents.voice_states = True
intents.guild_messages = True
intents.message_content = True


def has_people(channel: discord.VoiceChannel) -> bool:
    """True if anyone other than a bot is in the voice channel."""
    for user_id in channel.voice_states:
        member = channel.guild.get_member(user_id)
        if user_id != channel.guild.me.id and not (member and member.bot):
            return True
    return False


class TTSBot(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        self.locks = defaultdict(asyncio.Lock)
        self.sessions = {}  # guild id -> TTSSession, only while TTS is on
        self.web_runner = None
        self.keeper = None
        # No slash commands. Syncing the empty tree removes the old /companion ones.
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        try:
            await self.tree.sync()
        except discord.DiscordException:
            log.exception("Could not remove old slash commands")
        self.keeper = asyncio.create_task(self.keep_in_place())

    def stop_tts(self, guild_id: int) -> bool:
        session = self.sessions.pop(guild_id, None)
        if session:
            session.stop()
        return session is not None

    def wanted_channel(self, guild: discord.Guild):
        """The TTS channel while TTS is on, otherwise the fixed channel."""
        session = self.sessions.get(guild.id)
        channel_id = session.voice_channel_id if session else FIXED_CHANNEL_ID
        channel = guild.get_channel(channel_id) if channel_id else None
        return channel if isinstance(channel, discord.VoiceChannel) else None

    async def go(self, guild: discord.Guild) -> bool:
        """Move to the wanted channel. Returns True if the bot ended up there."""
        async with self.locks[guild.id]:
            target = self.wanted_channel(guild)
            voice = guild.voice_client
            try:
                if target is None:
                    # No fixed channel in this server: just leave.
                    if voice:
                        await voice.disconnect(force=True)
                    return True
                if voice and voice.is_connected() and voice.channel.id == target.id:
                    return True
                perms = target.permissions_for(guild.me)
                if not (perms.view_channel and perms.connect):
                    log.warning("Missing View Channel or Connect in '%s'", target.name)
                    return False
                if voice:
                    await voice.disconnect(force=True)
                    await asyncio.sleep(1)
                await target.connect(self_deaf=True)
                log.info("Joined '%s' in %s", target.name, guild.name)
                return True
            except (discord.DiscordException, asyncio.TimeoutError):
                log.exception("Could not join a voice channel in %s", guild.name)
                return False

    async def keep_in_place(self):
        """Join the fixed channel at startup, and recover if a join failed."""
        await self.wait_until_ready()
        while not self.is_closed():
            for guild in self.guilds:
                try:
                    await self.leave_if_empty(guild)
                    await self.go(guild)
                except Exception:
                    log.exception("Voice check failed in %s", guild.name)
            await asyncio.sleep(30)

    async def leave_if_empty(self, guild: discord.Guild):
        """End TTS and go back when everyone has left."""
        channel = self.wanted_channel(guild)
        if guild.id in self.sessions and (channel is None or not has_people(channel)):
            self.stop_tts(guild.id)
            log.info("Everyone left; TTS stopped in %s", guild.name)
            await self.go(guild)

    async def on_voice_state_update(self, member, before, after):
        if before.channel == after.channel:
            return  # mute, deafen, stream and so on
        guild = member.guild
        if member.id == self.user.id:
            await asyncio.sleep(2)  # let our own move finish
            await self.go(guild)    # comes back if it was kicked or dragged away
            return
        session = self.sessions.get(guild.id)
        if session and before.channel and before.channel.id == session.voice_channel_id:
            await asyncio.sleep(EMPTY_DELAY)
            await self.leave_if_empty(guild)

    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None:
            return
        command = " ".join(message.content.lower().split())
        if command in (".tts start", ".tts stop"):
            await self.tts_command(message, command)
            return
        if command == "!switch":
            await self.switch_accent(message)
            return
        session = self.sessions.get(message.guild.id)
        if session and session.listens_to(message.channel.id):
            session.add(message)

    @staticmethod
    def allowed(member) -> bool:
        roles = getattr(member, "roles", [])
        return member.id == OWNER_ID or any(role.id in TTS_ROLE_IDS for role in roles)

    async def switch_accent(self, message: discord.Message):
        if not self.allowed(message.author):
            reply = "You don't have a role that's allowed to use TTS."
        elif message.guild.id in ENGLISH_MODE:
            ENGLISH_MODE.discard(message.guild.id)
            reply = "🗣️ Switched to the **Thanglish** accent."
        else:
            ENGLISH_MODE.add(message.guild.id)
            reply = "🗣️ Switched to the **English** accent."
        try:
            await message.channel.send(reply)
        except discord.DiscordException:
            log.exception("Could not reply in %s", message.guild.name)

    async def tts_command(self, message: discord.Message, command: str):
        if not self.allowed(message.author):
            reply = "You don't have a role that's allowed to use TTS."
        elif command == ".tts start":
            reply = await self.start_tts(message)
        else:
            was_on = self.stop_tts(message.guild.id)
            await self.go(message.guild)
            reply = "🔇 TTS stopped." if was_on else "TTS isn't running."
        try:
            await message.channel.send(reply)
        except discord.DiscordException:
            log.exception("Could not reply in %s", message.guild.name)

    async def start_tts(self, message: discord.Message) -> str:
        guild = message.guild
        state = getattr(message.author, "voice", None)
        channel = state.channel if state else None
        if not isinstance(channel, discord.VoiceChannel):
            return "Join a voice channel first."
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.connect and perms.speak):
            return "I need View Channel, Connect and Speak in your voice channel."

        self.stop_tts(guild.id)
        session = TTSSession(guild, message.channel.id, channel.id)
        self.sessions[guild.id] = session
        if not await self.go(guild):
            if self.sessions.get(guild.id) is session:
                self.stop_tts(guild.id)
                await self.go(guild)
            return "I couldn't join your voice channel. Try again."
        return "🔊 TTS started. I'll read this channel and the voice channel chat. `.tts stop` to end."

    async def start_web(self):
        """A tiny web server so Render sees an open port."""

        async def health(request):
            return web.Response(text="ok")

        app = web.Application()
        app.router.add_get("/", health)
        app.router.add_get("/health", health)
        self.web_runner = web.AppRunner(app, access_log=None)
        await self.web_runner.setup()
        port = int(os.environ.get("PORT") or "10000")
        await web.TCPSite(self.web_runner, "0.0.0.0", port).start()
        log.info("Web server listening on port %d", port)

    async def close(self):
        if self.keeper:
            self.keeper.cancel()
        for guild_id in list(self.sessions):
            self.stop_tts(guild_id)
        if self.web_runner:
            await self.web_runner.cleanup()
        await super().close()


async def main():
    if not TOKEN:
        raise SystemExit("Set DISCORD_TOKEN in the environment or .env file.")
    if not OWNER_ID:
        raise SystemExit("Set OWNER_ID to your numeric Discord user ID.")
    discord.utils.setup_logging(root=True)
    if not FIXED_CHANNEL_ID:
        log.warning("RETURN_CHANNEL_ID is empty: the bot will leave voice when TTS is off.")
    async with TTSBot() as bot:
        await bot.start_web()
        try:
            await bot.start(TOKEN)
        except discord.LoginFailure:
            log.error("Discord rejected DISCORD_TOKEN.")
            raise SystemExit(1)
        except discord.PrivilegedIntentsRequired:
            log.error("Enable 'Message Content Intent' in the Discord Developer Portal (Bot page).")
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
