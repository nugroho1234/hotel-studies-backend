"""Rolled-back check of the eligibility step: coder exclusion -> queue -> split_complete -> lead adjudication -> reviews. Nothing persists."""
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
    coder = conn.execute("SELECT user_id FROM profiles WHERE role='coder' ORDER BY user_id LIMIT 1").fetchone()[0]
    lead = conn.execute("SELECT user_id FROM profiles WHERE role='lead' LIMIT 1").fetchone()[0]
    r1, r2 = [r[0] for r in conn.execute("SELECT review_id FROM reviews WHERE gold_set = 'dev_set' AND is_selected AND NOT round_closed ORDER BY review_id LIMIT 2").fetchall()]
    conn.execute("UPDATE set_access SET is_open = true WHERE set_name = 'dev'")

    as_user(conn, coder)
    print("bad reason:", fails(conn, "SELECT set_eligibility(%s, false, 'nonsense')", (r1,)))
    conn.execute("SELECT set_eligibility(%s, false, 'E1_language')", (r1,))
    conn.execute("SELECT set_eligibility(%s, true, NULL)", (r2,))
    q = {r[0]: r[5] for r in conn.execute("SELECT * FROM coder_queue('dev')").fetchall() if r[0] in (r1, r2)}
    assert q == {r1: "E1_language", r2: None}, q
    conn.execute("RESET role")   # split_complete is internal (not granted to the app roles)
    assert conn.execute("SELECT split_complete(%s, %s)", (r1, coder)).fetchone()[0] is True
    assert conn.execute("SELECT split_complete(%s, %s)", (r2, coder)).fetchone()[0] is False
    as_user(conn, coder)
    print("coder step ok:", q, "| excluded review counts as done for finish_set")
    print("coder cannot adjudicate:", fails(conn, "SELECT adjudicate_eligibility(%s, false, 'E1_language', 'x')", (r1,)))

    conn.execute("RESET role")
    run = conn.execute("SELECT run_id FROM llm_runs LIMIT 1").fetchone()
    if run:
        conn.execute("INSERT INTO llm_review_flags (run_id, review_id, not_guest) VALUES (%s, %s, true) ON CONFLICT DO NOTHING", (run[0], r2))
    as_user(conn, lead)
    if run:
        assert [x for x in conn.execute("SELECT review_id, source FROM eligibility_queue()").fetchall() if x[0] == r2 and x[1] == "llm_e3_check"], "LLM flag not queued"
        print("LLM-flagged review is in the lead queue as llm_e3_check")
        conn.execute("SELECT adjudicate_eligibility(%s, false, 'E3_not_guest', 'Delivery driver', false, 'llm_e3_check')", (r2,))
        conn.execute("RESET role")
        assert conn.execute("SELECT exclusion_reason FROM reviews WHERE review_id=%s", (r2,)).fetchone()[0] == "E3_not_guest"
        print("confirmed E3 sets reviews.exclusion_reason = E3_not_guest")
        as_user(conn, lead)
    qq = [r for r in conn.execute("SELECT review_id, source, decisions FROM eligibility_queue()").fetchall() if r[0] == r1]
    assert qq and qq[0][1] == "coders", qq
    print("lead queue:", qq[0][1], qq[0][2])
    print("needs rationale:", fails(conn, "SELECT adjudicate_eligibility(%s, false, 'E1_language', '  ')", (r1,)))
    conn.execute("SELECT adjudicate_eligibility(%s, false, 'E1_language', 'Mostly Korean, cannot be separated', true)", (r1,))
    conn.execute("RESET role")
    row = conn.execute("SELECT exclusion_reason, is_selected, selection_rank FROM reviews WHERE review_id=%s", (r1,)).fetchone()
    assert row == ("E1_language", False, None), row
    assert not [r for r in (as_user(conn, lead) or conn.execute("SELECT review_id FROM eligibility_queue()").fetchall()) if r[0] == r1], "still queued"
    print("adjudicated exclusion sets reviews:", row)
    conn.execute("SELECT adjudicate_eligibility(%s, true, NULL, 'Overruled: only a greeting in Korean')", (r1,))
    conn.execute("RESET role")
    print("overruled -> exclusion_reason:", conn.execute("SELECT exclusion_reason FROM reviews WHERE review_id=%s", (r1,)).fetchone()[0])
    print("all checks passed")
finally:
    conn.rollback()
    conn.close()
