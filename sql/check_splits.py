"""Rolled-back check of the real save path: save_splits RPC -> human_splits, as a coder, on codebook v0.2 test cases.
Run: .venv/bin/python sql/check_splits.py   (needs the training set open and one coder; nothing persists)."""
import json
from hotel_study.db import connect

CASES = [  # text, phrases [(start, end)] as expected in code points, and the text of each phrase
    ("The room is old but clean.", [(0, 15), (16, 26)]),
    ("Thank you for the suprise,Hendrik.😁 Great stay!", [(0, 34), (34, 35), (36, 47)]),
    ("Nice pool 👍🏻 but slow check-in.", [(0, 12), (13, 31)]),
    ("Thank you for the suprise,Hendrik. 😁Great stay!", [(0, 34), (35, 36), (36, 47)]),
]
conn = connect()
try:
    coder = conn.execute("SELECT user_id FROM profiles WHERE role='coder' ORDER BY user_id LIMIT 1").fetchone()[0]
    revs = [r[0] for r in conn.execute("SELECT review_id FROM reviews WHERE is_training AND is_selected ORDER BY review_id LIMIT %s", (len(CASES) + 1,)).fetchall()]
    assert not conn.execute("SELECT 1 FROM human_splits WHERE review_id = ANY(%s)", (revs,)).fetchone(), "reviews already have splits"
    for rid, (text, _) in zip(revs, CASES):
        conn.execute("UPDATE reviews SET text = %s, coding_text = NULL WHERE review_id = %s", (text, rid))
    conn.execute("UPDATE set_access SET is_open = true WHERE set_name = 'training'")
    conn.execute("SET LOCAL role authenticated")
    conn.execute("SELECT set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": str(coder), "role": "authenticated"}),))
    for rid, (text, spans) in zip(revs, CASES):
        cp = list(text)
        payload = [{"start": a, "end": b, "text": "".join(cp[a:b])} for a, b in spans]  # what the frontend sends
        conn.execute("SELECT save_splits(%s, %s::jsonb)", (rid, json.dumps(payload)))
        got = conn.execute("SELECT start_offset, end_offset, span_text FROM human_splits WHERE review_id=%s AND coder=%s ORDER BY start_offset", (rid, coder)).fetchall()
        print("OK " if [(g[0], g[1]) for g in got] == spans else "FAIL", repr(text), [(g[0], g[1], g[2]) for g in got])
        assert [(g[0], g[1]) for g in got] == spans
    # a save whose text does not match the review at those offsets must be rejected (and leave the earlier save intact)
    for bad in ([{"start": 0, "end": 15, "text": "The room is ol"}], [{"start": 0, "end": 16, "text": "The room is old "}]):
        conn.execute("SAVEPOINT s")
        try:
            conn.execute("SELECT save_splits(%s, %s::jsonb)", (revs[0], json.dumps(bad)))
            raise SystemExit("FAIL: bad save accepted " + str(bad))
        except Exception as e:
            conn.execute("ROLLBACK TO s")
            print("rejected:", str(e).splitlines()[0])
    # frozen text: splits exist, so a text change is refused
    conn.execute("RESET role")
    conn.execute("SAVEPOINT s2")
    try:
        conn.execute("UPDATE reviews SET text = text || ' x' WHERE review_id = %s", (revs[0],))
        raise SystemExit("FAIL: text change accepted")
    except Exception as e:
        conn.execute("ROLLBACK TO s2")
        print("guard:", str(e).splitlines()[0])
    conn.execute("UPDATE reviews SET text = text WHERE review_id = %s", (revs[0],))  # no real change: allowed
    print("all checks passed")
finally:
    conn.rollback()
    conn.close()
