"""Tests for gold_bot.depth — measuring how much history a host can get.

The whole point of this module is to distinguish "Yahoo gave me 3 years" from
"Yahoo accepted a 3-year request and silently kept the last 5 days", so the
tests are mostly about that distinction surviving.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from gold_bot import depth as D
from gold_bot.sources import FeedError


def _every_bar(a, b, step_min=5):
    out, t = [], a
    while t < b:
        if t.weekday() < 5:
            out.append({"time": t, "open": 1.0, "high": 2.0, "low": 0.5,
                        "close": 1.5, "volume": 1.0})
        t += timedelta(minutes=step_min)
    return out


def _capped(a, b, keep_days=5, step_min=5):
    """The failure mode: accept the window, return only the recent tail."""
    return _every_bar(b - timedelta(days=keep_days), b, step_min)


def test_expected_bars_scales_with_window_and_interval():
    a = datetime(2025, 1, 1, tzinfo=timezone.utc)
    b = datetime(2025, 1, 31, tzinfo=timezone.utc)
    assert D.expected_bars(a, b, "5m") > D.expected_bars(a, b, "1h")
    assert D.expected_bars(a, b, "1d") < 100


def test_expected_bars_uses_session_factors_not_24_7():
    """A 5m bar every 5 minutes 24/7 for 7 days would be 2016 bars; gold
    trades ~5/7 of days and ~23/24 of hours, so the honest count is lower."""
    a = datetime(2025, 1, 1, tzinfo=timezone.utc)
    b = a + timedelta(days=7)
    assert D.expected_bars(a, b, "5m") < 2016 * 0.85


def test_full_archive_is_detected_as_real_history():
    res = D.measure("5m", 3, fetch=_every_bar)
    assert res["ok"]
    assert "REAL HISTORY" in D._verdict(res)
    assert res["retention"] > 0.9


def test_capped_response_is_not_mistaken_for_an_archive():
    """The critical case: Yahoo says yes and returns 5 days out of 3 years."""
    res = D.measure("5m", 3, fetch=_capped)
    assert res["ok"]                      # the request DID succeed
    assert "NO ARCHIVE" in D._verdict(res)
    assert res["retention"] < 0.05


def test_partial_truncation_is_reported_as_partial():
    def half(a, b):
        return _every_bar(b - timedelta(days=120), b)

    res = D.measure("5m", 3, fetch=half)
    assert "partial" in D._verdict(res)


def test_feed_error_is_reported_not_raised():
    def boom(a, b):
        raise FeedError("stooq.com: blocked")

    res = D.measure("5m", 3, fetch=boom)
    assert not res["ok"]
    assert "cannot fetch" in D._verdict(res)
    assert res["bars"] == 0


def test_empty_response_is_reported():
    res = D.measure("5m", 3, fetch=lambda a, b: [])
    assert not res["ok"]
    assert "no bars" in res["error"]


def test_measure_reports_the_true_earliest_bar():
    res = D.measure("5m", 3, fetch=_every_bar)
    assert res["earliest"] < res["latest"]
    assert res["span_days"] > 1000


# ------------------------------------------------------- yahoo URL builder

def test_yahoo_url_range_form_is_unchanged():
    from gold_bot import sources
    assert sources.yahoo_url("GC=F", "5m").endswith("interval=5m&range=5d")


def test_yahoo_url_period_form_uses_epoch_seconds():
    from gold_bot import sources
    d1 = datetime(2023, 1, 1, tzinfo=timezone.utc)
    d2 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    url = sources.yahoo_url("GC=F", "5m", d1, d2)
    assert "period1=1672531200" in url
    assert "period2=1767225600" in url
    assert "range=" not in url


def test_yahoo_url_period_requires_both_ends():
    import pytest
    from gold_bot import sources
    with pytest.raises(FeedError, match="together"):
        sources.yahoo_url("GC=F", "5m", datetime(2023, 1, 1), None)


def test_yahoo_url_rejects_a_reversed_period():
    import pytest
    from gold_bot import sources
    with pytest.raises(FeedError, match="not before"):
        sources.yahoo_url("GC=F", "5m", datetime(2024, 1, 2),
                          datetime(2024, 1, 1))


def test_yahoo_url_validates_the_interval():
    import pytest
    from gold_bot import sources
    with pytest.raises(FeedError, match="interval"):
        sources.yahoo_url("GC=F", "7m")
