"""Tests for gold_bot.backfill_yahoo — the achievable Yahoo backfill."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from gold_bot import backfill_yahoo as BY
from gold_bot.sources import FeedError


def _daily(a, b):
    out, t = [], a
    while t < b:
        if t.weekday() < 5:
            out.append({"time": t, "open": 1.0, "high": 2.0, "low": 0.5,
                        "close": 1.5, "volume": 1.0})
        t += timedelta(days=1)
    return out


def test_full_window_is_reported_truthfully():
    r = BY.fetch_window("1d", 365, fetch=_daily)
    assert r["ok"]
    assert r["span_days"] > 300


def test_truncated_window_still_writes_but_is_visible():
    """It must not pretend a week is three years."""
    r = BY.fetch_window("1d", 1093,
                        fetch=lambda a, b: _daily(b - timedelta(days=5), b))
    assert r["ok"]
    assert r["span_days"] < 10
    assert r["span_days"] < r["requested_days"] * 0.5


def test_http_422_is_a_failure_not_an_empty_success():
    def refuse(a, b):
        raise FeedError("answered HTTP 422: too far back")
    r = BY.fetch_window("5m", 1093, fetch=refuse)
    assert not r["ok"]
    assert "422" in r["error"]


def test_empty_response_is_a_failure():
    r = BY.fetch_window("1d", 365, fetch=lambda a, b: [])
    assert not r["ok"]


def test_window_is_end_anchored_at_now():
    """The request must end at 'now', so the newest bar is current."""
    seen = {}

    def spy(a, b):
        seen["d1"], seen["d2"] = a, b
        return _daily(a, b)

    BY.fetch_window("1d", 30, fetch=spy)
    now = datetime.now(timezone.utc)
    assert abs((seen["d2"] - now).total_seconds()) < 120
    assert abs((seen["d1"] - (now - timedelta(days=30))).total_seconds()) < 120
