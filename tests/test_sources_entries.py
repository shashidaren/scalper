import json
from datetime import datetime

import pytest

from scalp_dash import entries, feed, sources

# ------------------------------------------------------------------ sources

YAHOO_FIXTURE = json.dumps({
    "chart": {"result": [{
        "timestamp": [1756000000, 1756000300, 1756000600],
        "indicators": {"quote": [{
            "open": [4010.5, 4011.0, None],
            "high": [4012.0, 4013.5, None],
            "low": [4009.0, 4010.2, None],
            "close": [4011.25, 4012.75, None],
            "volume": [512, 640, None],
        }]},
        "meta": {"symbol": "GC=F"},
    }], "error": None}
})

STOOQ_FIXTURE = (
    "Date,Time,Open,High,Low,Close,Volume\n"
    "2026-08-24,021300,4607.8,4608.63,4607.6,4608.6,82\n"
    "2026-08-24,021400,4608.6,4608.6,4607.25,4607.28,81\n"
)


def test_parse_yahoo_drops_null_bars():
    bars = sources.parse_yahoo(YAHOO_FIXTURE)
    assert len(bars) == 2                      # the None bar is skipped
    b = bars[0]
    assert b["open"] == 4010.5 and b["close"] == 4011.25
    assert b["time"] == datetime.utcfromtimestamp(1756000000)
    assert b["time"].tzinfo is None            # naive UTC, feed convention


def test_parse_yahoo_bad_payload_raises():
    with pytest.raises(sources.FeedError):
        sources.parse_yahoo("not json")
    with pytest.raises(sources.FeedError):
        sources.parse_yahoo(json.dumps(
            {"chart": {"result": [], "error": {"description": "boom"}}}))


def test_parse_stooq():
    bars = sources.parse_stooq(STOOQ_FIXTURE)
    assert len(bars) == 2
    assert bars[0]["time"] == datetime(2026, 8, 24, 2, 13)
    assert bars[1]["low"] == 4607.25


def test_parse_stooq_error_page():
    with pytest.raises(sources.FeedError):
        sources.parse_stooq("No data")


def test_write_csv_roundtrip(tmp_path):
    bars = sources.parse_stooq(STOOQ_FIXTURE)
    out = tmp_path / "gold.csv"
    sources.write_csv(out, bars)
    rows = out.read_text().splitlines()
    assert rows[0] == "time,open,high,low,close,tick_volume,spread"
    assert rows[1].startswith("2026-08-24 02:13:00,4607.8")
    back = feed.load_bars(out)
    assert back[0]["close"] == 4608.6 and back[0]["volume"] == 82


def test_tf_name():
    assert sources._tf_name("5m") == "M5"
    assert sources._tf_name("m5") == "M5"
    assert sources._tf_name("1h") == "H1"
    assert sources._tf_name("h1") == "H1"
    assert sources._tf_name("1d") == "D1"


# ------------------------------------------------------------------ entries

def _walk(n=250, start=4000.0, seed=7.0):
    """Synthetic bars: gentle trend + a bit of shape so setups can form."""
    bars, price = [], start
    for i in range(n):
        drift = 0.15 if i > n // 3 else -0.05
        o = price
        c = o + drift + ((i * 13) % 7 - 3) * 0.2
        h = max(o, c) + 0.6 + ((i * 5) % 3) * 0.2
        l = min(o, c) - 0.6 - ((i * 11) % 3) * 0.2
        v = 100 + ((i * 17) % 5) * 20 + (300 if i % 40 == 0 else 0)
        bars.append({"time": datetime(2026, 8, 24, 0, 0).replace(
            minute=i % 60, hour=8 + i // 60),
            "open": round(o, 2), "high": round(h, 2),
            "low": round(l, 2), "close": round(c, 2), "volume": float(v)})
        price = c
    return bars


def test_signals_have_valid_geometry():
    bars = _walk()
    sigs = entries.evaluate_window(bars)
    assert sigs, "expected signals on synthetic data"
    for s in sigs:
        risk = abs(s["entry"] - s["stop"])
        assert risk > 0
        if s["direction"] == "long":
            assert s["stop"] < s["entry"] < s["targets"][0] < s["targets"][1]
        else:
            assert s["stop"] > s["entry"] > s["targets"][0] > s["targets"][1]
        assert 40 <= s["confidence"] <= 92
        assert s["reasons"]
        assert s["rr"] > 0


def test_signals_on_real_data():
    bars = feed.load_bars()
    sigs = entries.evaluate_window(bars, start=len(bars) - 1200)
    kinds = {s["kind"] for s in sigs}
    assert len(sigs) >= 10, "entry engine should find setups in real data"
    assert kinds <= {"value_breakout", "poc_pullback", "vwap_reclaim",
                     "climax_reversal", "value_reversion"}


def test_dedupe_keeps_strongest():
    bars = _walk()
    sigs = entries.evaluate_window(bars)
    for a, b in zip(sigs, sigs[1:]):
        if a["kind"] == b["kind"] and a["direction"] == b["direction"]:
            assert b["bar"] - a["bar"] > 3


def test_warmup_is_silent():
    bars = _walk(45)
    assert entries.signals_at(bars, 5) == []


def test_position_size():
    assert entries.position_size(10_000, 1.0, 5.0) == 20.0   # $100 / $5
    assert entries.position_size(10_000, 1.0, 0.0) == 0.0
    assert entries.position_size(100, 1.0, 90.0) == 0.1      # never below min
