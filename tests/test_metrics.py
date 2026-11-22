import pytest

from hotel_study.metrics import boundary_f1, class_prf, cohen_kappa, kappa_for, mean_kappa, negative_recall

rep = lambda x, y, n: [(x, y)] * n  # noqa: E731
unzip = lambda p: ([a for a, _ in p], [b for _, b in p])  # noqa: E731


def test_textbook_kappa_is_point_four():
    assert cohen_kappa(*unzip(rep("y", "y", 20) + rep("y", "n", 5) + rep("n", "y", 10) + rep("n", "n", 15))) == pytest.approx(0.4)


def test_kappa_edges_match_the_web_app():
    assert cohen_kappa(*unzip(rep("a", "a", 3) + rep("b", "b", 2) + rep("c", "c", 1))) == 1
    assert cohen_kappa(*unzip(rep("y", "y", 1) + rep("y", "n", 1) + rep("n", "y", 1) + rep("n", "n", 1))) == 0
    assert cohen_kappa(*unzip(rep("y", "n", 2) + rep("n", "y", 2))) == -1
    assert cohen_kappa([], []) is None
    assert cohen_kappa(*unzip(rep("a", "a", 4))) is None


def test_one_versus_rest_matches_the_web_app():
    a, b = unzip(rep("TAN", "TAN", 6) + rep("REL", "TAN", 2) + rep("REL", "REL", 2))
    assert kappa_for(a, b, "TAN") == pytest.approx(0.24 / 0.44)
    assert kappa_for(a, b, "EMP") is None


def test_boundary_f1_micro_average_and_symmetry():
    P = lambda *cuts: [(s, e) for s, e in zip((0, *cuts), (*cuts, 100))]  # noqa: E731
    assert boundary_f1([(P(20), P(20))]) == 1
    assert boundary_f1([(P(20), P(30))]) == 0
    assert boundary_f1([(P(20, 40), P(20, 50)), (P(10), P(10))]) == pytest.approx(2 * 2 / (2 * 2 + 1 + 1))  # counts added first
    assert boundary_f1([(P(20), P(30))]) == boundary_f1([(P(30), P(20))])
    assert boundary_f1([(P(), P())]) is None   # no cut points anywhere: undefined


def test_class_scores_and_negative_recall():
    gold = ["negative", "negative", "positive", "neutral"]
    pred = ["negative", "positive", "positive", "negative"]
    assert negative_recall(gold, pred) == 0.5
    assert class_prf(gold, pred, "negative")[0] == pytest.approx(0.5)


def test_mean_kappa_needs_all_four():
    assert mean_kappa([0.8, 0.7, 0.9, 0.6]) == pytest.approx(0.75)
    assert mean_kappa([0.8, None, 0.9, 0.6]) is None
