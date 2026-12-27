"""The numbers of the load test are only worth something if this arithmetic is right."""

import asyncio
import json

from common.timing import covered, waiting, watch


def test_overlapping_waits_count_once():
    waits = [("model", 0, 4), ("model", 2, 5), ("tool", 4, 6), ("model", 8, 9)]
    assert (
        covered(waits, {"model"}) == 6
        and covered(waits, {"tool"}) == 2
        and covered(waits, {"model", "tool"}) == 7
    )


async def test_own_time_leaves_out_what_others_took(capsys):
    async def other(kind, seconds):
        with waiting(kind):
            await asyncio.sleep(seconds)

    with watch("step", name="look"):
        await asyncio.gather(other("model", 0.1), other("tool", 0.05))
        await asyncio.sleep(0.03)
    line = json.loads(capsys.readouterr().out)
    assert line["timing"] == "step" and line["name"] == "look"
    assert 95 <= line["model_ms"] < 140 and 45 <= line["tool_ms"] < 90 and 25 <= line["own_ms"] < 70
    assert abs(line["total_ms"] - line["model_ms"] - line["own_ms"]) < 1
    with waiting("tool"):
        pass  # outside of a watch it does nothing
