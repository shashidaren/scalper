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


# ---------------------------------------------------------------- merging

def _mk(t0, n, px=4000.0, step=0.0, vol=100):
    from datetime import timedelta
    return [sources._bar(t0 + timedelta(minutes=5 * k), px + step * k,
                         px + step * k + 1, px + step * k - 1, px + step * k, vol)
            for k in range(n)]


def test_merge_into_creates_then_appends_only_new(tmp_path):
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 7, 10, 0)
    r = sources.merge_into(p, _mk(t0, 10))
    assert r["added"] == 10 and r["refused"] is None
    # second feed overlaps the last 5 and brings 4 new bars + 1 partial
    from datetime import timedelta
    feed = _mk(t0 + timedelta(minutes=25), 9)
    feed.append(sources._bar(t0 + timedelta(minutes=70, seconds=11), 1, 1, 1, 1, 0))
    r = sources.merge_into(p, feed)
    assert r["added"] == 4 and r["overlap"] == 5 and r["refused"] is None
    bars = engine.load_bars(p)
    assert len(bars) == 14 and bars[-1]["time"] == t0 + timedelta(minutes=65)
    # third: nothing new -> no-op, file untouched
    before = p.read_bytes()
    r = sources.merge_into(p, feed)
    assert r["added"] == 0 and p.read_bytes() == before


def test_merge_into_refuses_a_different_instrument(tmp_path):
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 7, 10, 0)
    sources.merge_into(p, _mk(t0, 20, px=3800.0))
    before = p.read_bytes()
    # futures-like feed ~ +0.8 % over the same timestamps
    r = sources.merge_into(p, _mk(t0, 30, px=3830.0))
    assert r["added"] == 0 and "different instrument" in r["refused"]
    assert p.read_bytes() == before


def test_merge_into_refuses_unverifiable_gap(tmp_path):
    from datetime import timedelta
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 1, 10, 0)
    sources.merge_into(p, _mk(t0, 20, px=3800.0))
    r = sources.merge_into(p, _mk(t0 + timedelta(days=10), 20, px=3800.0))
    assert r["added"] == 0 and "cannot verify" in r["refused"]
    # a short hole with a continuous price is fine
    r = sources.merge_into(p, _mk(t0 + timedelta(hours=3), 20, px=3801.0))
    assert r["added"] == 20 and r["refused"] is None


def test_merge_keeps_existing_rows_verbatim_and_history_prefix(tmp_path):
    p = tmp_path / "g.csv"
    p.write_text("time,open,high,low,close,tick_volume,spread\n"
                 "2026-12-07 10:00:00,1,2,0.5,1.5,10,25\n"
                 "2026-12-07 10:05:00,1,2,0.5,1.5,10,25\n")
    from datetime import timedelta
    t0 = datetime(2026, 12, 7, 10, 5)
    sources.merge_into(p, _mk(t0, 3, px=1.5))
    lines = p.read_text().splitlines()
    assert lines[1] == "2026-12-07 10:00:00,1,2,0.5,1.5,10,25"   # spread kept
    assert len(lines) == 1 + 4


def test_cli_merge_into_uses_fake_fetch(tmp_path, monkeypatch, capsys):
    import sys
    t0 = datetime(2026, 12, 7, 10, 0)
    monkeypatch.setattr(sources, "fetch_yahoo", lambda s, i: _mk(t0, 6))
    p = tmp_path / "g.csv"
    monkeypatch.setattr(sys, "argv", ["sources", "--source", "yahoo",
                                      "--merge-into", str(p)])
    sources.main()
    assert "merged 6 new bar(s)" in capsys.readouterr().out
    sources.main()
    assert "merged 0 new bar(s)" in capsys.readouterr().out
