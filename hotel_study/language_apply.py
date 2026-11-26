"""Apply the language rules (mixed_language.py) to the database: exclusions, coding text, set clean-up, selection re-run, full log."""
import csv
import json

import pandas as pd
from datetime import date, datetime

from hotel_study.config import ROOT
from hotel_study.db import connect
from hotel_study.mixed_language import _keep_ids, classify_pool, coding_text
from hotel_study.selection import select_reviews

BATCH = datetime.now().strftime("%Y-%m-%d_%H%M")  # one batch per apply run: a repeated run must never overwrite the earlier run's log or backups
REASON = {"R1": "rule1", "R2m": "mainly_other", "R4": "rule4"}


class _NoCommit:
    """select_reviews commits at its end; here the whole apply is one transaction that is only committed after the guards pass."""
    def __init__(self, conn): self.c = conn
    def execute(self, *a, **k): return self.c.execute(*a, **k)
    def commit(self): pass


def apply_language_rules(apply: bool = False) -> str:
    conn = connect()
    try:
        rows, res = classify_pool(conn)
        by = {d["review_id"]: d for d in rows}
        excl = {rid: REASON[c["outcome"]] for rid, c in res.items() if c["outcome"] in REASON}
        strip = {rid: c for rid, c in res.items() if c["outcome"] == "R2"}
        kept3 = [rid for rid, c in res.items() if c["outcome"] == "R1?"]  # owner decision 2026-11-22: Rule 3
        sel_excl = [r for r in excl if by[r]["is_selected"]]
        # the decisions the owner reviewed (output/language_changes.csv) must be exactly what is applied
        chk = pd.read_csv(ROOT / "output" / "language_changes.csv")
        want = lambda pat: set(chk[chk.rule.str.contains(pat, regex=False)].review_id)
        for name, got, exp in (("excluded", set(excl), want("excluded")), ("text removed", set(strip), want("foreign text removed")), ("Rule 3 (owner decision)", set(kept3), want("you decide"))):
            if got != exp:
                raise RuntimeError(f"{name}: the screen now gives {len(got)} reviews, the reviewed file {len(exp)} ({len(got ^ exp)} differ); rerun scan-mixed-language and have the owner review the change")
        lines = [f"Excluded {len(excl)} reviews ({len(sel_excl)} selected); text removed in {len(strip)} reviews; {len(kept3)} Rule 1-or-3 kept as Rule 3."]
        if not apply:
            return "\n".join(lines) + "\nDry run: nothing written. Use --apply."
        # backup of the state that will change
        out = ROOT / "output" / "backup"
        out.mkdir(parents=True, exist_ok=True)
        with open(out / f"selection_before_language_rules_{BATCH}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["review_id", "is_selected", "selection_rank", "gold_set", "dev_round", "is_pilot", "is_training"])
            w.writerows(conn.execute("SELECT review_id, is_selected, selection_rank, gold_set, dev_round, is_pilot, is_training FROM reviews "
                                     "WHERE is_selected OR is_pilot OR gold_set IS NOT NULL OR is_training ORDER BY review_id").fetchall())
        with open(out / f"pilot_sample_before_language_rules_{BATCH}.csv", "w", newline="") as f:
            w = csv.writer(f)
            cur = conn.execute("SELECT * FROM pilot_sample ORDER BY pilot_id")
            w.writerow([c.name for c in cur.description]); w.writerows(cur.fetchall())
        before = {r[0] for r in conn.execute("SELECT review_id FROM reviews WHERE is_selected").fetchall()}
        conn.execute("UPDATE reviews SET exclusion_reason = NULL, coding_text = NULL WHERE exclusion_reason IN ('rule1','mainly_other','rule4') OR coding_text IS NOT NULL")
        log = lambda rid, action, rule=None, reason=None, spans=None, detail=None: conn.execute(
            "INSERT INTO language_rule_log (batch, review_id, action, rule, reason, spans, detail) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (BATCH, rid, action, rule, reason, json.dumps(spans) if spans is not None else None, detail))
        for rid, why in excl.items():
            conn.execute("UPDATE reviews SET exclusion_reason = %s WHERE review_id = %s", (why, rid))
            log(rid, "excluded", res[rid]["rule"], res[rid]["reason"], detail=("selected" if by[rid]["is_selected"] else "not selected"))
        for rid, c in strip.items():
            conn.execute("UPDATE reviews SET coding_text = %s WHERE review_id = %s", (coding_text(by[rid]["text"], c["spans"]), rid))
            log(rid, "text_removed", c["rule"], c["reason"], c["spans"])
        for rid in kept3:
            log(rid, "kept_rule3", "Rule 3", res[rid]["reason"], detail="owner decision 2026-11-22")
        # an excluded review leaves every sample it was in; nothing is redrawn or replaced there
        for rid in excl:
            for (pid,) in conn.execute("DELETE FROM pilot_sample WHERE review_id = %s RETURNING pilot_id", (rid,)).fetchall():
                conn.execute("UPDATE reviews SET is_pilot = false, pilot_stratum = NULL WHERE review_id = %s", (rid,))
                log(rid, "removed_from_set", detail=f"pilot (pilot_id {pid}); not replaced")
            for rnd, role in conn.execute("DELETE FROM dev_round_reserve WHERE review_id = %s RETURNING round, role", (rid,)).fetchall():
                log(rid, "removed_from_set", detail=f"development reserve round {rnd} ({role}); not replaced")
            g = conn.execute("SELECT gold_set, is_training, dev_round FROM reviews WHERE review_id = %s", (rid,)).fetchone()
            if g[0] or g[1]:
                conn.execute("UPDATE reviews SET gold_set = NULL, is_training = false, dev_round = NULL WHERE review_id = %s", (rid,))
                log(rid, "removed_from_set", detail=f"gold_set={g[0]}, training={g[1]}, dev_round={g[2]}; not replaced")
        lines.append(select_reviews(conn=_NoCommit(conn)))  # newest eligible reviews fill the gaps; every candidate was screened above
        after = {r[0] for r in conn.execute("SELECT review_id FROM reviews WHERE is_selected").fetchall()}
        # Leavers: the excluded reviews, plus the oldest selected review of a full hotel when an owner-kept review enters it (the 300 most recent rule).
        entered_keep = {}
        for rid in (after - before) & _keep_ids():
            h = conn.execute("SELECT hotel_id FROM reviews WHERE review_id = %s", (rid,)).fetchone()[0]
            entered_keep[h] = entered_keep.get(h, 0) + 1
        displaced = (before - after) - set(sel_excl)
        per_hotel = {}
        for rid in displaced:
            h = conn.execute("SELECT hotel_id FROM reviews WHERE review_id = %s", (rid,)).fetchone()[0]
            per_hotel[h] = per_hotel.get(h, 0) + 1
        in_sample = [rid for rid in displaced if conn.execute(
            "SELECT is_pilot OR is_training OR gold_set IS NOT NULL OR EXISTS (SELECT 1 FROM dev_round_reserve d WHERE d.review_id = reviews.review_id) FROM reviews WHERE review_id = %s", (rid,)).fetchone()[0]]
        if not set(sel_excl) <= before - after or any(n > entered_keep.get(h, 0) for h, n in per_hotel.items()) or in_sample:
            conn.rollback()
            raise RuntimeError(f"selection guard: {len(before - after)} reviews left the sample ({len(sel_excl)} excluded, {len(displaced)} displaced by owner-kept reviews, {len(in_sample)} of them in a pilot, training, gold or reserve sample); rolled back")
        for rid in sorted(displaced):
            log(rid, "removed_from_set", detail="selected sample: displaced by an owner-kept review entering the hotel's 300 most recent")
        for rid in sorted(after - before):
            c = res.get(rid)
            log(rid, "replacement_selected", c["rule"] if c and c["outcome"] != "OK" else None,
                (c["reason"] if c else None), detail=f"rule outcome {c['outcome'] if c else 'OK'}; hotel {conn.execute('SELECT hotel_id FROM reviews WHERE review_id = %s', (rid,)).fetchone()[0]}")
        bad = conn.execute("SELECT count(*) FROM reviews WHERE is_selected AND exclusion_reason IS NOT NULL").fetchone()[0]
        miss = [(rid, "R2 without coding text") for rid in after - before if res.get(rid, {}).get("outcome") == "R2" and not conn.execute("SELECT coding_text FROM reviews WHERE review_id = %s", (rid,)).fetchone()[0]]
        if bad or miss:
            conn.rollback()
            raise RuntimeError(f"post-check failed ({bad} selected but excluded, {len(miss)} Rule 2 replacements without coding text); rolled back")
        gone = {}
        for rid in sel_excl:
            gone[by[rid]["hotel_id"]] = gone.get(by[rid]["hotel_id"], 0) + 1
        came = {}
        for rid in after - before:
            h = conn.execute("SELECT hotel_id FROM reviews WHERE review_id = %s", (rid,)).fetchone()[0]
            came[h] = came.get(h, 0) + 1
        short = {h: (n, came.get(h, 0)) for h, n in gone.items() if came.get(h, 0) < n}
        conn.commit()
        lines.append(f"Hotels that lost selected reviews: {len(gone)}; hotels with no or fewer replacements (all their other eligible reviews were already selected): {len(short)} {short}")
        lines.append(f"Selected before {len(before)}, after {len(after)}; dropped {len(before - after)}, newly selected {len(after - before)}; selected but excluded: {bad}.")
        return "\n".join(lines)
    finally:
        conn.close()
