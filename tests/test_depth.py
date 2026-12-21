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
    assert "network/parse failure" in D._verdict(res)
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


# ------------------------------------------------------- finding the limit

def _feed_capped_at(limit_days, step_min):
    def f(a, b):
        if (b - a).days > limit_days:
            raise FeedError("answered HTTP 422: too far back")
        out, t = [], a
        while t < b:
            if t.weekday() < 5:
                out.append({"time": t, "open": 1.0, "high": 2.0, "low": 0.5,
                            "close": 1.5, "volume": 1.0})
            t += timedelta(minutes=step_min)
        return out
    return f


def test_find_limit_discovers_a_7_day_cap():
    r = D.find_limit("5m", fetch=_feed_capped_at(7, 5))
    assert 3 <= r["limit_days"] <= 9
    assert "longest window served" in D.limit_report(r)


def test_find_limit_discovers_a_59_day_cap():
    r = D.find_limit("1h", fetch=_feed_capped_at(59, 60))
    assert 40 <= r["limit_days"] <= 62


def test_find_limit_uses_few_requests_not_the_whole_ladder():
    """A refusal bounds the answer; the ladder must not run to the end."""
    r = D.find_limit("5m", fetch=_feed_capped_at(7, 5))
    assert len(r["history"]) < len(D.LADDER)


def test_find_limit_detects_a_full_archive():
    r = D.find_limit("1h", fetch=_feed_capped_at(5000, 60))
    assert r["limit_days"] >= 1000


def test_find_limit_survives_a_total_outage():
    def down(a, b):
        raise FeedError("network down")
    r = D.find_limit("5m", fetch=down)
    assert r["limit_days"] == 0
    assert "NOTHING servable" in D.limit_report(r)


def test_weekend_only_window_is_not_mistaken_for_truncation(monkeypatch):
    """A 3-day window over a weekend legitimately holds ~1 day of bars.

    Comparing span to the request called this truncation and reported
    "0 days of history"; the truncation test must look at how late the FIRST
    bar is, not how much of the window is populated.
    """
    class _FixedMonday(datetime):
        @classmethod
        def now(cls, tz=None):
            # Fix to Monday so the 3-day window [Fri, Mon] always spans a weekend.
            base = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
            return base if tz is not None else base.replace(tzinfo=None)

    monkeypatch.setattr(D, "datetime", _FixedMonday)

    def weekend_only(a, b):
        out, t = [], a
        while t < b:
            if t.weekday() >= 5:
                out.append({"time": t, "open": 1.0, "high": 2.0, "low": 0.5,
                            "close": 1.5, "volume": 1.0})
            t += timedelta(minutes=5)
        return out
    # Only days 3 and 7 are requested before any refusal, both weekend-heavy;
    # the point is that find_limit returns a sane bound rather than 0.
    r = D.find_limit("5m", fetch=weekend_only,
                     ladder=[3, 7, 14])
    assert r["limit_days"] >= 3


# ------------------------------------------------------ refusal vs network

def test_http_422_is_reported_as_a_refusal_not_a_network_error():
    def refused(a, b):
        raise FeedError("https://x answered HTTP 422: range too long")
    res = D.measure("5m", 3, fetch=refused)
    assert res["refused"] is True
    assert res["http"] == 422
    v = D._verdict(res)
    assert "REFUSED" in v
    assert "network" in v            # explicitly says it is NOT a network fault


def test_network_failure_is_not_reported_as_a_refusal():
    def down(a, b):
        raise FeedError("query1.finance.yahoo.com: TLS blocked mid-handshake")
    res = D.measure("5m", 3, fetch=down)
    assert res["refused"] is False
    assert "network/parse failure" in D._verdict(res)


def test_http_error_hints_exist_for_the_codes_yahoo_uses():
    from gold_bot import sources
    for code in (401, 403, 404, 422, 429):
        assert code in sources.HTTP_HINTS
    assert "coarser interval" in sources.HTTP_HINTS[422]


# ------------------------------------- tz-aware / tz-naive mixing (regression)

def test_to_naive_utc_normalises_both_ways():
    from gold_bot import sources
    naive = datetime(2026, 12, 8, 5, 0)
    aware = naive.replace(tzinfo=timezone.utc)
    assert sources.to_naive_utc(naive) == naive
    assert sources.to_naive_utc(aware) == naive
    # a non-UTC zone must be converted, not merely stripped
    from datetime import timedelta as _td
    tokyo = aware.astimezone(timezone(_td(hours=9)))
    assert sources.to_naive_utc(tokyo) == naive


def test_find_limit_handles_tz_aware_bars():
    """REGRESSION: a real run crashed with 'can't subtract offset-naive and
    offset-aware datetimes' because parse_yahoo returns naive bars while the
    request window is aware. The fake bars in the original tests were naive,
    so the mix was never exercised."""
    def aware_bars(a, b):
        if (b - a).days > 400:
            raise FeedError("answered HTTP 422")
        out, t = [], a.replace(tzinfo=timezone.utc)
        while t.replace(tzinfo=None) < b:
            if t.weekday() < 5:
                out.append({"time": t, "open": 1.0, "high": 2.0, "low": 0.5,
                            "close": 1.5, "volume": 1.0})
            t += timedelta(hours=1)
        return out

    r = D.find_limit("1h", fetch=aware_bars)      # must not raise
    assert r["limit_days"] > 300
    assert "longest window served" in D.limit_report(r)


def test_find_limit_handles_tz_naive_bars():
    r = D.find_limit("1h", fetch=_feed_capped_at(730, 60))
    assert r["limit_days"] >= 700


def test_measure_survives_aware_bars():
    def aware(a, b):
        return [{"time": a.replace(tzinfo=timezone.utc), "open": 1.0,
                 "high": 2.0, "low": 0.5, "close": 1.5, "volume": 1.0}]
    res = D.measure("1h", 1, fetch=aware)
    assert res["ok"]


def test_cli_main_does_not_crash_on_aware_bars(monkeypatch):
    """The crash surfaced through main(), so assert main() itself survives."""
    def aware_bars(a, b, symbol=None):
        if (b - a).days > 200:
            raise FeedError("answered HTTP 422")
        out, t = [], a.replace(tzinfo=timezone.utc)
        while t.replace(tzinfo=None) < b:
            if t.weekday() < 5:
                out.append({"time": t, "open": 1.0, "high": 2.0, "low": 0.5,
                            "close": 1.5, "volume": 1.0})
            t += timedelta(hours=1)
        return out

    from gold_bot import sources
    monkeypatch.setattr(sources, "fetch_yahoo",
                        lambda **kw: aware_bars(kw.get("d1"), kw.get("d2")))
    monkeypatch.setattr("sys.argv", ["depth", "--intervals", "1h", "--years", "1"])
    D.main()                        # raises if the tz bug returns


def test_limit_report_notes_truncation_on_shortest_rung():
    res = {
        "interval": "5m", "limit_days": 0, "span_days": 1,
        "history": [(3, True)],
        "best": {"bars": 100, "earliest": datetime(2026, 12, 6), "latest": datetime(2026, 12, 7)},
    }
    text = D.limit_report(res)
    assert "shortest window (3d) was truncated" in text
    assert "~0 days" not in text
