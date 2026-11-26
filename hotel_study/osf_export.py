"""Per-hotel counts for the OSF report: scraped, excluded by reason (E1 language, E2 translation duplicate, E3 not a guest, other), eligible, selected."""
import csv
from pathlib import Path

from hotel_study.db import connect

SQL = """
SELECT h.hotel_id, h.hotel_name, h.destination, h.final_star_rating, h.n_raw_reviews AS reviews_scraped, h.n_out_of_window,
       count(r.review_id) AS in_window_stored,
       count(*) FILTER (WHERE NOT r.lang_ok) AS other_language_or_translated,
       count(*) FILTER (WHERE r.exclusion_reason IN ('mainly_other', 'rule4', 'E1_language')) AS excluded_e1_language,
       count(*) FILTER (WHERE r.exclusion_reason IN ('rule1', 'E2_translation_duplicate')) AS excluded_e2_translation_duplicate,
       count(*) FILTER (WHERE r.exclusion_reason = 'E3_not_guest') AS excluded_e3_not_guest,
       count(*) FILTER (WHERE r.exclusion_reason IS NOT NULL AND r.exclusion_reason NOT IN ('mainly_other', 'rule4', 'E1_language', 'rule1', 'E2_translation_duplicate', 'E3_not_guest')) AS excluded_other,
       count(*) FILTER (WHERE r.lang_ok AND r.exclusion_reason IS NULL) AS eligible,
       count(*) FILTER (WHERE r.is_selected) AS selected
FROM hotels h LEFT JOIN reviews r ON r.hotel_id = h.hotel_id
WHERE h.in_final_sample AND h.scrape_status = 'complete'
GROUP BY h.hotel_id ORDER BY h.destination, h.final_star_rating, h.hotel_id
"""


def export(out: Path = Path("output/osf_hotel_counts.csv")) -> str:
    with connect() as conn:
        cur = conn.execute(SQL)
        rows, cols = cur.fetchall(), [c.name for c in cur.description]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    return f"Wrote {len(rows)} hotels to {out}"
