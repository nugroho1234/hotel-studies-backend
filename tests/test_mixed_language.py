from hotel_study.mixed_language import classify, coding_text, coding_to_original

EN = "Never stay at this hotel. I stayed at Discovery and this hotel for one night each. This hotel is more expensive than Discovery, and does not include the Ancol entrance fee. The rooms are smaller, smelly, and very poorly cleaned."
ID = "Tidak pernah menginap di hotel ini. Saya menginap di Discovery dan hotel ini masing-masing satu malam. Hotel ini lebih mahal daripada Discovery, dan tidak termasuk biaya masuk Ancol. Kamarnya lebih kecil, bau, dan sangat tidak bersih."
KO = "안쫄에서 숙박해야한다면 이호텔은비추\n디스코버리랑 여기랑 두곳 다 숙박해봤는데\n가격저렴한 디스코버리 서비스가 훨씬 나았음\n입장무료표도 제공하는데"


def test_en_id_ko_is_rule1():
    assert classify(f"{EN}\n\n{ID}\n\n{KO}")["outcome"] == "R1"


def test_english_with_korean_tail_is_rule2_and_stripped():
    t = f"{EN}\n\n{KO}"
    c = classify(t)
    assert c["outcome"] == "R2" and "안쫄" not in coding_text(t, c["spans"]) and "Never stay" in coding_text(t, c["spans"])


def test_mainly_korean_is_excluded():
    assert classify("Great hotel!\n\n" + KO * 3)["outcome"] == "R2m"


def test_code_switching_and_single_language_kept():
    assert classify("Kamarnya bersih dan staff very friendly, breakfast enak. Highly recommended!")["outcome"] == "OK"
    assert classify(EN)["outcome"] == "OK" and classify(ID)["outcome"] == "OK"


def test_short_english_with_korean_line_is_kept_not_excluded():
    c = classify("Great hotel, friendly staff and a clean room, would stay again.\n\n좋은 호텔")
    assert c["outcome"] in ("OK", "R2")


def test_coding_offsets_map_back_to_original():
    t = f"{EN}\n\n{KO}"
    c = coding_text(t, classify(t)["spans"])
    m = coding_to_original(t, c)
    assert len(m) == len(c) and all(t[i] == ch for i, ch in zip(m, c)) and m == sorted(m)
