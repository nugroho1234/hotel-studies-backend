"""Duplicate screen for review text (spec 2026-11-23-duplicate-screen-design.md).

Exact duplicates (same normalised text) and near duplicates (TF-IDF over character n-grams, cosine >= threshold) are
grouped with union-find. The earliest review (published_date, review_id) in a group is the original; the rest are flagged.
Pure functions: thresholds are parameters (config `duplicate_screen`), nothing here touches the database.
"""
import re
import unicodedata
from pathlib import Path

import pandas as pd

from sklearn.feature_extraction.text import TfidfVectorizer

from hotel_study.config import load_config
from hotel_study.db import connect

SCRIPT = "぀-ヿ㐀-鿿가-힣"
ANY = re.compile(f"[{SCRIPT}฀-๿]")  # all characters of the space-less scripts, incl. Thai combining marks
LETTER = re.compile(f"[{SCRIPT}ก-ะาำเ-ๆ]")  # what counts as a word: Thai letters, not tone/vowel marks
CHUNK = 500  # rows per product block; about 280 MB at 47k docs (the char n-gram product is dense)


def normalise(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).lower()
    t = "".join(c for c in t if unicodedata.category(c)[0] not in "PS" and unicodedata.category(c) != "Cf" and not "\ufe00" <= c <= "\ufe0f")  # also joiners and emoji variation selectors
    t = re.sub(r"(.)\1{2,}", r"\1", t)  # padding such as 1000000000 or goodddd would inflate char n-gram similarity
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


def summarise(flags: list[dict], hotel_of: dict[int, int]) -> dict:
    within = sum(hotel_of[f["review_id"]] == hotel_of[f["duplicate_of"]] for f in flags)
    return {"flagged": len(flags), "exact": sum(f["method"] == "exact" for f in flags), "similar": sum(f["method"] == "similar" for f in flags),
            "same_reviewer": sum(f["same_reviewer"] for f in flags), "within_hotel": within, "cross_hotel": len(flags) - within}


def run(out_path: str = "output/duplicate_screen.csv") -> str:
    cfg = load_config()["duplicate_screen"]
    with connect() as conn:  # the block commits (or rolls back) the delete and the inserts together
        rows = [dict(zip(("review_id", "hotel_id", "published_date", "user_id_hash", "text"), r)) for r in conn.execute(
            "SELECT r.review_id, r.hotel_id, r.published_date, r.user_id_hash, coalesce(r.coding_text, r.text) FROM reviews r "
            "JOIN hotels h USING (hotel_id) WHERE r.is_selected AND h.in_final_sample AND coalesce(r.coding_text, r.text) IS NOT NULL").fetchall()]
        flags = find_duplicates(rows, cfg["min_words"], cfg["similarity"], tuple(cfg["ngram_range"]))
        conn.execute("DELETE FROM duplicate_flags")
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO duplicate_flags (review_id, duplicate_of, method, similarity, same_reviewer, run_at) VALUES (%s,%s,%s,%s,%s,now())",
                            [(f["review_id"], f["duplicate_of"], f["method"], round(f["similarity"], 4), f["same_reviewer"]) for f in flags])
    by = {r["review_id"]: r for r in rows}
    hotel_of = {k: r["hotel_id"] for k, r in by.items()}
    skipped = sum(word_count(normalise(r["text"])) < cfg["min_words"] for r in rows)
    Path(out_path).parent.mkdir(exist_ok=True)
    pd.DataFrame([{"review_id": f["review_id"], "duplicate_of": f["duplicate_of"], "hotel_id": by[f["review_id"]]["hotel_id"],
                   "duplicate_of_hotel_id": by[f["duplicate_of"]]["hotel_id"], "method": f["method"], "similarity": round(f["similarity"], 4),
                   "same_reviewer": f["same_reviewer"], "published_date": by[f["review_id"]]["published_date"],
                   "duplicate_of_published_date": by[f["duplicate_of"]]["published_date"], "text": by[f["review_id"]]["text"],
                   "duplicate_of_text": by[f["duplicate_of"]]["text"]} for f in flags]).to_csv(out_path, index=False)
    s = summarise(flags, hotel_of)
    return (f"Screened {len(rows) - skipped} reviews ({skipped} skipped, under {cfg['min_words']} words).\n"
            f"Flagged {s['flagged']}: {s['exact']} exact, {s['similar']} similar (cosine >= {cfg['similarity']}).\n"
            f"Same reviewer: {s['same_reviewer']}. Within one hotel: {s['within_hotel']}, across hotels: {s['cross_hotel']}.\nWrote {out_path}.")
