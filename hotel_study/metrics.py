"""Agreement metrics, mirrored from the web app (frontend/src/stats/kappa.ts and agreement.ts); tests/test_metrics.py shares their fixtures.
Offsets are Unicode code points, half-open [start, end). None means "undefined" (no data, or chance agreement is 1)."""
from collections import Counter


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    n = len(a)
    if n == 0 or n != len(b):
        return None
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] / n * cb.get(k, 0) / n for k in ca)
    return None if pe == 1 else (po - pe) / (1 - pe)


def kappa_for(a: list[str], b: list[str], label: str) -> float | None:
    """One-versus-rest kappa for one label."""
    return cohen_kappa([x == label for x in a], [y == label for y in b])  # type: ignore[list-item]


def boundaries(phrases: list[tuple[int, int]]) -> set[int]:
    """Start offsets of every phrase except the first (the cut points)."""
    return {s for s, _ in sorted(phrases)[1:]}


def boundary_counts(gold: list[tuple[int, int]], pred: list[tuple[int, int]]) -> tuple[int, int, int]:
    g, p = boundaries(gold), boundaries(pred)
    return len(g & p), len(p - g), len(g - p)   # agreed, only predicted, only gold


def prf(tp: int, fp: int, fn: int) -> tuple[float | None, float | None, float | None]:
    pr = tp / (tp + fp) if tp + fp else None
    rc = tp / (tp + fn) if tp + fn else None
    f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None
    return pr, rc, f1


def boundary_f1(reviews: list[tuple[list[tuple[int, int]], list[tuple[int, int]]]]) -> float | None:
    """Micro-averaged over reviews: counts are added before the score is computed."""
    t = [sum(x) for x in zip(*(boundary_counts(g, p) for g, p in reviews))] if reviews else [0, 0, 0]
    return prf(*t)[2]


def class_prf(gold: list[str], pred: list[str], label: str) -> tuple[float | None, float | None, float | None]:
    tp = sum(g == label and p == label for g, p in zip(gold, pred))
    fp = sum(g != label and p == label for g, p in zip(gold, pred))
    fn = sum(g == label and p != label for g, p in zip(gold, pred))
    return prf(tp, fp, fn)


def negative_recall(gold_sent: list[str], pred_sent: list[str]) -> float | None:
    return class_prf(gold_sent, pred_sent, "negative")[1]


def mean_kappa(four: list[float | None]) -> float | None:
    """D1: mean of dimension and sentiment kappa in English and Indonesian (four numbers); None if any is undefined."""
    return None if any(k is None for k in four) else sum(four) / len(four)  # type: ignore[arg-type]
