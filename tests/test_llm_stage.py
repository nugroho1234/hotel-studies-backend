import pytest

from hotel_study.llm_stage import align, cost_usd, parse


def test_align_finds_phrases_in_order_and_flags_missing():
    review = "Great pool. Rude staff, dirty room."
    assert align(review, ["Great pool.", "Rude staff,", "dirty room."]) == [(0, 11), (12, 23), (24, 35)]
    assert align(review, ["Rude staff,", "Great pool."])[1] is None   # out of order: not found after the previous end
    assert align(review, ["no such text"]) == [None]


def test_parse_rejects_bad_label_and_accepts_wrapped_json():
    good = '{"phrases": [{"text": "x", "rewrite": "x", "target": "t", "label": "TAN", "sentiment": "positive", "flag": null}]}'
    assert parse("split_label", "Here you go:\n" + good)[0]["label"] == "TAN"
    with pytest.raises(ValueError):
        parse("split_label", good.replace("TAN", "XXX"))
    with pytest.raises(ValueError):
        parse("split_label", '{"phrases": []}')


def test_cost():
    assert cost_usd(1_000_000, 1_000_000, {"input": 0.3, "output": 2.5}) == pytest.approx(2.8)
