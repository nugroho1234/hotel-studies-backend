import pytest

from hotel_study.llm_stage import align, cost_usd, parse


def test_align_finds_phrases_in_order_and_flags_missing():
    review = "Great pool. Rude staff, dirty room."
    assert align(review, ["Great pool.", "Rude staff,", "dirty room."]) == [(0, 11), (12, 23), (24, 35)]
    assert align(review, ["Rude staff,", "Great pool."])[1] is None   # out of order: not found after the previous end
    assert align(review, ["no such text"]) == [None]


ITEM_JSON = '{"text": "x", "rewrite": "x", "target": "t", "label": "TAN", "sentiment": "positive", "flags": []}'
GOOD = '{"phrases": [' + ITEM_JSON + '], "not_guest": false}'
GOOD_L = '{"labels": [{"n": 1, "rewrite": "x", "target": "t", "label": "TAN", "sentiment": "positive", "flags": []}], "not_guest": true}'


def test_parse_rejects_bad_label_and_accepts_wrapped_json():
    items, ng = parse("split_label", "Here you go:\n" + GOOD)
    assert items[0]["label"] == "TAN" and ng is False
    with pytest.raises(ValueError):
        parse("split_label", GOOD.replace("TAN", "XXX"))
    with pytest.raises(ValueError):
        parse("split_label", '{"phrases": [], "not_guest": false}')


def test_parse_not_guest_required_bool():
    assert parse("label_only", GOOD_L)[1] is True
    for rt, good in (("split_label", GOOD), ("label_only", GOOD_L)):
        key = "phrases" if rt == "split_label" else "labels"
        with pytest.raises(ValueError):
            parse(rt, good.replace(', "not_guest": false', "").replace(', "not_guest": true', ""))
        with pytest.raises(ValueError):
            parse(rt, good.replace("false", '"no"').replace(': true}', ': "no"}'))


def test_cost():
    assert cost_usd(1_000_000, 1_000_000, {"input": 0.3, "output": 2.5}) == pytest.approx(2.8)


def test_flags_codebook_v02():
    ok = GOOD_L.replace('"flags": []', '"flags": ["name_sign_off", "day_visitor"]')
    assert parse("label_only", ok)[0][0]["flags"] == ["name_sign_off", "day_visitor"]
    assert parse("label_only", GOOD_L.replace(', "flags": []', ""))[0][0]["flags"] == []   # omitted = none
    for bad in ('["referent"]', '["unclear_referent"]', '"sarcasm"'):   # unclear referent is removed in v0.3
        with pytest.raises(ValueError):
            parse("label_only", GOOD_L.replace("[]", bad, 1))
