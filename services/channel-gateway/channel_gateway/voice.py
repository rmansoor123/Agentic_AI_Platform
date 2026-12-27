"""What a voice channel needs from a speech provider, and what it must do itself (CHAN-F12).

No provider is connected yet. To add one, write a class with the two methods of VoiceAdapter and pass it to `listen` and
`reply`. Everything after the words are known is the same as in a chat: channel "voice", the same agents and the same checks.
"""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal, Protocol

SURE = 0.6  # below this the caller is asked to repeat; guessed words must not start an agent
YES = {"yes", "yes please", "yes go ahead", "go ahead", "yes do it"}
NO = {"no", "no thanks", "no thank you", "stop", "cancel", "do not", "don't", "no don't", "no stop"}


@dataclass(frozen=True)
class Heard:
    text: str
    confidence: float  # 0 to 1


class VoiceAdapter(Protocol):
    async def hear(self, audio: bytes, language: str) -> Heard:
        """One thing the caller said, from the first word to the pause after the last."""
        ...

    def speak(self, text: str, language: str) -> AsyncIterator[bytes]:
        """Audio in pieces, so the caller hears the start before the end is ready. Stops when the caller interrupts."""
        ...


async def listen(adapter: VoiceAdapter, audio: bytes, language: str = "en-US") -> str | None:
    """The caller's words, or None when they must be asked again."""
    heard = await adapter.hear(audio, language)
    return heard.text.strip() or None if heard.confidence >= SURE else None


def reply(adapter: VoiceAdapter, text: str, language: str = "en-US") -> AsyncIterator[bytes]:
    return adapter.speak(spoken(text), language)


def spoken(text: str) -> str:
    """Nobody can hear a link, a bullet or bold text."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"^\s*(?:#+|[-*•]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"(?<!\w)([*_`]{1,3})(\S(?:.*?\S)?)\1(?!\w)", r"\2", text)
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return " ".join(x if x[-1] in ".!?:," else x + "." for x in lines)


def decision(text: str) -> Literal["approved", "rejected"] | None:
    """The answer to a confirmation. Only a plain yes is a yes: "yes, but not today" is asked again."""
    said = re.sub(r"[^a-z' ]", "", text.lower().replace("’", "'")).strip()
    return "approved" if said in YES else "rejected" if said in NO else None
