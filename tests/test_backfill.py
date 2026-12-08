"""Tests for gold_bot.backfill — downloading a multi-year archive.

The dangerous failure here is not an exception; it is a backfill that quietly
returns less history than was asked for, because a strategy evaluated over
18 months while you believe it was evaluated over 3 years is a wrong answer
that looks like a right one. Most of these tests are about that.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from gold_bot import backfill as B
from gold_bot.sources import FeedError


def _bars(d1: date, d2: date, every_min=5):
    out = []
    t = datetime(d1.year, d1.month, d1.day)
    end = datetime(d2.year, d2.month, d2.day)
    while t <= end:
        if t.weekday() < 5:
            out.append({"time": t, "open": 1.0, "high": 2.0, "low": 0.5,
                        "close": 1.5, "volume": 10.0, "spread": 0.3})
        t += timedelta(minutes=every_min)
    return out


# ------------------------------------------------------------ window plan

def test_plan_windows_is_exact_and_gapless():
    w = B.plan_windows(date(2024, 1, 1), date(2024, 3, 15), 31)
    assert w[0][0] == date(2024, 1, 1)
    assert w[-1][1] == date(2024, 3, 15)
    for a, b in zip(w, w[1:]):
        # next window starts the day after the previous one ends
        assert (b[0] - a[1]).days == 1


def test_plan_windows_single_day():
    assert B.plan_windows(date(2024, 5, 1), date(2024, 5, 1), 31) == [
        (date(2024, 5, 1), date(2024, 5, 1))]


def test_plan_windows_short_span_is_one_window():
    w = B.plan_windows(date(2024, 1, 1), date(2024, 1, 10), 31)
    assert len(w) == 1


def test_plan_windows_rejects_reversed_range():
    with pytest.raises(ValueError, match="before start"):
        B.plan_windows(date(2024, 2, 1), date(2024, 1, 1))


def test_plan_windows_rejects_bad_window_size():
    with pytest.raises(ValueError, match="window_days"):
        B.plan_windows(date(2024, 1, 1), date(2024, 1, 31), 0)


def test_plan_windows_covers_leap_day():
    w = B.plan_windows(date(2024, 2, 1), date(2024, 3, 1), 31)
    assert w[0][1] == date(2024, 3, 1)


# --------------------------------------------------------------- backfill

def test_backfill_returns_every_window_sorted_and_deduped():
    res = B.backfill(date(2024, 1, 1), date(2024, 1, 31),
                     fetch=_bars, window_days=7)
    assert res["bars"]
    times = [b["time"] for b in res["bars"]]
    assert times == sorted(times)
    assert len(times) == len(set(times))
    assert not res["failed_windows"]


def test_backfill_reports_empty_windows_instead_of_shortening_silently():
    """A window with no data must be visible, not absorbed."""
    def fetch(d1, d2):
        if d1.month == 2:
            return []
        return _bars(d1, d2)

    res = B.backfill(date(2024, 1, 1), date(2024, 3, 31),
                     fetch=fetch, window_days=31)
    assert res["empty_windows"]
    assert "EMPTY" in B.coverage_report(res)


def test_backfill_records_failures_and_keeps_going():
    def fetch(d1, d2):
        if d1.month == 2:
            raise FeedError("stooq said no")
        return _bars(d1, d2)

    res = B.backfill(date(2024, 1, 1), date(2024, 3, 31),
                     fetch=fetch, window_days=31)
    assert len(res["failed_windows"]) == 1
    assert "stooq said no" in res["failed_windows"][0][2]
    assert res["bars"]                       # the good windows still landed
    assert "FAILED" in B.coverage_report(res)


def test_backfill_survives_an_unexpected_exception_type():
    def fetch(d1, d2):
        raise RuntimeError("socket exploded")

    res = B.backfill(date(2024, 1, 1), date(2024, 1, 31),
                     fetch=fetch, window_days=31)
    assert res["bars"] == []
    assert "RuntimeError" in res["failed_windows"][0][2]


def test_backfill_with_no_data_says_so():
    res = B.backfill(date(2024, 1, 1), date(2024, 1, 31),
                     fetch=lambda a, b: [], window_days=31)
    assert res["bars"] == []
    assert "NOTHING downloaded" in B.coverage_report(res)


def test_backfill_later_window_wins_on_overlap():
    """Overlapping downloads must not produce duplicate timestamps."""
    dup = {"time": datetime(2024, 1, 5, 10, 0), "open": 9, "high": 9,
           "low": 9, "close": 9, "volume": 1, "spread": 0.3}

    def fetch(d1, d2):
        return [dup]

    res = B.backfill(date(2024, 1, 1), date(2024, 3, 31),
                     fetch=fetch, window_days=31)
    assert len(res["bars"]) == 1


def test_backfill_reports_requested_range_truthfully():
    res = B.backfill(date(2024, 1, 1), date(2024, 1, 31),
                     fetch=_bars, window_days=31)
    rep = B.coverage_report(res)
    assert "2024-01-01 .. 2024-01-31" in rep
    assert "bars" in rep


def test_backfill_actual_range_can_be_shorter_than_requested():
    """Weekend-only windows legitimately return nothing; the report must
    show the ACTUAL range alongside the requested one."""
    res = B.backfill(date(2024, 1, 1), date(2024, 1, 31),
                     fetch=_bars, window_days=31)
    assert res["first"].startswith("2024-01-01")
    assert "actual range" in B.coverage_report(res)


# ------------------------------------------------- range fetch in sources

def test_fetch_stooq_range_rejects_a_reversed_window():
    from gold_bot import sources
    with pytest.raises(FeedError, match="is after"):
        sources.fetch_stooq_range("xauusd", "m5", date(2025, 1, 1),
                                  date(2024, 1, 1))


def test_fetch_stooq_range_requires_both_ends():
    from gold_bot import sources
    with pytest.raises(FeedError, match="needs both"):
        sources.fetch_stooq_range("xauusd", "m5", None, date(2024, 1, 1))


def test_fetch_stooq_range_validates_the_interval():
    from gold_bot import sources
    with pytest.raises(FeedError, match="interval"):
        sources.fetch_stooq_range("xauusd", "nope", date(2024, 1, 1),
                                  date(2024, 1, 2))


def test_fetch_stooq_range_accepts_dates_and_strings():
    """Both call styles must build the same URL; parse happens downstream."""
    from gold_bot import sources
    seen = {}

    def fake_get(url, timeout=None):
        seen["url"] = url
        raise FeedError("stop here")

    orig = sources._get
    sources._get = fake_get
    try:
        with pytest.raises(FeedError):
            sources.fetch_stooq_range("xauusd", "m5", date(2024, 1, 1),
                                      date(2024, 1, 2))
        a = seen["url"]
        with pytest.raises(FeedError):
            sources.fetch_stooq_range("xauusd", "m5", "20240101", "20240102")
        b = seen["url"]
    finally:
        sources._get = orig
    assert a == b
    assert "d1=20240101" in a and "d2=20240102" in a


# ------------------------------------------------- preflight & diagnosis

def test_preflight_stops_immediately_when_host_is_unreachable():
    """The bug this exists for: 24 windows x 20s to learn 'no route'.

    A preflight must make an unreachable host fail in one request, and must
    NOT report it as a data shortage.
    """
    calls = []

    def fake_probe(url, timeout=None):
        calls.append(url)
        return {"ok": False, "host": "stooq.com", "bytes": 0,
                "error": "stooq.com: host did not answer before the timeout"}

    res = B.backfill(date(2024, 1, 1), date(2025, 12, 31),
                     probe_fn=fake_probe)
    assert len(calls) == 1                      # one probe, not 24 windows
    assert res["unreachable"]
    assert res["bars"] == []
    assert res["failed_windows"] == []


def test_unreachable_is_not_reported_as_a_data_shortage():
    def fake_probe(url, timeout=None):
        return {"ok": False, "host": "stooq.com", "bytes": 0,
                "error": "stooq.com: TLS blocked mid-handshake"}

    res = B.backfill(date(2024, 1, 1), date(2024, 1, 31), probe_fn=fake_probe)
    rep = B.coverage_report(res)
    assert "UNREACHABLE" in rep
    assert "network block is not a" in rep
    assert "no data for this range" not in rep


def test_reachable_host_proceeds_to_fetch():
    def fake_probe(url, timeout=None):
        return {"ok": True, "host": "stooq.com", "bytes": 10, "error": None}

    res = B.backfill(date(2024, 1, 1), date(2024, 1, 31),
                     fetch=_bars, probe_fn=fake_probe)
    assert res["bars"]
    assert not res.get("unreachable")


def test_injected_fetcher_skips_the_preflight():
    """Tests must never touch the network; a stub fetch implies no probe."""
    called = []

    def boom(url, timeout=None):
        called.append(url)
        raise AssertionError("preflight must not run for an injected fetcher")

    res = B.backfill(date(2024, 1, 1), date(2024, 1, 31),
                     fetch=_bars, probe_fn=boom)
    assert called == []
    assert res["bars"]


def test_coverage_report_offers_a_fallback_command():
    def fake_probe(url, timeout=None):
        return {"ok": False, "host": "stooq.com", "bytes": 0, "error": "x"}

    rep = B.coverage_report(B.backfill(date(2024, 1, 1), date(2024, 1, 31),
                                       probe_fn=fake_probe))
    assert "curl" in rep
    assert "yahoo" in rep


# -------------------------------------------------- error classification

@pytest.mark.parametrize("exc,fragment", [
    (TimeoutError("timed out"), "firewall"),
    (OSError("Connection refused"), "refused"),
    (OSError("[Errno -2] Name or service not known"), "resolve"),
    (OSError("[SSL: CERTIFICATE_VERIFY_FAILED]"), "TLS"),
    (OSError("Network is unreachable"), "no route"),
])
def test_network_errors_say_what_to_do(exc, fragment):
    assert fragment.lower() in B.sources._classify(exc).lower()


def test_unknown_errors_are_still_labelled():
    assert "ValueError" in B.sources._classify(ValueError("odd"))
