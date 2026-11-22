"""Apply the language rules of the 2026-11-22 decision (study-log.md, "Reviews with several languages") to review text.

Per review (title is not coded and not screened) the text is cut into lines and sentences, each segment gets a language
(script counts for non-Latin script, lingua for Latin script, word segmenters for Chinese, Japanese and Thai; Malay counts as Indonesian), and the rules run in order:
  R1  parallel English and Indonesian versions of the same content   -> excluded
  R2m mainly another language (English+Indonesian words <= half)       -> excluded
  R4  other language mixed in throughout (cannot be separated)        -> excluded
  R2  separable other-language segments in an English/Indonesian review -> eligible, segments removed from the coding text
  R3  English and Indonesian mixed by one author                       -> eligible, unchanged
  OK  nothing to do. Isolated foreign words, names and loanwords (1.2) never count.
The output is a proposal that the lead researcher confirms; nothing here changes the database.
"""
import json
from pathlib import Path
import re

import pandas as pd

from hotel_study.db import connect

SCRIPTS = {"hangul": "가-힣ᄀ-ᇿ", "cjk": "一-鿿", "kana": "぀-ヿ", "cyrillic": "Ѐ-ӿ",
           "arabic": "؀-ۿݐ-ݿ", "thai": "฀-๿", "devanagari": "ऀ-ॿ", "hebrew": "֐-׿"}
_seg = {}
MIN_FOREIGN = {"latin": 4, "words": 3}  # shortest segment that counts as separable text (1.2: isolated words do not)
MIN_CONF = 0.8
COMMON = set("the and is was to of in for with we our very but not it this that are dan yang di ke dengan untuk saya ini itu tidak sangat ada juga".split())
MIN_RUN = 15  # words an English or an Indonesian version needs to count as a "version" (Rule 1)
_det = None


def detector():
    global _det
    if _det is None:
        from lingua import Language as L, LanguageDetectorBuilder
        langs = [L.ENGLISH, L.INDONESIAN, L.MALAY, L.FRENCH, L.GERMAN, L.SPANISH, L.DUTCH, L.ITALIAN, L.PORTUGUESE, L.RUSSIAN, L.TURKISH,
                 L.POLISH, L.SWEDISH, L.DANISH, L.VIETNAMESE, L.CHINESE, L.JAPANESE, L.KOREAN, L.ARABIC, L.THAI, L.HINDI]
        _det = LanguageDetectorBuilder.from_languages(*langs).with_preloaded_language_models().build()
    return _det


def segments(text: str) -> list[tuple[int, int]]:
    """(start, end) of each non-empty line, cut further at sentence ends."""
    out = []
    for m in re.finditer(r"[^\n\r]+", text):
        base, line = m.start(), m.group()
        pos = 0
        for s in re.finditer(r"(?<=[.!?。！？])\s+", line):
            out.append((base + pos, base + s.start()))
            pos = s.end()
        out.append((base + pos, base + len(line)))
    out = [(a, b) for a, b in out if text[a:b].strip()]
    # cut again where a run of non-Latin script starts or ends inside a segment
    fs = "".join(SCRIPTS.values()) + "\u3000-\u303f\uff00-\uffef"  # plus CJK punctuation and full-width forms
    run = re.compile(f"[{fs}](?:[{fs}\\s,.!?~^…ㅎㅋ]*[{fs}])?")
    final = []
    for a, b in out:
        pos = a
        for m in run.finditer(text, a, b):
            if m.start() > pos:
                final.append((pos, m.start()))
            final.append((m.start(), m.end()))
            pos = m.end()
        if pos < b:
            final.append((pos, b))
    return [(a, b) for a, b in final if text[a:b].strip()]


def count_words(seg: str, lang: str) -> int:
    """Words in a segment. Chinese, Japanese and Thai have no spaces, so they go through word segmenters (jieba, fugashi/MeCab, PyThaiNLP)."""
    if lang in ("cjk", "zh"):
        if "jieba" not in _seg:
            import jieba
            jieba.setLogLevel(60)
            _seg["jieba"] = jieba
        return sum(any(c.isalnum() for c in w) for w in _seg["jieba"].cut(seg))
    if lang == "ja":
        if "mecab" not in _seg:
            import fugashi
            _seg["mecab"] = fugashi.Tagger()
        return sum(any(c.isalnum() for c in w.surface) for w in _seg["mecab"](seg))
    if lang == "thai":
        from pythainlp.tokenize import word_tokenize
        return sum(any(c.isalnum() for c in w) for w in word_tokenize(seg))
    return len(seg.split())


def label(seg: str) -> tuple[str, int, bool]:
    """(language, words, big enough to be separable). Language: en, id, a script name, a lingua ISO code, or 'unk'."""
    letters = [c for c in seg if c.isalpha()]
    if not letters:
        return "unk", 0, False
    counts = {n: len(re.findall(f"[{r}]", seg)) for n, r in SCRIPTS.items()}
    top = max(counts, key=counts.get)
    if counts[top] > 0.5 * len(letters):
        lang = "ja" if top == "kana" or (top == "cjk" and counts["kana"]) else top
        n = count_words(seg, lang)
        return lang, n, n >= MIN_FOREIGN["words"]
    n = len(re.findall(r"[^\W\d_]+", seg))
    if n < 3:
        return "unk", n, False
    conf: dict[str, float] = {}
    for c in detector().compute_language_confidence_values(seg):
        code = c.language.iso_code_639_1.name.lower()
        code = "id" if code == "ms" else code  # Malay is Indonesian unless the lead researcher says otherwise
        conf[code] = conf.get(code, 0) + c.value
    code = max(conf, key=conf.get)
    toks = re.findall(r"[^\W\d_]+", seg.lower())
    if code not in ("en", "id") and conf[code] < 0.97 and sum(t in COMMON for t in toks) >= 2:
        return "unk", n, False  # e.g. English typed on a Turkish keyboard
    if code in ("en", "id"):
        return (code, n, True) if conf[code] >= 0.4 else ("unk", n, False)
    return (code, n, True) if conf[code] >= MIN_CONF and n >= MIN_FOREIGN["latin"] else ("unk", n, False)


def classify(text: str, keep: bool = False) -> dict:
    """keep: the owner judged this borderline review as mainly English or Indonesian, so it is never Rule 2m."""
    segs = segments(text)
    lab = [label(text[a:b]) for a, b in segs]
    # segments as (lang, words, start, end); language 'unk' or a too-small foreign segment is neutral (stays in the coding text)
    rows = []
    for (a, b), (lang, n, big) in zip(segs, lab):
        if lang in ("en", "id") and big:
            kind = lang
        elif lang not in ("en", "id", "unk") and big:
            kind = "foreign"
        else:
            kind = "neutral"
        rows.append((kind, lang, n, a, b))
    w = {k: sum(r[2] for r in rows if r[0] == k) for k in ("en", "id", "foreign", "neutral")}
    total = sum(w.values())
    enid = w["en"] + w["id"] + w["neutral"]
    majority = "id" if w["id"] > w["en"] else "en"
    out = {"outcome": "OK", "rule": "", "reason": "", "spans": [], "majority": majority, "words": w, "foreign_share": round(w["foreign"] / total, 2) if total else 0.0}
    # Rule 1: one English and one Indonesian version of the same content, as separate blocks
    runs = []  # [lang, words, start, end, [words per segment]]
    for k, lang, n, a, b in rows:
        if k in ("en", "id"):
            if runs and runs[-1][0] == k:
                runs[-1][1] += n; runs[-1][3] = b; runs[-1][4].append(n)
            else:
                runs.append([k, n, a, b, [n]])
    en_r = max((r for r in runs if r[0] == "en"), key=lambda r: r[1], default=None)
    id_r = max((r for r in runs if r[0] == "id"), key=lambda r: r[1], default=None)
    if en_r and id_r and min(en_r[1], id_r[1]) >= MIN_RUN and len(runs) <= 3:
        first, second = sorted((en_r, id_r), key=lambda r: r[2])
        ratio = min(en_r[1], id_r[1]) / max(en_r[1], id_r[1])
        anchors = lambda r: set(re.findall(r"\b\d+\b|\b[A-Z][a-z]{2,}\b", text[r[2]:r[3]]))
        shared = len(anchors(en_r) & anchors(id_r))
        a1, a2 = en_r[4], id_r[4]
        aligned = len(a1) == len(a2) >= 3 and all(min(x, y) / max(x, y) >= 0.5 for x, y in zip(a1, a2))
        # a translated copy is a separate block (line break between the versions) that repeats the same names or numbers, or matches sentence by sentence
        if "\n" in text[first[3]:second[2]] and ratio >= 0.5 and (shared >= 1 or aligned):
            out["parts"] = tuple("\n".join(text[a:b] for k, _, _, a, b in rows if k == lang) for lang in ("en", "id"))
            why = f"English {en_r[1]} words and Indonesian {id_r[1]} words in separate blocks (ratio {ratio:.2f}); {shared} shared names or numbers" + ("; sentence-aligned" if aligned else "")
            if ratio >= 0.7 and min(en_r[1], id_r[1]) >= 20 and (shared >= 2 or aligned):
                return {**out, "outcome": "R1", "rule": "Rule 1", "reason": why}
            return {**out, "outcome": "R1?", "rule": "Rule 1 or Rule 3, lead to judge", "reason": why + "; may be one author continuing in the other language"}
    foreign = [r for r in rows if r[0] == "foreign"]
    if foreign and w["foreign"] > 0.5 * total and not keep:
        return {**out, "outcome": "R2m", "rule": "Rule 2 (mainly another language)", "reason": f"{w['foreign']} of {total} words in {sorted({r[1] for r in foreign})}"}
    if foreign:
        order = [r[0] == "foreign" for r in rows if r[0] != "neutral"]
        switches = sum(x != y for x, y in zip(order, order[1:]))
        mixed_lines = 0
        for ln in re.finditer(r"[^\n\r]+", text):
            seg = ln.group()
            nl = len(re.findall("[A-Za-z]{2,}", seg))
            nf = sum(len(re.findall(f"[{r}]", seg)) for r in SCRIPTS.values())
            mixed_lines += nl >= 4 and nf >= 3
        if switches >= 4 or mixed_lines >= 2:
            return {**out, "outcome": "R4", "rule": "Rule 4", "reason": f"other-language text alternates with English or Indonesian ({switches} switches, {mixed_lines} mixed lines)"}
        drop = {i for i, r in enumerate(rows) if r[0] == "foreign"}
        for i, r in enumerate(rows):  # a small leftover in the same script, next to a removed block, goes with it
            if r[0] == "neutral" and (r[1] in SCRIPTS or r[1] == "ja") and ((i - 1) in drop or (i + 1) in drop):
                drop.add(i)
        return {**out, "outcome": "R2", "rule": "Rule 2", "spans": [[rows[i][3], rows[i][4]] for i in sorted(drop)],
                "reason": f"{w['foreign']} words in {sorted({r[1] for r in foreign})} removed; {enid} English or Indonesian words remain"}
    if w["en"] >= 12 and w["id"] >= 12:
        return {**out, "outcome": "R3", "rule": "Rule 3", "reason": f"English {w['en']} and Indonesian {w['id']} words mixed by one author"}
    return out


def coding_text(text: str, spans: list) -> str:
    """The review text with the given (start, end) spans removed, blank runs collapsed."""
    for a, b in sorted(spans, reverse=True):
        text = text[:a] + text[b:]
    lines = [ln for ln in text.split("\n") if not ln.strip() or any(c.isalnum() for c in ln)]  # drop lines left with only punctuation
    return re.sub(r"\n\s*\n+", "\n\n", "\n".join(lines)).strip()


def coding_to_original(text: str, coding: str) -> list[int]:
    """Original-text index of every character of the coding text. The coding text only deletes characters, so each one is found in order."""
    out, i = [], 0
    for ch in coding:
        i = text.index(ch, i)
        out.append(i)
        i += 1
    return out


def _keep_ids() -> set:
    return set(pd.read_csv(Path(__file__).resolve().parents[1] / "config" / "language_borderline_decisions.csv").query("decision == 'keep'").review_id)


def _work(rows):
    out = []
    keep = _keep_ids()
    for rid, text in rows:
        c = classify(text or "", rid in keep)
        out.append((rid, c))
    return out


def classify_pool(conn) -> tuple[list[dict], dict]:
    """Classify every language-eligible review. Returns (rows as dicts, {review_id: classification})."""
    from concurrent.futures import ProcessPoolExecutor
    conn.execute("SET statement_timeout = '300s'")
    rows = conn.execute(
        "SELECT r.review_id, r.hotel_id, h.hotel_name, h.destination, h.final_star_rating, r.published_date, r.language, r.is_selected, "
        "r.selection_rank, r.text FROM reviews r JOIN hotels h USING (hotel_id) WHERE r.lang_ok ORDER BY r.review_id").fetchall()
    cols = ["review_id", "hotel_id", "hotel_name", "destination", "star", "published_date", "language", "is_selected", "selection_rank", "text"]
    chunks = [[(r[0], r[9]) for r in rows[i::8]] for i in range(8)]
    with ProcessPoolExecutor(8) as ex:
        res = {rid: c for part in ex.map(_work, chunks) for rid, c in part}
    return [dict(zip(cols, r)) for r in rows], res


def scan(out_path: str = "output/language_rules_proposal.csv", only_flagged: str | None = "output/mixed_language_review.csv") -> str:
    """Classify every eligible review (read-only) and write the proposal CSV with the rule and reason for each non-OK review."""
    conn = connect()
    try:
        allrows, res = classify_pool(conn)
    finally:
        conn.close()
    cols = ["review_id", "hotel_id", "hotel_name", "destination", "star", "published_date", "language", "is_selected", "selection_rank", "text"]
    rows = [tuple(d[k] for k in cols) for d in allrows]
    old = {}
    try:
        o = pd.read_csv(only_flagged) if only_flagged else None
        old = dict(zip(o["review_id"], o["decision"])) if o is not None else {}
    except OSError:
        pass
    out = []
    for r in rows:
        d = dict(zip(cols, r)); c = res[d["review_id"]]
        if c["outcome"] == "OK":
            continue
        out.append({**{k: d[k] for k in cols[:9]}, "outcome": c["outcome"], "rule": c["rule"], "reason": c["reason"], "language_variable": c["majority"],
                    "foreign_share": c["foreign_share"], "strip_spans": json.dumps(c["spans"]), "text": d["text"], "coding_text": coding_text(d["text"], c["spans"]) if c["spans"] else "",
                    "earlier_decision": old.get(d["review_id"], "")})
    df = pd.DataFrame(out)
    df.to_csv(out_path, index=False)
    r13 = [{"review_id": o["review_id"], "hotel_name": o["hotel_name"], "is_selected": o["is_selected"], "proposed": "Rule 1 (clear)" if o["outcome"] == "R1" else "Rule 1 or Rule 3 (judge)",
            "reason": o["reason"], "review_text": o["text"], "english_part": res[o["review_id"]]["parts"][0], "indonesian_part": res[o["review_id"]]["parts"][1],
            "processed_text_if_rule3": o["text"], "your_decision": ""} for o in out if o["outcome"] in ("R1", "R1?")]
    pd.DataFrame(r13).to_csv(out_path.replace("proposal", "rule1_or_rule3"), index=False)
    return f"Classified {len(rows)} eligible reviews; {len(df)} need a rule ({df['outcome'].value_counts().to_dict()}), {int(df['is_selected'].sum())} in the selected sample. Wrote {out_path}."
