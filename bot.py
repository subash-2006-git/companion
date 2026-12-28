"""Companion bot: joins your voice channel and follows you around.

Setup:
    pip install -r requirements.txt
    Put these two lines in a file named .env next to this script:
        DISCORD_TOKEN=your-bot-token
        OWNER_ID=your-discord-user-id
    python bot.py
"""

import asyncio
import json
import logging
import os
import random
import time
from collections import defaultdict
from pathlib import Path

import discord
from discord import app_commands
from aiohttp import web
from dotenv import load_dotenv

# Keep local .env values as development defaults. Render's environment variables
# must take precedence when the same key exists in both places.
load_dotenv(Path(__file__).with_name(".env"), override=False, encoding="utf-8-sig")

TOKEN = os.environ.get("DISCORD_TOKEN")
try:
    OWNER_ID = int(os.environ.get("OWNER_ID", "0"))
except ValueError as exc:
    raise SystemExit("OWNER_ID must be your numeric Discord user ID.") from exc

log = logging.getLogger("discord.companion")
SETTINGS_PATH = Path(__file__).with_name("companion_settings.json")
DEFAULT_SETTINGS = {
    "mood": "auto",
    "greeting_enabled": False,
    "greeting": "",
    "summary_channel": None,
    "fallback_voice_channel": None,
    "follow_mode": "owner",
    "friends": [],
}

# Neither of these is a privileged intent.
intents = discord.Intents.none()
intents.guilds = True
intents.voice_states = True


class CompanionBot(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        # One lock per server, so quick channel hopping can't overlap connects.
        self.locks = defaultdict(asyncio.Lock)
        self.follow_tasks = {}
        self.paused_guilds = set()
        self.returning_guilds = set()
        self.sessions = {}
        self.settings = self.load_settings()
        self.commands_synced = False
        self.tree = app_commands.CommandTree(self)
        self.tree.add_command(CompanionCommands())

    @staticmethod
    def load_settings():
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError):
            log.exception("Could not read companion settings; using defaults")
            return {}

    def guild_settings(self, guild_id: int):
        current = self.settings.setdefault(str(guild_id), {})
        for key, value in DEFAULT_SETTINGS.items():
            current.setdefault(key, value.copy() if isinstance(value, list) else value)
        return current

    def save_settings(self):
        temporary = SETTINGS_PATH.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(self.settings, indent=2), encoding="utf-8")
            temporary.replace(SETTINGS_PATH)
        except OSError:
            log.exception("Could not save companion settings")

    def target_member(self, guild: discord.Guild):
        owner = guild.get_member(OWNER_ID)
        if owner and owner.voice and owner.voice.channel:
            return owner
        settings = self.guild_settings(guild.id)
        if settings["follow_mode"] == "friends":
            for user_id in sorted(settings["friends"]):
                member = guild.get_member(user_id)
                if member and member.voice and member.voice.channel:
                    return member
        return None

    def desired_voice_channel(self, guild: discord.Guild):
        settings = self.guild_settings(guild.id)
        channel_id = settings["fallback_voice_channel"]
        fallback = guild.get_channel(channel_id) if channel_id else None
        if guild.id in self.returning_guilds and isinstance(fallback, discord.VoiceChannel):
            return fallback, True
        member = self.target_member(guild)
        if member and member.voice and member.voice.channel:
            return member.voice.channel, False
        if isinstance(fallback, discord.VoiceChannel):
            return fallback, True
        return None, True

    def start_session(self, guild: discord.Guild, channel: discord.VoiceChannel):
        session = self.sessions.setdefault(
            guild.id,
            {"started": time.monotonic(), "segments": [], "current": None},
        )
        session["current"] = {"channel_id": channel.id, "name": channel.name, "started": time.monotonic()}

    def close_segment(self, guild: discord.Guild):
        session = self.sessions.get(guild.id)
        current = session and session.get("current")
        if current:
            session["segments"].append({
                "name": current["name"],
                "seconds": max(0, int(time.monotonic() - current["started"])),
            })
            session["current"] = None

    async def finish_session(self, guild: discord.Guild):
        session = self.sessions.pop(guild.id, None)
        if not session:
            return
        self.close_session_data(session)
        settings = self.guild_settings(guild.id)
        channel_id = settings["summary_channel"]
        channel = guild.get_channel(channel_id) if channel_id else None
        if not channel:
            return
        elapsed = max(0, int(time.monotonic() - session["started"]))
        visits = session["segments"][-12:]
        route = " → ".join(
            f"{item['name']} ({format_duration(item['seconds'])})" for item in visits
        ) or "Voice chat"
        try:
            embed = discord.Embed(
                title="🧭 Voice journey complete",
                description=route,
                color=discord.Color.blurple(),
            )
            embed.add_field(name="Time together", value=format_duration(elapsed))
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.DiscordException:
            log.exception("Could not post voice journey summary in %s (%s)", guild.name, guild.id)

    @staticmethod
    def close_session_data(session):
        current = session.get("current")
        if current:
            session["segments"].append({
                "name": current["name"],
                "seconds": max(0, int(time.monotonic() - current["started"])),
            })
            session["current"] = None

    async def post_greeting(self, guild: discord.Guild, voice_channel: discord.VoiceChannel):
        settings = self.guild_settings(guild.id)
        if not settings["greeting_enabled"] or not settings["greeting"]:
            return
        greetings = [part.strip() for part in settings["greeting"].split("|") if part.strip()]
        try:
            await voice_channel.send(
                random.choice(greetings) if greetings else settings["greeting"],
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.DiscordException:
            log.exception(
                "Could not post companion greeting in voice channel %s (%s)",
                voice_channel.name,
                voice_channel.id,
            )

    async def notify_departure(self, guild: discord.Guild, member: discord.Member, channel_name: str):
        channel_id = self.guild_settings(guild.id)["summary_channel"]
        channel = guild.get_channel(channel_id) if channel_id else None
        if not channel:
            return
        try:
            await channel.send(
                f"👋 **{member.display_name} left voice** · {channel_name}",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.DiscordException:
            log.exception("Could not post voice departure notice in %s (%s)", guild.name, guild.id)

    async def update_mood(self, guild: discord.Guild | None = None):
        if guild is None:
            guild = next(iter(self.guilds), None)
        if guild is None:
            return
        mood = self.guild_settings(guild.id)["mood"]
        member = self.target_member(guild)
        if mood == "auto":
            if guild.id in self.paused_guilds:
                text = "Taking a break"
            else:
                text = f"Hanging out in {member.voice.channel.name}" if member else "Waiting to hang out"
        else:
            text = mood
        try:
            await self.change_presence(activity=discord.CustomActivity(name=text[:128]))
        except discord.DiscordException:
            log.exception("Could not update companion mood")

    def schedule_follow(self, guild: discord.Guild):
        """Keep at most one startup/recovery follow loop per server."""
        task = self.follow_tasks.get(guild.id)
        if task is None or task.done():
            task = asyncio.create_task(self.follow(guild))
            self.follow_tasks[guild.id] = task
            task.add_done_callback(
                lambda finished, guild_id=guild.id: self.follow_tasks.pop(guild_id, None)
                if self.follow_tasks.get(guild_id) is finished else None
            )

    async def start_web(self):
        """Start a tiny web server so Render sees an open port."""

        async def health(request):
            # This is a process liveness check. Discord may still be logging in
            # or syncing voice state, but the HTTP service is available either way.
            return web.Response(text="ok")

        async def readiness(request):
            if self.is_ready():
                return web.json_response({"status": "ready"})
            return web.json_response({"status": "starting"}, status=503)

        app = web.Application()
        app.router.add_get("/", health)
        app.router.add_get("/health", health)
        app.router.add_get("/ready", readiness)
        self.web_runner = web.AppRunner(app, access_log=None)
        await self.web_runner.setup()
        port = int(os.environ.get("PORT") or "10000")
        log.info("Starting HTTP health server on 0.0.0.0:%d", port)
        await web.TCPSite(self.web_runner, "0.0.0.0", port).start()
        log.info("Web server listening on port %d", port)

    async def close(self):
        tasks = [task for task in self.follow_tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.follow_tasks.clear()
        if getattr(self, "web_runner", None):
            await self.web_runner.cleanup()
        await super().close()

    async def follow(self, guild: discord.Guild):
        """Follow the owner, then check that the bot actually stayed."""
        if guild.id in self.paused_guilds:
            return
        retry_delays = (1, 2)
        for attempt in range(1, len(retry_delays) + 2):
            await self.sync_voice(guild)

            target, _ = self.desired_voice_channel(guild)
            voice = guild.voice_client
            if target is None:
                if voice is None:
                    return
            elif voice and voice.is_connected() and voice.channel.id == target.id:
                return
            log.warning(
                "Not in the owner's current voice channel in %s (%s) (check %d of 3)",
                guild.name,
                guild.id,
                attempt,
            )
            if attempt <= len(retry_delays):
                await asyncio.sleep(retry_delays[attempt - 1])

    async def sync_voice(self, guild: discord.Guild):
        """Put the bot wherever the owner is right now in this server."""
        if guild.id in self.paused_guilds:
            return
        async with self.locks[guild.id]:
            target, returning_to_fallback = self.desired_voice_channel(guild)
            voice = guild.voice_client

            try:
                if target is None:
                    if voice:
                        await voice.disconnect(force=True)
                        self.close_segment(guild)
                        await self.finish_session(guild)
                        log.info(
                            "Owner left voice; disconnected from %s (%s)",
                            guild.name,
                            guild.id,
                        )
                    return

                if returning_to_fallback and voice and voice.channel.id != target.id:
                    self.close_segment(guild)
                    await self.finish_session(guild)

                perms = target.permissions_for(guild.me)
                missing = [
                    name for name, allowed in (
                        ("view_channel", perms.view_channel),
                        ("connect", perms.connect),
                    ) if not allowed
                ]
                if missing:
                    log.warning(
                        "Cannot join voice channel %s (%s) in %s (%s): missing %s",
                        target.name,
                        target.id,
                        guild.name,
                        guild.id,
                        ", ".join(missing),
                    )
                    return

                if voice and voice.is_connected() and voice.channel.id == target.id:
                    return

                if voice:
                    # Leave and join fresh: more dependable than move_to().
                    await voice.disconnect(force=True)
                    self.close_segment(guild)
                    await asyncio.sleep(1)

                await target.connect(self_deaf=True)
                if not returning_to_fallback:
                    self.start_session(guild, target)
                    await self.post_greeting(guild, target)
                await self.update_mood(guild)
                log.info(
                    "Joined voice channel %s (%s) in %s (%s)",
                    target.name,
                    target.id,
                    guild.name,
                    guild.id,
                )
            except (discord.DiscordException, asyncio.TimeoutError):
                log.exception("Could not follow owner in %s (%s)", guild.name, guild.id)

    async def on_ready(self):
        log.info("Logged in as %s", self.user)
        # Catch up if you were already in a call when the bot started.
        for guild in self.guilds:
            self.schedule_follow(guild)
        await self.update_mood()
        if not self.commands_synced:
            try:
                synced = await self.tree.sync()
                self.commands_synced = True
                log.info("Synced %d application commands", len(synced))
            except discord.DiscordException:
                log.exception("Could not sync application commands; will retry after reconnect")

    async def on_voice_state_update(self, member, before, after):
        # Ignore other people, and mute/deafen/stream changes.
        settings = self.guild_settings(member.guild.id)
        is_friend = member.id in settings["friends"] and settings["follow_mode"] == "friends"
        if (member.id == OWNER_ID or is_friend) and before.channel != after.channel:
            if before.channel is not None and after.channel is None:
                self.returning_guilds.add(member.guild.id)
                await self.notify_departure(member.guild, member, before.channel.name)
            elif after.channel is not None:
                self.returning_guilds.discard(member.guild.id)
            self.schedule_follow(member.guild)
            await self.update_mood(member.guild)


def format_duration(seconds: int):
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


class CompanionCommands(app_commands.Group):
    def __init__(self):
        super().__init__(name="companion", description="Configure your voice companion", guild_only=True)

    async def owner_only(self, interaction: discord.Interaction):
        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message("Only the configured owner can change companion settings.", ephemeral=True)
            return False
        return True

    @app_commands.command(name="mood", description="Set the companion's custom presence mood")
    @app_commands.describe(text="Presence text, or 'auto' to show the current voice channel")
    async def mood(self, interaction: discord.Interaction, text: str):
        if not await self.owner_only(interaction):
            return
        text = text.strip()
        if not text or len(text) > 128:
            await interaction.response.send_message("Mood text must be 1–128 characters.", ephemeral=True)
            return
        bot = interaction.client
        settings = bot.guild_settings(interaction.guild_id)
        settings["mood"] = text
        bot.save_settings()
        await bot.update_mood(interaction.guild)
        await interaction.response.send_message(f"Mood set to **{text}**.", ephemeral=True)

    @app_commands.command(name="greeting", description="Set the message posted in voice chat when the companion joins")
    @app_commands.describe(text="One greeting, or several separated by | for a random choice")
    async def greeting(self, interaction: discord.Interaction, text: str):
        if not await self.owner_only(interaction):
            return
        text = text.strip()
        if not text or len(text) > 1800:
            await interaction.response.send_message("Greeting must be 1–1800 characters. Separate alternate greetings with |.", ephemeral=True)
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        settings.update(greeting=text, greeting_enabled=True)
        interaction.client.save_settings()
        await interaction.response.send_message("Arrival greeting enabled in the voice channel chat.", ephemeral=True)

    @app_commands.command(name="greeting-off", description="Turn off the arrival message")
    async def greeting_off(self, interaction: discord.Interaction):
        if not await self.owner_only(interaction):
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        settings["greeting_enabled"] = False
        interaction.client.save_settings()
        await interaction.response.send_message("Arrival greeting turned off.", ephemeral=True)

    @app_commands.command(name="journey-channel", description="Choose where voice journey summaries are posted")
    async def journey_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not await self.owner_only(interaction):
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        settings["summary_channel"] = channel.id
        interaction.client.save_settings()
        await interaction.response.send_message(f"Journey summaries will be posted in {channel.mention}.", ephemeral=True)

    @app_commands.command(name="journey-off", description="Turn off voice journey summaries")
    async def journey_off(self, interaction: discord.Interaction):
        if not await self.owner_only(interaction):
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        settings["summary_channel"] = None
        interaction.client.save_settings()
        await interaction.response.send_message("Voice journey summaries turned off.", ephemeral=True)

    @app_commands.command(name="return-channel", description="Choose where the companion goes when a followed person leaves voice")
    async def return_channel(self, interaction: discord.Interaction, channel: discord.VoiceChannel):
        if not await self.owner_only(interaction):
            return
        bot = interaction.client
        settings = bot.guild_settings(interaction.guild_id)
        settings["fallback_voice_channel"] = channel.id
        bot.save_settings()
        bot.schedule_follow(interaction.guild)
        await interaction.response.send_message(
            f"When the owner or a followed friend leaves voice, I’ll wait in **{channel.name}**.",
            ephemeral=True,
        )

    @app_commands.command(name="return-off", description="Stop returning to a waiting voice channel")
    async def return_off(self, interaction: discord.Interaction):
        if not await self.owner_only(interaction):
            return
        bot = interaction.client
        settings = bot.guild_settings(interaction.guild_id)
        settings["fallback_voice_channel"] = None
        bot.returning_guilds.discard(interaction.guild_id)
        bot.save_settings()
        bot.schedule_follow(interaction.guild)
        await interaction.response.send_message("Return voice channel cleared.", ephemeral=True)

    @app_commands.command(name="mode", description="Choose who the companion follows")
    @app_commands.choices(mode=[
        app_commands.Choice(name="Owner only", value="owner"),
        app_commands.Choice(name="Owner and allowed friends", value="friends"),
    ])
    async def mode(self, interaction: discord.Interaction, mode: app_commands.Choice[str]):
        if not await self.owner_only(interaction):
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        settings["follow_mode"] = mode.value
        interaction.client.save_settings()
        interaction.client.schedule_follow(interaction.guild)
        await interaction.response.send_message(f"Follow mode set to **{mode.name}**.", ephemeral=True)

    @app_commands.command(name="friend-add", description="Allow a friend to be followed in friend mode")
    async def friend_add(self, interaction: discord.Interaction, user: discord.Member):
        if not await self.owner_only(interaction):
            return
        if user.id == OWNER_ID or user.bot:
            await interaction.response.send_message("Choose a non-bot friend other than the owner.", ephemeral=True)
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        if user.id not in settings["friends"]:
            settings["friends"].append(user.id)
            settings["friends"].sort()
            interaction.client.save_settings()
        await interaction.response.send_message(f"{user.mention} can now be followed when friend mode is on.", ephemeral=True)

    @app_commands.command(name="friend-remove", description="Remove a friend from the follow allowlist")
    async def friend_remove(self, interaction: discord.Interaction, user: discord.Member):
        if not await self.owner_only(interaction):
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        settings["friends"] = [user_id for user_id in settings["friends"] if user_id != user.id]
        interaction.client.save_settings()
        interaction.client.schedule_follow(interaction.guild)
        await interaction.response.send_message(f"{user.mention} was removed from the follow allowlist.", ephemeral=True)

    @app_commands.command(name="friend-list", description="Show who is allowed in friend mode")
    async def friend_list(self, interaction: discord.Interaction):
        if not await self.owner_only(interaction):
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        names = [f"<@{user_id}>" for user_id in settings["friends"]]
        await interaction.response.send_message("Allowed friends: " + (", ".join(names) if names else "none"), ephemeral=True)

    @app_commands.command(name="summon", description="Join your current voice channel and resume following")
    async def summon(self, interaction: discord.Interaction):
        if not await self.owner_only(interaction):
            return
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("Join a voice channel first, then summon me.", ephemeral=True)
            return
        bot = interaction.client
        bot.paused_guilds.discard(interaction.guild_id)
        bot.returning_guilds.discard(interaction.guild_id)
        await bot.sync_voice(interaction.guild)
        voice = interaction.guild.voice_client
        if voice and voice.is_connected() and voice.channel.id == interaction.user.voice.channel.id:
            await interaction.response.send_message("On my way. 👋", ephemeral=True)
        else:
            await interaction.response.send_message("I couldn't join that channel. Check my view/connect permissions.", ephemeral=True)

    @app_commands.command(name="dismiss", description="Leave voice and pause automatic following")
    async def dismiss(self, interaction: discord.Interaction):
        if not await self.owner_only(interaction):
            return
        bot = interaction.client
        bot.paused_guilds.add(interaction.guild_id)
        voice = interaction.guild.voice_client
        if voice:
            await voice.disconnect(force=True)
            bot.close_segment(interaction.guild)
            await bot.finish_session(interaction.guild)
        await bot.update_mood(interaction.guild)
        await interaction.response.send_message("Dismissed. Automatic following is paused; use `/companion resume` or `/companion summon` to return.", ephemeral=True)

    @app_commands.command(name="resume", description="Resume automatic following")
    async def resume(self, interaction: discord.Interaction):
        if not await self.owner_only(interaction):
            return
        bot = interaction.client
        bot.paused_guilds.discard(interaction.guild_id)
        bot.returning_guilds.discard(interaction.guild_id)
        await bot.sync_voice(interaction.guild)
        await bot.update_mood(interaction.guild)
        await interaction.response.send_message("Automatic following resumed.", ephemeral=True)

    @app_commands.command(name="status", description="Show the current companion settings and voice state")
    async def status(self, interaction: discord.Interaction):
        if not await self.owner_only(interaction):
            return
        settings = interaction.client.guild_settings(interaction.guild_id)
        voice = interaction.guild.voice_client
        location = voice.channel.mention if voice and voice.is_connected() else "not in voice"
        mood = settings["mood"]
        greeting = "on" if settings["greeting_enabled"] else "off"
        summary = "on" if settings["summary_channel"] else "off"
        fallback_id = settings["fallback_voice_channel"]
        fallback = interaction.guild.get_channel(fallback_id) if fallback_id else None
        return_channel = fallback.mention if fallback else "none"
        paused = "paused" if interaction.guild_id in interaction.client.paused_guilds else "active"
        await interaction.response.send_message(
            f"**Companion status** · {paused}\n"
            f"Voice: {location}\nMood: `{mood}` · Follow mode: `{settings['follow_mode']}`\n"
            f"Greeting: {greeting} · Journey summaries: {summary} · Return channel: {return_channel}\n"
            f"Allowed friends: {len(settings['friends'])}",
            ephemeral=True,
        )


async def main():
    if not TOKEN or not TOKEN.strip():
        raise SystemExit("Set DISCORD_TOKEN in the environment (or in a local .env file).")
    if OWNER_ID <= 0:
        raise SystemExit("Set OWNER_ID to your positive numeric Discord user ID.")

    discord.utils.setup_logging(root=True)
    async with CompanionBot() as bot:
        # Render must be able to detect the HTTP port even if Discord's gateway
        # takes time to connect.
        await bot.start_web()
        try:
            await bot.start(TOKEN)
        except discord.LoginFailure:
            log.error("Discord rejected DISCORD_TOKEN; check the Render environment variable.")
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
