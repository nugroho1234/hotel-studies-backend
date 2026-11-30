from datetime import date, datetime, timezone

from decimal import Decimal

import pytest

from hotel_study.google import SpendLimitReached
from hotel_study.prices import check_price_spend, due_today, flatten_calendar

CFG = {"prices": {"max_spend_usd": 10, "currency": "USD", "weekend_checkin_weekdays": [4, 5], "est_cost_per_hotel_usd": 0.02,
                  "schedule": {"start": "2026-12-01", "end": "2027-11-01", "day_of_month": 1}}}
T0 = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)


def item(*entries, currency="USD"):
    return {"currency": currency, "priceCalendar": [{"checkIn": a, "checkOut": b, "price": p} for a, b, p in entries]}


def test_flatten_fields():
    rows, bad = flatten_calendar(item(("2026-12-10", "2026-12-11", 123.45), ("2026-12-11", "2026-12-12", 120), ("2026-12-14", "2026-12-15", None)),
                                 7, "run1", T0, CFG)
    assert bad == 0 and [r["status"] for r in rows] == ["ok", "ok", "missing"]
    assert [r["has_decimals"] for r in rows] == [True, False, None]
    assert rows[0]["lead_days"] == 9 and rows[0]["nights"] == 1
    assert [r["day_type"] for r in rows] == ["weekday", "weekend", "weekday"]  # Thu 10th, Fri 11th, Mon 14th
    assert rows[0]["hotel_id"] == 7 and rows[0]["collection_run_id"] == "run1" and rows[0]["raw_json"]["price"] == 123.45


def test_bad_entry_skips_only_that_row():
    rows, bad = flatten_calendar(item(("2026-12-10", "2026-12-09", 50), ("2026-12-10", "2026-12-11", 60), ("nope", "2026-12-11", 1)), 7, "r", T0, CFG)
    assert bad == 2 and len(rows) == 1 and rows[0]["price_usd"] == 60


def test_wrong_currency_raises():
    with pytest.raises(ValueError):
        flatten_calendar(item(("2026-12-10", "2026-12-11", 1), currency="IDR"), 7, "r", T0, CFG)


def test_no_calendar_gives_no_rows():
    assert flatten_calendar({"currency": "USD"}, 7, "r", T0, CFG) == ([], 0)


@pytest.mark.parametrize("day,ran,want", [("2026-12-01", False, True), ("2026-12-17", False, True), ("2027-11-01", False, True), ("2027-11-30", False, True),
                                          ("2027-12-01", False, False), ("2026-11-30", False, False), ("2028-01-01", False, False), ("2026-12-01", True, False),
                                          ("2026-12-20", True, False)])
def test_due_today(day, ran, want):
    assert due_today(CFG, date.fromisoformat(day), ran) is want


class Conn:
    def __init__(self, unfinished=None, spent=0):
        self.unfinished, self.spent = unfinished, spent

    def execute(self, q, *a):
        row = (self.unfinished,) if self.unfinished and "finished_at IS NULL" in q else None if "finished_at IS NULL" in q else (self.spent,)
        return type("C", (), {"fetchone": lambda s: row})()


def test_spend_guard():
    check_price_spend(Conn(spent=Decimal('1.5')), CFG, 3)  # the database returns Decimal
    check_price_spend(Conn(spent=0), CFG, 182)  # 3.64 estimated
    check_price_spend(Conn(spent=6.0), CFG, 182)  # 9.64
    with pytest.raises(SpendLimitReached):
        check_price_spend(Conn(spent=6.5), CFG, 182)
    with pytest.raises(SpendLimitReached, match="unfinished"):
        check_price_spend(Conn(unfinished="abc"), CFG, 3)


from hotel_study.prices import fillable, find_gaps

D = date.fromisoformat


def test_find_gaps_and_fillable():
    dec = [D(f"2026-12-{d:02d}") for d in range(1, 32)]
    have = {1: set(dec), 2: set(dec[:11]), 3: set(dec) - {D("2026-12-03")}}
    gaps = find_gaps(D("2026-12-01"), have, [1, 2, 3, 4])
    assert 1 not in gaps and len(gaps[2]) == 20 and gaps[3] == [D("2026-12-03")] and len(gaps[4]) == 31  # hotel 4 has no rows at all
    f = fillable(gaps, D("2026-12-12"))
    assert 3 not in f and f[2][0] == D("2026-12-12") and len(f[4]) == 20  # 12 Dec to 31 Dec
    assert fillable(gaps, D("2027-01-01")) == {}


def test_february_length():
    assert len(find_gaps(D("2027-02-01"), {}, [1])[1]) == 28
