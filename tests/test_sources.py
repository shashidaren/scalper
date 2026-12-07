import json
from datetime import datetime

import pytest

from gold_bot import engine, sources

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
    assert len(bars) == 2
    b = bars[0]
    assert b["open"] == 4010.5 and b["close"] == 4011.25
    assert b["time"] == datetime.utcfromtimestamp(1756000000)
    assert b["time"].tzinfo is None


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
    back = engine.load_bars(out)
    assert back[0]["close"] == 4608.6 and back[0]["volume"] == 82


def test_tf_name():
    assert sources._tf_name("5m") == "M5"
    assert sources._tf_name("m5") == "M5"
    assert sources._tf_name("1h") == "H1"
    assert sources._tf_name("h1") == "H1"
    assert sources._tf_name("1d") == "D1"
