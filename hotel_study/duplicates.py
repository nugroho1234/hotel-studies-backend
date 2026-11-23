"""Duplicate screen for review text (spec 2026-11-23-duplicate-screen-design.md).

Exact duplicates (same normalised text) and near duplicates (TF-IDF over character n-grams, cosine >= threshold) are
grouped with union-find. The earliest review (published_date, review_id) in a group is the original; the rest are flagged.
Pure functions: thresholds are parameters (config `duplicate_screen`), nothing here touches the database.
"""
import re
import unicodedata

from sklearn.feature_extraction.text import TfidfVectorizer

SCRIPT = "぀-ヿ㐀-鿿가-힣"
ANY = re.compile(f"[{SCRIPT}฀-๿]")  # all characters of the space-less scripts, incl. Thai combining marks
LETTER = re.compile(f"[{SCRIPT}ก-ะาำเ-ๆ]")  # what counts as a word: Thai letters, not tone/vowel marks
CHUNK = 500  # rows per product block; about 280 MB at 47k docs (the char n-gram product is dense)


def normalise(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).lower()
    t = "".join(c for c in t if unicodedata.category(c)[0] not in "PS")
    return " ".join(t.split())


def word_count(text: str) -> int:
    # every CJK/kana/Hangul/Thai character counts as one word (no spaces in those scripts)
    return len(LETTER.findall(text)) + len(ANY.sub(" ", text).split())


def find_duplicates(rows: list[dict], min_words: int, similarity: float, ngram_range: tuple[int, int]) -> list[dict]:
    pairs = [(r, normalise(r["text"])) for r in rows]
    pairs = [(r, t) for r, t in pairs if word_count(t) >= min_words]
    if len(pairs) < 2:
        return []
    rows = [r for r, _ in pairs]
    texts = [t for _, t in pairs]
    parent = list(range(len(rows)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        parent[find(a)] = find(b)

    first = {}
    for i, t in enumerate(texts):
        union(i, first.setdefault(t, i))
    m = TfidfVectorizer(analyzer="char_wb", ngram_range=ngram_range).fit_transform(texts).tocsr()
    mt = m.T.tocsc()
    for s in range(0, len(rows), CHUNK):
        # only columns >= s: pairs i<j are covered once; threshold vectorised so no Python loop over the dense product
        p = (m[s:s + CHUNK] @ mt[:, s:]).tocsr()
        p.data[p.data < similarity] = 0
        p.eliminate_zeros()
        p = p.tocoo()
        for a, b in zip(p.row[p.col > p.row], p.col[p.col > p.row]):
            union(s + int(a), s + int(b))

    groups = {}
    for i in range(len(rows)):
        groups.setdefault(find(i), []).append(i)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        o = min(members, key=lambda i: (rows[i]["published_date"], rows[i]["review_id"]))
        for i in members:
            if i == o:
                continue
            same = texts[i] == texts[o]
            ho, hi = rows[o]["user_id_hash"], rows[i]["user_id_hash"]
            out.append({"review_id": rows[i]["review_id"], "duplicate_of": rows[o]["review_id"],
                        "method": "exact" if same else "similar",
                        "similarity": 1.0 if same else float(m[i].multiply(m[o]).sum()),
                        "same_reviewer": ho is not None and ho == hi})
    return sorted(out, key=lambda d: d["review_id"])
