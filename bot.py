"""Companion bot: joins your voice channel and follows you around.

Setup:
    pip install -r requirements.txt
    Put these two lines in a file named .env next to this script:
        DISCORD_TOKEN=your-bot-token
        OWNER_ID=your-discord-user-id
    python bot.py
"""

import asyncio
import logging
import os
import random
from collections import defaultdict
from pathlib import Path

import aiohttp
import discord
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
LOGIN_CHECK_URL = "https://discord.com/api/v10/users/@me"
LOGIN_BACKOFF_START = 60
LOGIN_BACKOFF_MAX = 900


async def wait_until_discord_allows_login(token: str):
    """Wait out Discord API rate limits before opening the gateway session."""
    delay = LOGIN_BACKOFF_START
    timeout = aiohttp.ClientTimeout(total=20)
    headers = {"Authorization": f"Bot {token}"}

    async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
        while True:
            retry_after = None
            try:
                async with session.get(LOGIN_CHECK_URL) as response:
                    if response.status == 200:
                        log.info("Discord login check succeeded")
                        return
                    if response.status == 401:
                        raise discord.LoginFailure("Discord rejected DISCORD_TOKEN")

                    retry_after = response.headers.get("Retry-After")
                    reason = f"HTTP {response.status}"
                    if response.status == 429 and not retry_after:
                        reason += " (likely a temporary shared IP rate limit)"
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                reason = f"network error ({type(exc).__name__})"

            try:
                wait = max(float(retry_after), 1.0) if retry_after else delay + random.uniform(0, 15)
            except ValueError:
                wait = delay + random.uniform(0, 15)
            log.warning("Discord login check blocked: %s; retrying in %.0fs", reason, wait)
            await asyncio.sleep(wait)
            delay = min(delay * 2, LOGIN_BACKOFF_MAX)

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
        if getattr(self, "web_runner", None):
            await self.web_runner.cleanup()
        await super().close()

    async def follow(self, guild: discord.Guild):
        """Follow the owner, then check that the bot actually stayed."""
        retry_delays = (1, 2)
        for attempt in range(1, len(retry_delays) + 2):
            await self.sync_voice(guild)

            owner = guild.get_member(OWNER_ID)
            target = owner.voice.channel if owner and owner.voice else None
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
        async with self.locks[guild.id]:
            owner = guild.get_member(OWNER_ID)
            target = owner.voice.channel if owner and owner.voice else None
            voice = guild.voice_client

            try:
                if target is None:
                    if voice:
                        await voice.disconnect(force=True)
                        log.info(
                            "Owner left voice; disconnected from %s (%s)",
                            guild.name,
                            guild.id,
                        )
                    return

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
                    await asyncio.sleep(1)

                await target.connect(self_deaf=True)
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

    async def on_voice_state_update(self, member, before, after):
        # Ignore other people, and mute/deafen/stream changes.
        if member.id == OWNER_ID and before.channel != after.channel:
            self.schedule_follow(member.guild)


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
            await wait_until_discord_allows_login(TOKEN)
            await bot.start(TOKEN)
        except discord.LoginFailure:
            log.error("Discord rejected DISCORD_TOKEN; check the Render environment variable.")
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
