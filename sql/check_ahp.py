"""Rolled-back check of the AHP questionnaire layer as the anonymous role: wrong link, no direct table access, consent, profile, answers, revision, locks, closing. Nothing persists."""
import hashlib
import json

from hotel_study.ahp import PAIRS, hash_token, make_layout
from hotel_study.db import connect


def as_anon(conn):
    conn.execute("RESET role")
    conn.execute("SET LOCAL role anon")
    conn.execute("SELECT set_config('request.jwt.claims', %s, true)", (json.dumps({"role": "anon"}),))


def fails(conn, sql, args=()):
    conn.execute("SAVEPOINT f")
    try:
        conn.execute(sql, args)
    except Exception as e:
        conn.execute("ROLLBACK TO f")
        return str(e).splitlines()[0]
    raise SystemExit("FAIL: accepted " + sql)


def answer(conn, tok, cls, rnd, n=10, fav="i", inten=3):
    for i, j in PAIRS[:n]:
        conn.execute("SELECT ahp_save_answer(%s, %s, %s, %s, %s, %s, %s)", (tok, cls, i, j, fav, inten, rnd))


conn = connect()
try:
    tok = "TESTtoken1234567"
    assert hashlib.sha256(tok.encode()).hexdigest() == hash_token(tok)
    conn.execute("INSERT INTO ahp_invitations (serial, token_hash, layout, is_test) VALUES (-99, %s, %s, true)", (hash_token(tok), json.dumps(make_layout(1))))
    as_anon(conn)
    print("wrong token:", fails(conn, "SELECT ahp_open('nope')"))
    print("direct table read:", fails(conn, "SELECT * FROM ahp_invitations"))
    print("direct table write:", fails(conn, "INSERT INTO ahp_answers (invitation_id, star_class, pair_i, pair_j, favours, intensity) VALUES (gen_random_uuid(), 3, 'TAN', 'REL', 'i', 3)"))
    print("internal helper not callable:", fails(conn, "SELECT ahp_inv(%s)", (tok,)))
    st = conn.execute("SELECT ahp_open(%s)", (tok,)).fetchone()[0]
    assert st["open"] and st["profile"] is None and st["answers"] == [] and "serial" not in json.dumps(st)
    print("answer before consent:", fails(conn, "SELECT ahp_save_answer(%s, 3, 'TAN', 'REL', 'i', 3, 1)", (tok,)))
    print("bad language:", fails(conn, "SELECT ahp_consent(%s, 'v1', 'fr')", (tok,)))
    st = conn.execute("SELECT ahp_consent(%s, 'v1', 'id')", (tok,)).fetchone()[0]
    assert st["profile"]["language"] == "id" and not st["profile"]["profile_saved"]
    print("answer before profile:", fails(conn, "SELECT ahp_save_answer(%s, 3, 'TAN', 'REL', 'i', 3, 1)", (tok,)))
    print("incomplete profile:", fails(conn, "SELECT ahp_save_profile(%s, 'manager', 5, 4, 3, NULL, 2)", (tok,)))
    print("bad role:", fails(conn, "SELECT ahp_save_profile(%s, 'cook', 5, 4, 3, 4, 2)", (tok,)))
    assert conn.execute("SELECT ahp_save_profile(%s, 'manager', 12, 4, 3, 5, 2)", (tok,)).fetchone()[0]["profile"]["profile_saved"]
    conn.execute("SELECT ahp_set_language(%s, 'en')", (tok,))
    st = conn.execute("SELECT ahp_open(%s)", (tok,)).fetchone()[0]
    assert st["profile"]["language"] == "en" and st["profile"]["role"] == "manager" and st["profile"]["fam_4"] == 5

    print("equal with intensity 3:", fails(conn, "SELECT ahp_save_answer(%s, 3, 'TAN', 'REL', 'equal', 3, 1)", (tok,)))
    print("bad pair:", fails(conn, "SELECT ahp_save_answer(%s, 3, 'REL', 'TAN', 'i', 3, 1)", (tok,)))
    print("round 2 before finishing:", fails(conn, "SELECT ahp_save_answer(%s, 3, 'TAN', 'REL', 'i', 3, 2)", (tok,)))
    answer(conn, tok, 3, 1, n=9)
    print("finish with 9 answers:", fails(conn, "SELECT ahp_finish_class(%s, 3, 0.05)", (tok,)))
    answer(conn, tok, 3, 1)
    print("inconsistent block without flagged answers:", fails(conn, "SELECT ahp_finish_class(%s, 3, 0.25)", (tok,)))
    print("bad flagged pair:", fails(conn, "SELECT ahp_finish_class(%s, 3, 0.25, ARRAY['REL-TAN'])", (tok,)))
    assert conn.execute("SELECT ahp_finish_class(%s, 3, 0.25, ARRAY['TAN-REL', 'TAN-RES'])", (tok,)).fetchone()[0]["due_revision"] is True
    st = conn.execute("SELECT ahp_open(%s)", (tok,)).fetchone()[0]
    assert [x for x in st["status"] if x["star_class"] == 3][0]["flagged"] == ["TAN-REL", "TAN-RES"]
    print("round 1 after finishing:", fails(conn, "SELECT ahp_save_answer(%s, 3, 'TAN', 'REL', 'i', 5, 1)", (tok,)))
    conn.execute("SELECT ahp_save_answer(%s, 3, 'TAN', 'ASR', 'i', 5, 2)", (tok,))   # any answer of the block may be changed in the review, flagged or not
    print("review of an answer that was not flagged: accepted")
    conn.execute("SELECT ahp_save_answer(%s, 3, 'TAN', 'REL', 'j', 2, 2)", (tok,))
    print("revise with one of two flagged answers:", fails(conn, "SELECT ahp_finish_class(%s, 3, 0.05)", (tok,)))
    conn.execute("SELECT ahp_save_answer(%s, 3, 'TAN', 'RES', 'j', 2, 2)", (tok,))
    assert conn.execute("SELECT ahp_finish_class(%s, 3, 0.06)", (tok,)).fetchone()[0]["due_revision"] is False
    print("third finish:", fails(conn, "SELECT ahp_finish_class(%s, 3, 0.06)", (tok,)))
    print("round 2 after revision:", fails(conn, "SELECT ahp_save_answer(%s, 3, 'TAN', 'REL', 'i', 5, 2)", (tok,)))
    # direction note log: once per triad and class; answer_changed follows the later answers
    print("bad triad:", fails(conn, "SELECT ahp_log_direction_note(%s, 4, 'REL-TAN-RES', 'TAN-RES', 'i', 3)", (tok,)))
    for _ in range(2):
        conn.execute("SELECT ahp_log_direction_note(%s, 4, 'TAN-REL-RES', 'TAN-RES', 'j', 3)", (tok,))
    conn.execute("RESET role")
    assert conn.execute("SELECT count(*), bool_or(answer_changed) FROM ahp_direction_notes").fetchone() == (1, False)
    as_anon(conn)
    conn.execute("SELECT ahp_save_answer(%s, 4, 'TAN', 'RES', 'j', 3, 1)", (tok,))   # same value
    conn.execute("RESET role")
    assert conn.execute("SELECT answer_changed FROM ahp_direction_notes").fetchone()[0] is False
    as_anon(conn)
    conn.execute("SELECT ahp_save_answer(%s, 4, 'TAN', 'RES', 'i', 5, 1)", (tok,))   # changed
    conn.execute("RESET role")
    assert conn.execute("SELECT answer_changed FROM ahp_direction_notes").fetchone()[0] is True
    as_anon(conn)
    print("direction note log: ok")
    answer(conn, tok, 4, 1)
    assert conn.execute("SELECT ahp_finish_class(%s, 4, 0.04)", (tok,)).fetchone()[0]["due_revision"] is False
    print("revision not due:", fails(conn, "SELECT ahp_save_answer(%s, 4, 'TAN', 'REL', 'i', 5, 2)", (tok,)))
    st = conn.execute("SELECT ahp_open(%s)", (tok,)).fetchone()[0]
    assert len(st["answers"]) == 23 and {s["star_class"]: s["revised"] for s in st["status"]} == {3: True, 4: False}

    conn.execute("RESET role")
    conn.execute("UPDATE ahp_settings SET is_open = false")
    as_anon(conn)
    assert conn.execute("SELECT ahp_open(%s)", (tok,)).fetchone()[0]["open"] is False
    print("save after close:", fails(conn, "SELECT ahp_save_answer(%s, 5, 'TAN', 'REL', 'i', 3, 1)", (tok,)))
    conn.execute("RESET role")
    conn.execute("UPDATE ahp_settings SET is_open = true")
    conn.execute("UPDATE ahp_invitations SET revoked = true WHERE serial = -99")
    as_anon(conn)
    print("revoked link:", fails(conn, "SELECT ahp_open(%s)", (tok,)))
    print("ALL OK")
finally:
    conn.rollback()
