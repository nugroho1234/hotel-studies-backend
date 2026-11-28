"""Rolled-back check of the training practice: coder splits and labels their own phrases, lead views and resets, nothing reaches the real data. Nothing persists."""
import json
from hotel_study.db import connect

def as_user(conn, uid):
    conn.execute("RESET role")
    conn.execute("SET LOCAL role authenticated")
    conn.execute("SELECT set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": str(uid), "role": "authenticated"}),))

def fails(conn, sql, args=()):
    conn.execute("SAVEPOINT f")
    try:
        conn.execute(sql, args)
    except Exception as e:
        conn.execute("ROLLBACK TO f")
        return str(e).splitlines()[0]
    raise SystemExit("FAIL: accepted " + sql)

conn = connect()
try:
    coders = [r[0] for r in conn.execute("SELECT user_id FROM profiles WHERE role='coder' ORDER BY user_id LIMIT 2").fetchall()]
    lead = conn.execute("SELECT user_id FROM profiles WHERE role='lead' LIMIT 1").fetchone()[0]
    r1, r2, dev = [r[0] for r in conn.execute("SELECT review_id FROM reviews WHERE is_training AND is_selected ORDER BY review_id LIMIT 2").fetchall()] + [conn.execute("SELECT review_id FROM reviews WHERE gold_set='dev_set' ORDER BY review_id LIMIT 1").fetchone()[0]]
    conn.execute("UPDATE set_access SET is_open = true WHERE set_name = 'training'")
    body = {r: conn.execute("SELECT coalesce(coding_text, text) FROM reviews WHERE review_id=%s", (r,)).fetchone()[0] for r in (r1, r2)}
    a, b = coders

    as_user(conn, a)
    assert conn.execute("SELECT count(*) FROM training_label_queue()").fetchone()[0] == 0   # nothing split yet
    t = body[r1]
    S, E_ = len(t) - len(t.lstrip()), len(t.rstrip())   # a phrase may not start or end with whitespace
    W = json.dumps([{"start": S, "end": E_, "text": t[S:E_]}])
    conn.execute("SELECT save_splits(%s, %s::jsonb)", (r1, W))
    q = conn.execute("SELECT review_id, start_offset, end_offset, dimension FROM training_label_queue()").fetchall()
    assert q == [(r1, S, E_, None)], q
    print("fully split review appears:", q)
    print("label of an unsplit span:", fails(conn, "SELECT save_training_label(%s, %s, %s, 'TAN', 'positive')", (r1, S, S + 1)))
    print("label of a dev review:", fails(conn, "SELECT save_training_label(%s, 0, 3, 'TAN', 'positive')", (dev,)))
    print("bad label:", fails(conn, "SELECT save_training_label(%s, %s, %s, 'XXX', 'positive')", (r1, S, E_)))
    conn.execute("SELECT save_training_label(%s, %s, %s, 'TAN', 'negative')", (r1, S, E_))
    conn.execute("SELECT save_training_label(%s, %s, %s, 'REL', 'negative')", (r1, S, E_))   # change it again: one row
    assert conn.execute("SELECT dimension, sentiment FROM training_label_queue()").fetchone() == ("REL", "negative")
    print("bad flag:", fails(conn, "SELECT save_training_label(%s, %s, %s, 'REL', 'negative', ARRAY['unclear_referent'])", (r1, S, E_)))
    conn.execute("SELECT save_training_label(%s, %s, %s, 'NON', 'neutral', ARRAY['name_sign_off'])", (r1, S, E_))
    assert conn.execute("SELECT flags FROM training_label_queue()").fetchone()[0] == ['name_sign_off']
    conn.execute("SELECT save_training_label(%s, %s, %s, 'REL', 'negative')", (r1, S, E_))   # no flags given: empty
    assert conn.execute("SELECT flags FROM training_label_queue()").fetchone()[0] == []
    as_user(conn, b)
    assert conn.execute("SELECT count(*) FROM training_labels").fetchone()[0] == 0   # other coder sees nothing
    print("other coder cannot read it: ok;", "coder cannot reset:", fails(conn, "SELECT reset_training(%s)", (a,)))

    # a coder exclusion on a training review must not reach the lead's eligibility queue, and cannot be adjudicated
    as_user(conn, a)
    conn.execute("SELECT set_eligibility(%s, false, 'E1_language')", (r2,))
    as_user(conn, lead)
    assert conn.execute("SELECT count(*) FROM eligibility_queue() WHERE review_id IN (%s, %s)", (r1, r2)).fetchone()[0] == 0
    print("training adjudication:", fails(conn, "SELECT adjudicate_eligibility(%s, false, 'E1_language', 'x')", (r2,)))
    conn.execute("RESET role")
    assert conn.execute("SELECT is_selected, exclusion_reason FROM reviews WHERE review_id=%s", (r2,)).fetchone() == (True, None)

    # nothing in the real labelling data
    for tbl in ("human_labels", "label_submissions", "gold_labels", "not_guest_flags", "not_guest_gold", "eligibility_gold"):
        assert conn.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0] == 0, tbl

    # lead view and reset
    as_user(conn, lead)
    ov = conn.execute("SELECT review_id, dimension, sentiment FROM training_overview(%s)", (a,)).fetchall()
    assert ov == [(r1, "REL", "negative")], ov
    print("coder cannot view overview:", end=" ")
    as_user(conn, a); print(fails(conn, "SELECT * FROM training_overview(%s)", (a,)))
    as_user(conn, lead)
    n = conn.execute("SELECT reset_training(%s)", (a,)).fetchone()[0]
    conn.execute("RESET role")
    left = [conn.execute(f"SELECT count(*) FROM {t} WHERE coder=%s", (a,)).fetchone()[0] for t in ("human_splits", "training_labels", "eligibility_decisions", "split_submissions")]
    assert n == 1 and left == [0, 0, 0, 0], (n, left)
    print("reset ok:", n, "split row(s) removed; all of the coder's training data gone")

    # re-splitting a review drops its practice labels
    as_user(conn, a)
    conn.execute("SELECT save_splits(%s, %s::jsonb)", (r1, W))
    conn.execute("SELECT save_training_label(%s, %s, %s, 'TAN', 'positive')", (r1, S, E_))
    conn.execute("SELECT save_splits(%s, %s::jsonb)", (r1, W))
    assert conn.execute("SELECT dimension FROM training_label_queue()").fetchone()[0] is None
    print("re-split clears the practice label: ok")
    print("ALL OK (rolled back)")
finally:
    conn.rollback()
    conn.close()
