import math

import pytest

from hotel_study.ahp import DIMS, PAIRS, geometric_mean_weights, hash_token, make_layout, matrix_from_answers, new_token, priorities

# Shared with frontend/src/ahp/math.test.ts: same matrix, same expected numbers.
FIXED = {("TAN", "REL"): ("i", 3), ("TAN", "RES"): ("i", 5), ("TAN", "ASR"): ("i", 7), ("TAN", "EMP"): ("i", 9),
         ("REL", "RES"): ("i", 3), ("REL", "ASR"): ("i", 5), ("REL", "EMP"): ("i", 7),
         ("RES", "ASR"): ("j", 3), ("RES", "EMP"): ("i", 2), ("ASR", "EMP"): ("i", 4)}
FIXED_W = [0.514863, 0.270196, 0.069096, 0.109727, 0.036118]


def answers(d):
    return [{"pair_i": i, "pair_j": j, "favours": f, "intensity": n} for (i, j), (f, n) in d.items()]


def test_pairs_are_the_ten_combinations():
    assert DIMS == ["TAN", "REL", "RES", "ASR", "EMP"] and len(PAIRS) == 10 and PAIRS[0] == ("TAN", "REL") and PAIRS[-1] == ("ASR", "EMP")


def test_fixed_matrix_weights_and_cr():
    w, cr = priorities(matrix_from_answers(answers(FIXED)))
    assert [round(x, 6) for x in w] == FIXED_W and round(cr, 6) == 0.082273 and math.isclose(sum(w), 1)


def test_consistent_matrix_has_cr_zero():
    base = {"TAN": 4, "REL": 2, "RES": 1, "ASR": 1, "EMP": 1}  # ratios of weights; every pair is a whole number or its inverse
    a = [{"pair_i": i, "pair_j": j, "favours": "i" if base[i] > base[j] else "j" if base[i] < base[j] else "equal",
          "intensity": max(base[i] / base[j], base[j] / base[i])} for i, j in PAIRS]
    w, cr = priorities(matrix_from_answers(a))
    assert abs(cr) < 1e-9 and [round(x, 4) for x in w] == [0.4444, 0.2222, 0.1111, 0.1111, 0.1111]


def test_incomplete_or_bad_answers_raise():
    with pytest.raises(ValueError):
        matrix_from_answers(answers(FIXED)[:9])
    with pytest.raises(ValueError):
        matrix_from_answers([{"pair_i": "TAN", "pair_j": "REL", "favours": "equal", "intensity": 3}] + answers(FIXED)[1:])


def test_geometric_mean_normalised():
    g = geometric_mean_weights([[0.5, 0.25, 0.25], [0.25, 0.5, 0.25]])
    assert math.isclose(sum(g), 1) and g[0] == g[1] and g[2] < g[0]
    assert math.isclose(g[0], math.sqrt(0.125) / (2 * math.sqrt(0.125) + 0.25))


def test_layout_is_deterministic_per_serial_and_complete():
    a, b, c = make_layout(1), make_layout(1), make_layout(2)
    assert a == b and a != c
    assert sorted(a["block_order"]) == [3, 4, 5]
    for cls in ("3", "4", "5"):
        assert sorted(map(tuple, (p["pair"] for p in a["classes"][cls]))) == sorted(PAIRS)
        assert all(p["left"] in p["pair"] for p in a["classes"][cls])


def test_token_and_hash():
    t = new_token()
    assert len(t) == 16 and t.isalnum() and new_token() != t
    assert len(hash_token(t)) == 64 and hash_token(t) == hash_token(t)
