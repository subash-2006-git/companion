"""Turn Thanglish (Tamil typed in English letters) into Tamil script for the Tamil voice."""

import asyncio
import logging
import re

import aiohttp

log = logging.getLogger("discord.ttsbot.thanglish")

# A message is treated as Thanglish if it has any of these. Words that are also
# English (ok, super, come, one...) are left out. Add your own here.
HINTS = set("""
aama aana ada adhu anna akka amma appa avan aval avanga
da dei di enna ennada ennaku enakku enga engada epdi eppadi epo eppo ethuku yen yenda
illa illai iruka irukka irukken irukeenga irundhu iruku irukku ithu idhu
inga anga ipo ippo inniku naalaiku nethu
nee neenga naan nan namma unga ungaluku unaku unakku
panra panren panni pannu pannunga panna pesu pesalam
po poda podi poren polama vaa vada vanga varen varuven
sollu sollunga solren kelu paaru paakalam
saptiya sapta saapadu saptaacha thoongu thoonga thoongiya
machan machi mapla thambi thala
romba konjam nalla nallaa seri sari vera vendam venum mudiyathu mudiyuma theriyum theriyala
vanakkam nandri
""".split())

WORD = re.compile(r"[A-Za-z]+")


def looks_like_thanglish(text: str) -> bool:
    return any(word.lower() in HINTS for word in WORD.findall(text))


_cache: dict[str, str] = {}


async def _convert_word(session: aiohttp.ClientSession, word: str) -> str:
    key = word.lower()
    if key not in _cache:
        params = {"text": key, "itc": "ta-t-i0-und", "num": "1", "ie": "utf-8", "oe": "utf-8"}
        async with session.get("https://inputtools.google.com/request", params=params) as response:
            data = await response.json(content_type=None)
        if data[0] != "SUCCESS":
            return word
        if len(_cache) >= 5000:
            _cache.clear()
        _cache[key] = data[1][0][1][0]
    return _cache[key]


async def to_tamil(text: str) -> str:
    """Return the text in Tamil script, or unchanged if it isn't Thanglish or conversion fails."""
    if not looks_like_thanglish(text):
        return text
    words = list(set(WORD.findall(text)))
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3), trust_env=True) as session:
            converted = await asyncio.gather(*(_convert_word(session, word) for word in words))
    except Exception as error:
        log.warning("Thanglish conversion failed (%s); reading as typed", type(error).__name__)
        return text
    table = dict(zip(words, converted))
    return WORD.sub(lambda match: table[match[0]], text)
