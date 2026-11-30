"""Google Hotels price calendar (Paper 2). One actor run for all hotels; every calendar row is kept (no dedup, no aggregation)."""
import logging
import calendar
from datetime import date, datetime, timedelta, timezone

from apify_client import ApifyClient

from hotel_study.config import get_secret, load_config, require_flag
from hotel_study.db import connect, upsert
from hotel_study.google import SpendLimitReached
from hotel_study.google_ids import ENTITY_URL, extract_entity_id
from hotel_study.reviews import _finish

ACTOR = "rt-solutions/google-hotels-prices"
TEST_MAX = 5
log = logging.getLogger(__name__)


def entity_urls(conn, limit: int | None = None, destination: str | None = None) -> tuple[list[tuple[int, str]], int]:
    """(hotel_id, entity URL) for Paper 1 sample hotels, and the count skipped for having no entity ID or no Google price."""
    rows = conn.execute("SELECT hotel_id, google_entity_id, has_google_price FROM hotels WHERE in_final_sample AND scrape_status = 'complete' "
                        "AND exclusion_reason IS NULL AND (%s::text IS NULL OR lower(destination) = lower(%s)) ORDER BY hotel_id",
                        (destination, destination)).fetchall()
    ok = [(h, ENTITY_URL.format(e)) for h, e, p in rows if e and p is not False]
    return (ok[:limit] if limit else ok), len(rows) - len(ok)


def flatten_calendar(item: dict, hotel_id: int, run_id: str, collected_at: datetime, cfg: dict) -> tuple[list[dict], int]:
    """One row per priceCalendar entry. Returns (rows, number of bad entries skipped). A null price is kept as status 'missing'."""
    p = cfg["prices"]
    if item.get("currency") not in (None, p["currency"]):
        raise ValueError(f"item currency {item.get('currency')!r} is not {p['currency']!r}")
    rows, bad = [], 0
    for e in item.get("priceCalendar") or []:
        try:
            cin, cout = date.fromisoformat(e["checkIn"]), date.fromisoformat(e["checkOut"])
            if cout <= cin:
                raise ValueError("check-out not after check-in")
            price = None if e.get("price") is None else float(e["price"])
        except (KeyError, TypeError, ValueError) as err:
            log.warning("hotel %s: bad calendar entry %s (%s)", hotel_id, e, err)
            bad += 1
            continue
        rows.append({"hotel_id": hotel_id, "collection_run_id": run_id, "collected_at": collected_at, "checkin_date": cin, "checkout_date": cout,
                     "nights": (cout - cin).days, "lead_days": (cin - collected_at.date()).days,
                     "day_type": "weekend" if cin.weekday() in p["weekend_checkin_weekdays"] else "weekday",
                     "price_usd": price, "has_decimals": None if price is None else price % 1 != 0,
                     "status": "missing" if price is None else "ok", "raw_json": e})
    return rows, bad


def due_today(cfg: dict, today: date, ran_this_month: bool) -> bool:
    """Any day from day_of_month on, in the months from the start month to the end month, once per month (a late start loses only the days already past)."""
    s = cfg["prices"]["schedule"]
    first, last = date.fromisoformat(str(s["start"])), date.fromisoformat(str(s["end"]))
    return ((first.year, first.month) <= (today.year, today.month) <= (last.year, last.month)
            and today.day >= s["day_of_month"] and not ran_this_month)


def check_price_spend(conn, cfg: dict, n_hotels: int) -> None:
    """Own cap, summed over pass='prices' runs. Refuses while a prices run is unfinished or its cost unknown, or if this run's estimate would pass the cap."""
    p = cfg["prices"]
    row = conn.execute("SELECT run_id FROM scrape_runs WHERE pass = 'prices' AND (finished_at IS NULL OR usage_usd IS NULL) LIMIT 1").fetchone()
    if row:
        raise SpendLimitReached(f"prices run {row[0]} is unfinished or has NULL usage_usd. Read its cost in the Apify console, then run: "
                                f"update scrape_runs set finished_at = now(), usage_usd = <value> where run_id = '{row[0]}'")
    spent = float(conn.execute("SELECT coalesce(sum(usage_usd), 0) FROM scrape_runs WHERE pass = 'prices'").fetchone()[0])
    est = n_hotels * p["est_cost_per_hotel_usd"]
    if spent + est > p["max_spend_usd"]:
        raise SpendLimitReached(f"prices.max_spend_usd {p['max_spend_usd']}: spent {spent} + estimate {est:.2f} for {n_hotels} hotels would pass it")


def find_gaps(month_start: date, have: dict[int, set[date]], hotel_ids: list[int]) -> dict[int, list[date]]:
    """Days of the month with no priced check-in, per hotel that has at least one gap."""
    days = [month_start + timedelta(d) for d in range(calendar.monthrange(month_start.year, month_start.month)[1])]
    return {h: m for h in hotel_ids if (m := [d for d in days if d not in have.get(h, set())])}


def month_gaps(conn, month_start: date) -> dict[int, list[date]]:
    """Gaps for the sample hotels (those collect_prices sends), counting only ok rows of real (non-test) runs."""
    ids = [h for h, _ in entity_urls(conn)[0]]
    have: dict[int, set[date]] = {}
    for h, d in conn.execute("SELECT DISTINCT p.hotel_id, p.checkin_date FROM prices p JOIN scrape_runs s ON s.run_id = p.collection_run_id "
                             "WHERE p.status = 'ok' AND coalesce(s.input->>'test', 'false') <> 'true' AND p.checkin_date >= %s AND p.checkin_date < %s",
                             (month_start, month_start + timedelta(calendar.monthrange(month_start.year, month_start.month)[1]))).fetchall():
        have.setdefault(h, set()).add(d)
    return find_gaps(month_start, have, ids)


def fillable(gaps: dict[int, list[date]], today: date) -> dict[int, list[date]]:
    """Only days from today on can still get a price; earlier gaps are permanent."""
    return {h: f for h, m in gaps.items() if (f := [d for d in m if d >= today])}


def _ran_this_month(conn, today: date) -> bool:
    return conn.execute("SELECT 1 FROM scrape_runs WHERE pass = 'prices' AND input->>'mode' = 'scheduled' "
                        "AND date_trunc('month', started_at) = date_trunc('month', %s::date) LIMIT 1", (today,)).fetchone() is not None


def collect_prices(limit: int | None = None, destination: str | None = None, test: bool = False, scheduled: bool = False, catch_up: bool = False, conn=None) -> str:
    cfg = load_config()
    if test + scheduled + catch_up != 1:
        raise RuntimeError("use exactly one of --test, --scheduled or --catch-up")
    mode = "test" if test else "scheduled" if scheduled else "catch_up"
    own = conn is None
    conn = conn or connect()
    try:
        now = datetime.now(timezone.utc)
        if scheduled:
            require_flag(cfg, "allow_price_collection")
            if not due_today(cfg, now.date(), _ran_this_month(conn, now.date())):
                return f"not due today ({now.date()}): one scheduled run per month, from day {cfg['prices']['schedule']['day_of_month']}, between the schedule start and end months"
        elif catch_up:
            require_flag(cfg, "allow_price_collection")
            if not _ran_this_month(conn, now.date()):
                raise RuntimeError("no scheduled run recorded this month: run collect-prices --scheduled first")
            todo = fillable(month_gaps(conn, now.date().replace(day=1)), now.date())
            if not todo:
                return "no hotel has a fillable gap this month"
        else:
            limit = min(limit or TEST_MAX, TEST_MAX)
        hotels, skipped = entity_urls(conn, limit, destination)
        if catch_up:
            hotels = [(h, u) for h, u in hotels if h in todo]
        if not hotels:
            raise RuntimeError("no hotels with a Google entity ID for this selection")
        check_price_spend(conn, cfg, len(hotels))
        by_entity = {u.rsplit("/", 1)[1]: h for h, u in hotels}
        run_input = {"hotelIds": [u for _, u in hotels], "hotelsCountry": cfg["prices"]["hotels_country"], "priceCalendar": True,
                     "checkIn": now.date().isoformat(), "nights": 1, "adults": cfg["prices"]["adults"], "currency": cfg["prices"]["currency"]}
        client = ApifyClient(get_secret("APIFY_TOKEN"))
        run = client.actor(ACTOR).start(run_input=run_input)
        upsert(conn, "scrape_runs", [{"run_id": run.id, "actor": ACTOR, "pass": "prices", "input": run_input | {"test": test, "mode": mode},
                                      "dataset_id": run.default_dataset_id, "started_at": now}], "run_id")  # provenance before ingest
        conn.commit()
        run = client.run(run.id).wait_for_finish()
        status = str(getattr(run.status, "value", run.status))
        if status != "SUCCEEDED":
            upsert(conn, "scrape_runs", [{"run_id": run.id, "actor": ACTOR, "status": status, "error": f"run ended {status}"}], "run_id")
            conn.commit()
            raise RuntimeError(f"Apify run {run.id} ended with status {status}; settle its cost (see check_price_spend message)")
        items = list(client.dataset(run.default_dataset_id).iterate_items())
        rows, bad, unmatched, hotels_with_rows = [], 0, 0, set()
        for it in items:
            h = by_entity.get(extract_entity_id(it.get("googleHotelsUrl")))
            if h is None:
                unmatched += 1
                continue
            r, b = flatten_calendar(it, h, run.id, now, cfg)
            rows += r
            bad += b
            if r:
                hotels_with_rows.add(h)
        upsert(conn, "prices", rows, ["collection_run_id", "hotel_id", "checkin_date", "checkout_date"])
        upsert(conn, "scrape_runs", [{"run_id": run.id, "actor": ACTOR, "status": status}], "run_id")
        conn.commit()
        _finish(client, conn, run, len(items), cfg, delete=True, actor=ACTOR)
        return (f"run {run.id}: {len(hotels)} hotels sent ({skipped} skipped: no entity ID or no Google price), {len(items)} items, "
                f"{len(hotels_with_rows)} hotels with calendar rows, {len(rows)} rows stored, {bad} bad entries, {unmatched} unmatched items")
    finally:
        if own:
            conn.close()


def coverage_report(conn, month_start: date, today: date) -> dict:
    gaps = month_gaps(conn, month_start)
    fill = fillable(gaps, today)
    return {"month": month_start.isoformat(), "hotels": len(entity_urls(conn)[0]), "hotels_with_gaps": len(gaps), "hotels_with_fillable_gaps": len(fill),
            "permanent_gap_days": sum(len([d for d in m if d < today]) for m in gaps.values()),
            "worst": sorted(((h, len(m)) for h, m in gaps.items()), key=lambda x: -x[1])[:10]}


def price_test_report(conn, run_id: str) -> dict:
    q = lambda s: conn.execute(s, (run_id,)).fetchone()
    n, hotels, lo, hi, days, dec, ok, miss = q("SELECT count(*), count(DISTINCT hotel_id), min(checkin_date), max(checkin_date), count(DISTINCT checkin_date), "
                                               "bool_or(has_decimals), count(*) FILTER (WHERE status='ok'), count(*) FILTER (WHERE status='missing') "
                                               "FROM prices WHERE collection_run_id = %s")
    per_hotel = conn.execute("SELECT hotel_id, count(*), min(checkin_date), max(checkin_date), count(DISTINCT checkin_date) FROM prices "
                             "WHERE collection_run_id = %s GROUP BY 1 ORDER BY 1", (run_id,)).fetchall()
    gaps = [(h, (b - a).days + 1 - d) for h, _, a, b, d in per_hotel if (b - a).days + 1 != d]
    usage, items = q("SELECT usage_usd, item_count FROM scrape_runs WHERE run_id = %s")
    return {"rows": n, "hotels": hotels, "calendar_start": lo, "calendar_end": hi, "distinct_dates": days, "ok_rows": ok, "missing_price_rows": miss,
            "any_decimals": dec, "hotels_with_date_gaps": gaps, "usage_usd": usage, "items": items,
            "rows_per_hotel": {h: c for h, c, *_ in per_hotel}}
