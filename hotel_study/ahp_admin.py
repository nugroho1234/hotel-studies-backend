"""AHP admin: create and reissue links, progress, open/close, export. Real links go to output/ahp_links.csv only (never printed); test links are printed."""
import csv
import json
from datetime import date
from pathlib import Path

from hotel_study.ahp import CLASSES, PAIRS, hash_token, make_layout, matrix_from_answers, new_token, priorities
from hotel_study.config import ROOT, load_config

LINKS = ROOT / "output" / "ahp_links.csv"


def _write_links(rows: list[tuple[int, str]]) -> None:
    LINKS.parent.mkdir(exist_ok=True)
    new = not LINKS.exists()
    with LINKS.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["serial", "link"])
        w.writerows(rows)


def invite(conn, count: int, test: bool = False) -> str:
    cfg = load_config()["ahp"]
    row = conn.execute("SELECT coalesce(min(serial), 0), coalesce(max(serial), 0) FROM ahp_invitations").fetchone()
    out = []
    for k in range(count):
        serial = (min(row[0], 0) - 1 - k) if test else (max(row[1], 0) + 1 + k)
        token = new_token()
        conn.execute("INSERT INTO ahp_invitations (serial, token_hash, layout, is_test) VALUES (%s, %s, %s, %s)",
                     (serial, hash_token(token), json.dumps(make_layout(serial)), test))
        out.append((serial, f"{cfg['base_url']}/ahp/{token}"))
    conn.commit()
    if test:
        return "\n".join(f"{s}\t{u}" for s, u in out)
    _write_links(out)
    return f"{count} invitations created (serials {out[0][0]} to {out[-1][0]}); links written to {LINKS}. Paste them into your local file, then delete the CSV."


def reissue(conn, serial: int) -> str:
    cfg = load_config()["ahp"]
    token = new_token()
    if not conn.execute("UPDATE ahp_invitations SET token_hash = %s, revoked = false WHERE serial = %s RETURNING 1", (hash_token(token), serial)).fetchone():
        raise RuntimeError(f"no invitation with serial {serial}")
    conn.commit()
    link = f"{cfg['base_url']}/ahp/{token}"
    if serial < 0:
        return link
    _write_links([(serial, link)])
    return f"serial {serial}: new link written to {LINKS}; the old link no longer works."


def set_open(conn, is_open: bool) -> str:
    closes = date.fromisoformat(str(load_config()["ahp"]["closes_on"]))
    conn.execute("UPDATE ahp_settings SET is_open = %s, closes_on = %s", (is_open, closes))
    conn.commit()
    return f"questionnaire {'open' if is_open else 'closed'} (closes automatically after {closes})"


def progress(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT i.serial, i.is_test, p.consent_at IS NOT NULL, coalesce(p.profile_saved, false), p.language, "
        "  (SELECT count(*) FROM ahp_answers a WHERE a.invitation_id = i.invitation_id), "
        "  (SELECT string_agg(s.star_class || ':' || round(s.cr_first::numeric, 3) || CASE WHEN s.revised THEN '>' || round(s.cr_final::numeric, 3) ELSE '' END, ' ' ORDER BY s.star_class) "
        "   FROM ahp_class_status s WHERE s.invitation_id = i.invitation_id) "
        "FROM ahp_invitations i LEFT JOIN ahp_profile p USING (invitation_id) ORDER BY i.serial").fetchall()
    return [dict(serial=r[0], test=r[1], consent=r[2], profile=r[3], language=r[4], answers=r[5], classes_done_cr=r[6] or "") for r in rows]


def export(conn, out_dir: Path | None = None) -> str:
    """Final answers (latest round per pair) and per-expert, per-class weights and CR recomputed from them. Test invitations are left out."""
    out_dir = out_dir or ROOT / "output"
    out_dir.mkdir(exist_ok=True)
    prof = {r[0]: r[1:] for r in conn.execute(
        "SELECT i.serial, p.role, p.years_experience, p.own_class, p.fam_3, p.fam_4, p.fam_5, p.language FROM ahp_invitations i JOIN ahp_profile p USING (invitation_id) "
        "WHERE NOT i.is_test ORDER BY i.serial").fetchall()}
    final: dict[tuple, dict] = {}
    for r in conn.execute("SELECT i.serial, a.star_class, a.pair_i, a.pair_j, a.favours, a.intensity, a.round FROM ahp_answers a JOIN ahp_invitations i USING (invitation_id) "
                          "WHERE NOT i.is_test ORDER BY a.round").fetchall():
        final[(r[0], r[1], r[2], r[3])] = {"pair_i": r[2], "pair_j": r[3], "favours": r[4], "intensity": r[5], "round": r[6]}
    status = {(r[0], r[1]): r[2:] for r in conn.execute(
        "SELECT i.serial, s.star_class, s.revised, s.cr_first, s.cr_final FROM ahp_class_status s JOIN ahp_invitations i USING (invitation_id) WHERE NOT i.is_test").fetchall()}
    with (out_dir / "ahp_answers.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["serial", "star_class", "pair_i", "pair_j", "favours", "intensity", "round"])
        for (s, c, _, _), a in sorted(final.items()):
            w.writerow([s, c, a["pair_i"], a["pair_j"], a["favours"], a["intensity"], a["round"]])
    n = 0
    with (out_dir / "ahp_weights.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["serial", "role", "years_experience", "own_class", "fam_3", "fam_4", "fam_5", "language", "star_class", "complete", "revised", "cr_recomputed",
                    "w_TAN", "w_REL", "w_RES", "w_ASR", "w_EMP"])
        for s, p in prof.items():
            for c in CLASSES:
                ans = [a for (ss, cc, _, _), a in final.items() if ss == s and cc == c]
                done = (s, c) in status and len(ans) == len(PAIRS)
                if done:
                    wts, cr = priorities(matrix_from_answers(ans))
                    n += 1
                w.writerow([s, *p[:3], *p[3:6], p[6], c, done, status[(s, c)][0] if (s, c) in status else "", round(cr, 4) if done else "",
                            *([round(x, 6) for x in wts] if done else [""] * 5)])
    return f"{len(prof)} experts, {n} finished blocks; wrote {out_dir / 'ahp_answers.csv'} and {out_dir / 'ahp_weights.csv'} (keyed by serial, no names)"
