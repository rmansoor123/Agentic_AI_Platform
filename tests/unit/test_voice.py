import pytest
from channel_gateway.voice import Heard, decision, listen, reply, spoken


class Fake:
    """An adapter without a provider: the audio is the text."""

    def __init__(self, confidence=0.9):
        self.confidence = confidence

    async def hear(self, audio, language):
        return Heard(audio.decode(), self.confidence)

    async def speak(self, text, language):
        for word in text.split():
            yield word.encode()


@pytest.mark.req("CHAN-F12")
async def test_an_adapter_needs_two_methods_and_unclear_words_start_nothing():
    assert await listen(Fake(), b" Where is my deposit? ") == "Where is my deposit?"
    assert await listen(Fake(0.3), b"send it") is None and await listen(Fake(), b"  ") is None
    assert [x async for x in reply(Fake(), "**All** good")] == [b"All", b"good."]


@pytest.mark.req("CHAN-F12")
def test_text_is_made_to_be_heard():
    text = "## Next steps\n- Open [the guide](https://x.example/a)\n- Hold `power` for **10 seconds**\nSee https://x.example"
    assert spoken(text) == "Next steps. Open the guide. Hold power for 10 seconds. See."
    assert spoken("The reader dev_flex_2 has 14 drops.") == "The reader dev_flex_2 has 14 drops."


@pytest.mark.req("CHAN-F12")
@pytest.mark.parametrize(
    ("said", "means"),
    [("Yes.", "approved"), ("Yes, go ahead!", "approved"), ("No, don’t", "rejected"), ("yes but not today", None),
     ("I guess", None), ("yesterday", None), ("", None), ("not yes", None)],
)  # fmt: skip
def test_only_a_plain_yes_confirms(said, means):
    assert decision(said) == means
