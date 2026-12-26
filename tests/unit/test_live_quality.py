"""Rules for experiments, daily grades and grouped complaints (M5)."""

import pytest
from eval_service.live import breach, cluster, difference, points, sample_size

GOOD = {"runs": 20, "failed": 0, "corrected": 0, "p95_s": 5.0}


@pytest.mark.req("EVAL-F09")
def test_a_canary_is_judged_on_enough_conversations_and_named_reasons():
    assert breach(GOOD, 8) is None
    assert breach(GOOD | {"runs": 4, "failed": 4}, 8) is None
    assert "error" in breach(GOOD | {"failed": 3}, 8)
    assert "corrected" in breach(GOOD | {"corrected": 3}, 8)
    assert "9.0 s" in breach(GOOD | {"p95_s": 9.0}, 8)
    assert breach(GOOD | {"p95_s": 9.0}, None) is None


@pytest.mark.req("EVAL-F09")
def test_an_ab_test_says_how_sure_it_is():
    clear = difference(90, 100, 60, 100)
    assert (clear["a"], clear["b"]) == (0.9, 0.6) and clear["p_value"] < 0.001
    assert difference(6, 10, 5, 10)["p_value"] > 0.5
    assert difference(5, 5, 5, 5)["p_value"] == 1 and difference(0, 0, 1, 1)["p_value"] is None


@pytest.mark.req("EVAL-F08")
def test_five_percent_are_sampled_and_a_few_more_on_a_quiet_day():
    assert [sample_size(n) for n in (0, 3, 40, 1000, 1001)] == [0, 3, 5, 50, 51]
    assert (
        points({"a": 5, "b": 5}) == 100 and points({"a": 1, "b": 1}) == 0 and points({"a": 4, "b": 5}) == 87.5
    )


@pytest.mark.req("EVAL-F11")
def test_similar_complaints_share_a_group_and_join_an_old_one():
    known = [("evr_old", [0.0, 0.0, 1.0])]
    new = [("t1", [1.0, 0.0, 0.0]), ("t2", [0.9, 0.1, 0.0]), ("t3", [0.0, 0.1, 0.9]), ("t4", [0.0, 1.0, 0.0])]
    assert cluster(known, new) == {0: ["t1", "t2"], "evr_old": ["t3"], 3: ["t4"]}


@pytest.mark.req("EVAL-F11")
def test_groups_from_an_older_embedding_model_are_left_alone():
    known = [("evr_old", [1.0, 0.0, 0.0]), ("evr_new", [1.0, 0.0])]
    assert cluster(known, [("a", [0.9, 0.1]), ("b", [0.0, 1.0])]) == {"evr_new": ["a"], 1: ["b"]}
    assert cluster([("evr_old", [1.0, 0.0, 0.0])], [("a", [1.0, 0.0])]) == {0: ["a"]}
