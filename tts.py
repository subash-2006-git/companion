"""Text-to-speech: `.tts start` / `.tts stop`, read aloud in the bot's voice channel."""

import asyncio
import logging
import os
import re
import tempfile
import time

import discord
import edge_tts
import emoji
import imageio_ffmpeg
from gtts import gTTS

from thanglish import to_tamil

log = logging.getLogger("discord.ttsbot.tts")

MAX_CHARS = 400     # longer messages are cut so one message can't hog the channel
MAX_QUEUE = 20      # messages waiting beyond this are skipped
ENGLISH_MODE: set[int] = set()  # servers switched to the English accent with !switch

CUSTOM_EMOJI = re.compile(r"<a?:(\w+):\d+>")
TYPED_EMOJI = re.compile(r":(\w*[A-Za-z]\w*):")   # :name: that Discord didn't convert
URL = re.compile(r"<?https?://\S+>?")


def spoken_name(name: str) -> str:
    return f" {name.replace('_', ' ').replace('~', ' ').strip()} "


def message_to_speech(message: discord.Message) -> str:
    """Turn a Discord message into the words to say (the author's name is not read)."""
    # Custom emojis first, so their IDs are never read out.
    text = CUSTOM_EMOJI.sub(lambda m: spoken_name(m[1]), message.clean_content)
    text = URL.sub(" link ", text)
    text = TYPED_EMOJI.sub(lambda m: spoken_name(m[1]), text)
    text = emoji.replace_emoji(text, replace=lambda _, data: spoken_name(data["en"].strip(":")))
    text = re.sub(r"[*~`|>#_]+", " ", text)  # markdown symbols
    parts = [" ".join(text.split())]
    parts += [f"sticker {spoken_name(sticker.name).strip()}" for sticker in message.stickers]
    if message.attachments:
        parts.append("sent an attachment")
    return ", ".join(part for part in parts if part)[:MAX_CHARS]


def google_speech(line: str, path: str, english: bool = False):
    if re.search(r"[\u0B80-\u0BFF]", line):
        gTTS(line, lang="ta", timeout=6).save(path)
    else:
        accent = "us" if english else "co.in"  # American or Indian
        gTTS(line, lang="en", tld=accent, timeout=6).save(path)


async def synthesize(line: str, path: str, english: bool = False):
    """Edge voice first, Google if Edge fails. TTS_ENGINE=google skips Edge."""
    if os.environ.get("TTS_ENGINE", "").strip().lower() != "google":
        try:
            await edge_speech(line, path, english)
            return
        except Exception as error:
            log.warning("Edge speech failed (%s), using Google", type(error).__name__)
    await asyncio.wait_for(asyncio.to_thread(google_speech, line, path, english), timeout=10)


async def edge_speech(line: str, path: str, english: bool = False):
    """Two quick tries, because the service sometimes drops a request."""
    # Read here, not at import time, so values from .env are already loaded.
    if re.search(r"[\u0B80-\u0BFF]", line):
        voice_name = os.environ.get("TTS_TAMIL_VOICE") or "ta-IN-PallaviNeural"
    elif english:
        voice_name = os.environ.get("TTS_ENGLISH_VOICE") or "en-US-AriaNeural"
    else:
        voice_name = os.environ.get("TTS_VOICE") or "en-IN-NeerjaExpressiveNeural"

    for attempt in (1, 2):
        try:
            await asyncio.wait_for(edge_tts.Communicate(line, voice_name).save(path), timeout=6)
            return
        except Exception as error:
            if attempt == 2:
                raise
            log.warning("Edge attempt 1 failed (%s), retrying", type(error).__name__)


class TTSSession:
    """One per server: a queue of lines and a worker that plays them in order."""

    def __init__(self, guild: discord.Guild, text_channel_id: int, voice_channel_id: int):
        self.guild = guild
        self.text_channel_id = text_channel_id
        self.voice_channel_id = voice_channel_id
        self.queue = asyncio.Queue(maxsize=MAX_QUEUE)
        self.task = asyncio.create_task(self.run())

    def listens_to(self, channel_id: int) -> bool:
        """The channel where .tts start was typed, plus the voice channel's own chat."""
        voice = self.guild.voice_client
        return channel_id == self.text_channel_id or bool(voice and voice.channel.id == channel_id)

    def add(self, message: discord.Message):
        line = message_to_speech(message)
        if not line or self.queue.full():
            return
        self.queue.put_nowait(line)

    def stop(self):
        self.task.cancel()
        voice = self.guild.voice_client
        if voice and voice.is_playing():
            voice.stop()

    async def connected_voice(self):
        # The bot may be reconnecting, so wait a bit.
        for _ in range(20):
            voice = self.guild.voice_client
            if voice and voice.is_connected():
                return voice
            await asyncio.sleep(0.5)
        return None

    async def run(self):
        while True:
            line = await self.queue.get()
            try:
                await self.speak(line)
            except Exception:  # one bad message must not kill the reader
                log.exception("Could not speak a message in %s (%s)", self.guild.name, self.guild.id)

    async def speak(self, line: str):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "line.mp3")
            started = time.monotonic()
            english = self.guild.id in ENGLISH_MODE
            # Thanglish is read as typed unless TTS_THANGLISH=tamil.
            if not english and os.environ.get("TTS_THANGLISH", "").strip().lower() == "tamil":
                line = await to_tamil(line)
            await synthesize(line, path, english)
            log.info("Audio ready in %.1f seconds", time.monotonic() - started)
            voice = await self.connected_voice()
            if voice is None:
                return
            done = asyncio.Event()
            loop = asyncio.get_running_loop()

            def finished(error):
                if error:
                    log.warning("Playback error: %s", error)
                loop.call_soon_threadsafe(done.set)

            state = self.guild.me.voice if self.guild.me else None
            log.info(
                "Playing %d bytes of audio in '%s' | listeners: %s | server muted: %s | suppressed: %s | can speak: %s",
                os.path.getsize(path),
                voice.channel.name,
                [m.display_name for m in voice.channel.members if m.id != self.guild.me.id] or "not visible",
                bool(state and state.mute),
                bool(state and state.suppress),
                voice.channel.permissions_for(self.guild.me).speak,
            )
            # FFmpeg encodes to Opus itself, so the server doesn't need libopus installed.
            source = discord.FFmpegOpusAudio(path, executable=imageio_ffmpeg.get_ffmpeg_exe())
            try:
                voice.play(source, after=finished)
                await asyncio.wait_for(done.wait(), timeout=90)
            finally:
                if voice.is_playing():
                    voice.stop()
                source.cleanup()
