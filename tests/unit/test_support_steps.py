"""The support procedure is code, so no model has to work it out (ADR-0030)."""

import json

import pytest
from merchant_agents.support import CASE, CLAIM, HEALTH, PUSH, RESTART, device_act, device_think, next_step

READER = {
    "device_id": "dev_a", "connection": "unstable", "battery_pct": 80, "firmware": "4.1", "latest_firmware": "4.3",
}  # fmt: skip


def health(**changes):
    return {"outcome": "success", "result": {"devices": [READER | changes]}}


@pytest.mark.parametrize(
    ("name", "out", "says"),
    [
        (HEALTH, health(), "call push_firmware_update"),
        (HEALTH, health(firmware="4.3"), "call restart_device"),
        (HEALTH, health(battery_pct=7), "7% battery: tell the merchant to charge it"),
        (PUSH, {"outcome": "success", "result": {"device_id": "dev_a", "status": "updated"}}, "dev_a was updated"),
        (PUSH, {"outcome": "success", "result": {"status": "failed"}}, "Call create_support_case now"),
        (RESTART, {"outcome": "declined_by_merchant"}, "said no"),
        (CASE, {"outcome": "success", "result": {"case_id": "CASE-1"}}, "CASE-1"),
    ],
)  # fmt: skip
def test_each_result_has_one_next_step(name, out, says):
    assert says in next_step(name, out)


def test_no_advice_where_there_is_nothing_to_do():
    assert next_step(HEALTH, health(connection="stable")) is None
    assert next_step(PUSH, {"outcome": "denied"}) is None


@pytest.mark.parametrize("tool", [PUSH, RESTART])
async def test_a_reader_with_a_low_battery_is_never_touched(tool):
    seen = {"role": "tool", "tool_call_id": "1", "content": json.dumps(health(battery_pct=7))}
    pending = {"id": "2", "name": tool, "arguments": '{"device_id": "dev_a"}', "turn": 2}
    out = await device_act({"loop": [seen], "pending": pending}, None)  # None: no tool may be reached
    assert json.loads(out["loop"][1]["content"])["outcome"] == "not_done"


class Model:
    recalled = []

    def __init__(self, *replies):
        self.replies, self.steps = list(replies), []

    async def model(self, step, **kw):
        self.steps.append((step, [m["content"] for m in kw["steps"]]))
        return self.replies.pop(0)


CALL = {"tool_calls": [{"id": "1", "function": {"name": HEALTH.replace(".", "__"), "arguments": "{}"}}]}


async def test_a_model_that_only_announces_a_check_is_asked_once_more():
    ctx = Model({"content": "Let me check that for you."}, CALL)
    out = await device_think({"loop": []}, ctx)
    assert out["pending"]["name"] == HEALTH
    assert [s for s, _ in ctx.steps] == ["device.1", "device.1.again"]


async def test_two_empty_replies_go_to_a_person():
    done = [{"role": "tool", "tool_call_id": "1", "content": json.dumps(health())}]
    ctx = Model({"content": ""}, {"content": " "})
    assert (await device_think({"loop": done}, ctx))["escalated"]
    ctx = Model({"content": "It is fine."})  # one good answer needs no second call
    assert (await device_think({"loop": done}, ctx))["device_text"] == "It is fine."
    assert len(ctx.steps) == 1


async def test_a_repair_that_did_not_happen_is_never_reported():
    done = [{"role": "tool", "tool_call_id": "1", "content": json.dumps(health())}]
    ctx = Model({"content": "I restarted the reader."}, {"content": "The reader has been restarted."})
    out = await device_think({"loop": done}, ctx)
    assert out["escalated"] and "restarted" not in out["device_text"]


@pytest.mark.parametrize(
    ("text", "claims"),
    [
        ("I've restarted the device.", True), ("I'm updating it now.", True), ("We just updated dev_a.", True),
        ("Call merchant-devices__restart_device for dev_a.", True), ("The firmware is up to date.", False),
        ("Please charge it. I did not restart it.", False), ("Would you like to restart it?", False),
    ],
)  # fmt: skip
def test_what_counts_as_claiming_a_repair(text, claims):
    assert bool(CLAIM.search(text)) == claims
