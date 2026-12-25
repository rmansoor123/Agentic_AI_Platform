import io
import json

import pytest
from knowledge_service.text import MAX_CHARS, chunk, codes, to_markdown
from mcp_gateway.breaker import FAILURES, Breaker
from pypdf import PdfWriter


@pytest.mark.req("KNOW-F02")
def test_chunks_follow_sections_and_stay_small():
    parts = chunk("Doc", "# Doc\n\nIntro\n\n## A\none\n\n## B\n" + "x" * 3000)
    assert [p.section for p in parts][:2] == ["Overview", "A"] and parts[1].header == "Doc > A"
    assert all(len(p.text) <= MAX_CHARS for p in parts) and sum(p.text.count("x") for p in parts) == 3000
    assert codes("E-204 and e204, not 12") == "codee204"
    pdf = io.BytesIO()
    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.write(pdf)
    assert to_markdown(pdf.getvalue(), "application/pdf") == ""


class FakeRedis:
    def __init__(self):
        self.d = {}

    async def exists(self, k):
        return k in self.d

    async def incr(self, k):
        self.d[k] = self.d.get(k, 0) + 1
        return self.d[k]

    async def set(self, k, v, ex=None):
        self.d[k] = v

    async def expire(self, k, s):
        pass

    async def delete(self, k):
        self.d.pop(k, None)


@pytest.mark.req("TOOL-F08")
async def test_breaker_opens_after_repeated_failures_only():
    b = Breaker(FakeRedis())
    for _ in range(FAILURES - 1):
        await b.record("t", ok=False)
    await b.record("t", ok=True)
    for _ in range(FAILURES - 1):
        await b.record("t", ok=False)
    assert not await b.is_open("t")
    await b.record("t", ok=False)
    assert await b.is_open("t") and not await b.is_open("other")


async def test_current_firmware_is_never_pushed_again():
    from merchant_agents.support import PUSH, device_act

    device = {"device_id": "dev_a", "firmware": "4.3", "latest_firmware": "4.3"}
    seen = {"role": "tool", "content": json.dumps({"outcome": "success", "result": {"devices": [device]}})}
    pending = {"id": "c1", "name": PUSH, "arguments": '{"device_id": "dev_a"}', "turn": 2}
    out = await device_act({"loop": [seen], "pending": pending}, None)  # None: no tool may be reached
    assert "not_needed" in out["loop"][-1]["content"]


def test_closing_names_the_reader_and_recalls_only_the_same_one():
    from datetime import date

    from merchant_agents.support import closing

    push = {"name": "merchant-devices__push_firmware_update", "arguments": '{"device_id": "dev_a"}'}
    call = {"id": "1", "function": push}
    reply = {"role": "tool", "tool_call_id": "1", "content": '{"outcome": "success"}'}
    loop, today = [{"role": "assistant", "tool_calls": [call]}, reply], date(2026, 12, 25)
    note = "On 2026-12-01 support replied: I updated the reader dev_a."
    assert closing("Fixed.", loop, [], today) == "Fixed. The reader is dev_a."
    assert closing("dev_a is fixed.", loop, [note, note], today).count("on 1 December") == 1
    assert closing("dev_a is fixed.", loop, [note.replace("dev_a", "dev_b")], today) == "dev_a is fixed."
    assert closing("Charge it.", [], [note], today) == "Charge it."
    broken = call | {"function": call["function"] | {"arguments": "{oops"}}
    refused = reply | {"content": '{"outcome": "invalid_arguments"}'}
    assert (
        closing("Sorry.", [{"role": "assistant", "tool_calls": [broken]}, refused], [note], today) == "Sorry."
    )


async def test_an_empty_model_reply_goes_to_a_person():
    from types import SimpleNamespace

    from merchant_agents.support import device_think

    async def nothing(*_, **__):
        return {"content": "  "}

    out = await device_think({"loop": []}, SimpleNamespace(model=nothing, recalled=[]))
    assert out["escalated"] and "support team" in out["device_text"]
