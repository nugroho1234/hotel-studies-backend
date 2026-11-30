"""AHP expert questionnaire (Paper 1, H4/RQ3): comparison matrix, priorities, consistency, aggregation, per-expert layout, link tokens.
The same eigenvector/CR rules are in frontend/src/ahp/math.ts with the same fixtures."""
import hashlib
import math
import random
import secrets
import string
from itertools import combinations

import numpy as np

DIMS = ["TAN", "REL", "RES", "ASR", "EMP"]
PAIRS = list(combinations(DIMS, 2))   # 10 pairs, (i, j) in DIMS order
RANDOM_INDEX = 1.12                    # Saaty's random index for five criteria (registered)
CLASSES = [3, 4, 5]
SEED = 42                              # registered; combined with the expert's serial, so each expert has an own order
_ALPHABET = string.ascii_letters + string.digits


def matrix_from_answers(answers: list[dict]) -> np.ndarray:
    """answers: pair_i, pair_j, favours ('i', 'j' or 'equal'), intensity (1-9). All ten pairs required."""
    seen = {(a["pair_i"], a["pair_j"]): a for a in answers}
    if set(seen) != set(PAIRS) or len(answers) != len(PAIRS):
        raise ValueError("need exactly the ten pairs")
    A = np.ones((5, 5))
    for (i, j), a in seen.items():
        n, f = float(a["intensity"]), a["favours"]
        if f not in ("i", "j", "equal") or not 1 <= n <= 9 or (f == "equal") != (n == 1):
            raise ValueError(f"bad answer for {i}-{j}: {a}")
        v = n if f == "i" else 1 / n if f == "j" else 1.0
        x, y = DIMS.index(i), DIMS.index(j)
        A[x, y], A[y, x] = v, 1 / v
    return A


def priorities(A: np.ndarray) -> tuple[list[float], float]:
    """Principal eigenvector (sums to 1) and consistency ratio ((lambda_max - n) / (n - 1) / RI)."""
    n = len(A)
    vals, vecs = np.linalg.eig(A)
    k = int(np.argmax(vals.real))
    w = np.abs(vecs[:, k].real)
    w = w / w.sum()
    return w.tolist(), float(((vals[k].real - n) / (n - 1)) / RANDOM_INDEX)


def geometric_mean_weights(weights: list[list[float]]) -> list[float]:
    """Across experts, per dimension, then normalised to sum 1 (Forman and Peniwati, 1998)."""
    g = [math.exp(sum(math.log(w[d]) for w in weights) / len(weights)) for d in range(len(weights[0]))]
    return [x / sum(g) for x in g]


def make_layout(serial: int) -> dict:
    """Order of the three class blocks, of the ten pairs in each block, and which dimension is on the left; drawn once per expert."""
    rng = random.Random(SEED + serial)
    blocks = CLASSES[:]
    rng.shuffle(blocks)
    classes = {}
    for c in CLASSES:
        pairs = PAIRS[:]
        rng.shuffle(pairs)
        classes[str(c)] = [{"pair": list(p), "left": rng.choice(p)} for p in pairs]
    return {"block_order": blocks, "classes": classes}


def new_token() -> str:
    """16 random characters from a cryptographically secure generator (the pseudonym code promised in the ethics form)."""
    return "".join(secrets.choice(_ALPHABET) for _ in range(16))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
