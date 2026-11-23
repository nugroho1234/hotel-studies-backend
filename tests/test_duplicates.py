from datetime import date

from sklearn.feature_extraction.text import TfidfVectorizer

from hotel_study.duplicates import find_duplicates, normalise, word_count

NG = (3, 5)


def row(i, text, d=date(2024, 1, 1), user=None, hotel=1):
    return {"review_id": i, "hotel_id": hotel, "published_date": d, "user_id_hash": user, "text": text}


def run(rows):
    return find_duplicates(rows, min_words=8, similarity=0.90, ngram_range=NG)


def cosines(texts):
    m = TfidfVectorizer(analyzer="char_wb", ngram_range=NG).fit_transform([normalise(t) for t in texts])
    return (m @ m.T).toarray()


BASE = "the room was clean and the staff were friendly and helpful during our stay at this lovely hotel near the beach"
A = BASE
B = BASE.replace("beach", "pool")
C = B.replace("lovely", "nice")
SHORT12 = "the room was clean and the staff were very friendly and helpful"


def test_word_count_whitespace_and_cjk():
    assert word_count("one two three") == 3
    assert word_count("ホテルは良い") == 6


def test_normalise():
    assert normalise(" Great  Hotel!! ") == "great hotel"


def test_exact_duplicate_earliest_is_original():
    t = "Very nice hotel with great breakfast and kind staff"
    out = run([row(2, t, date(2024, 5, 1)), row(1, t.upper() + "!", date(2024, 6, 1))])
    assert out == [{"review_id": 1, "duplicate_of": 2, "method": "exact", "similarity": 1.0, "same_reviewer": False}]


def test_tie_by_review_id():
    t = "Very nice hotel with great breakfast and kind staff"
    out = run([row(5, t), row(3, t)])
    assert [(o["review_id"], o["duplicate_of"]) for o in out] == [(5, 3)]


def test_near_duplicate_similar():
    a, b = SHORT12, SHORT12.replace("room", "rooms")
    assert word_count(a) == 12 and 0.90 <= cosines([a, b])[0, 1] < 1.0
    out = run([row(1, a, date(2024, 1, 1)), row(2, b, date(2024, 1, 2))])
    assert len(out) == 1 and out[0]["review_id"] == 2 and out[0]["duplicate_of"] == 1
    assert out[0]["method"] == "similar" and 0.90 <= out[0]["similarity"] < 1.0


def test_chain_one_group():
    c = cosines([A, B, C])
    assert c[0, 1] >= 0.90 and c[1, 2] >= 0.90 and c[0, 2] < 0.90
    out = run([row(1, A, date(2024, 1, 1)), row(2, B, date(2024, 1, 2)), row(3, C, date(2024, 1, 3))])
    assert sorted((o["review_id"], o["duplicate_of"]) for o in out) == [(2, 1), (3, 1)]
    assert all(o["method"] == "similar" for o in out)
    assert abs(next(o for o in out if o["review_id"] == 3)["similarity"] - c[0, 2]) < 1e-9


def test_short_texts_never_flagged():
    seven = "great hotel with very friendly staff here"
    assert word_count(seven) == 7
    assert run([row(1, "Good hotel"), row(2, "Good hotel"), row(3, seven), row(4, seven)]) == []


def test_same_reviewer_flag():
    t = "Very nice hotel with great breakfast and kind staff"
    flag = lambda u1, u2: run([row(1, t, user=u1), row(2, t, user=u2)])[0]["same_reviewer"]
    assert flag("h", "h") is True
    assert flag(None, None) is False
    assert flag("h", "x") is False


def test_different_texts_no_flags():
    assert run([row(1, A), row(2, "Kamar bersih dan pelayanan sangat ramah, sarapan enak sekali, lokasi dekat pantai")]) == []


def test_thai_marks_not_counted():
    assert word_count("สวัสดี") == 4  # letters ส ว ส ด; marks ั ี excluded


def test_chunk_boundary(monkeypatch):
    import hotel_study.duplicates as d
    monkeypatch.setattr(d, "CHUNK", 2)
    rows = [row(1, A, date(2024, 1, 1)), row(9, "Kamar bersih dan pelayanan sangat ramah, sarapan enak sekali, lokasi dekat pantai"),
            row(2, B, date(2024, 1, 2)), row(8, "completely other words about parking and a long wait at reception desk today"),
            row(3, C, date(2024, 1, 3))]
    assert sorted((o["review_id"], o["duplicate_of"]) for o in run(rows)) == [(2, 1), (3, 1)]


def test_several_groups():
    t1, t2 = "Very nice hotel with great breakfast and kind staff", "Kamar bersih dan pelayanan sangat ramah, sarapan enak sekali"
    rows = [row(1, t1), row(2, t2), row(3, t1), row(4, t2), row(5, t1), row(6, "unique review about the airport shuttle and late check in")]
    assert sorted((o["review_id"], o["duplicate_of"]) for o in run(rows)) == [(3, 1), (4, 2), (5, 1)]


def test_summarise():
    from hotel_study.duplicates import summarise
    flags = [{"review_id": 2, "duplicate_of": 1, "method": "exact", "similarity": 1.0, "same_reviewer": True},
             {"review_id": 4, "duplicate_of": 3, "method": "similar", "similarity": 0.93, "same_reviewer": False}]
    assert summarise(flags, {1: 10, 2: 10, 3: 10, 4: 20}) == {"flagged": 2, "exact": 1, "similar": 1, "same_reviewer": 1, "within_hotel": 1, "cross_hotel": 1}


def test_normalise_collapses_runs_of_three_or_more():
    assert normalise("Good 1000000000000") == "good 10"
    assert normalise("goodddd") == "good"  # a double letter such as the oo in "good" is kept
    assert normalise("so soo sooo") == "so soo so"


def test_padding_does_not_make_unrelated_reviews_similar():
    pad = " 1" + "0" * 200
    a = "Sangat memuaskan kamar bersih rapih staf ramah lokasi strategis dekat pantai" + pad
    b = "Terrible stay noisy room rude reception broken air conditioner never again here" + pad
    assert run([row(1, a), row(2, b)]) == []


def test_normalise_drops_emoji_joiners_and_variation_selectors():
    assert normalise("Mantap❤️‍\U0001f525❤️‍\U0001f525❤️‍\U0001f525") == "mantap"
    assert normalise("ok \U0001f44d\U0001f3fb\U0001f44d\U0001f3fb") == "ok"
