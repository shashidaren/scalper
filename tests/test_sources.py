
import json
from datetime import datetime, timedelta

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

def _mkbar(t, o, h, l, c, v):
    return {"time": t, "open": o, "high": h, "low": l,
            "close": c, "volume": float(v)}


FIXTURE_NOW = datetime(2026, 12, 31, 23, 59)    # after every fixture bar


def _mk(t0, n, px=4000.0, step=0.0, vol=100):
    from datetime import timedelta
    return [_mkbar(t0 + timedelta(minutes=5 * k), px + step * k,
                         px + step * k + 1, px + step * k - 1, px + step * k, vol)
            for k in range(n)]


def test_merge_into_creates_then_appends_only_new(tmp_path):
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 7, 10, 0)
    r = sources.merge_into(p, _mk(t0, 10), now=FIXTURE_NOW)
    assert r["added"] == 10 and r["refused"] is None
    # second feed overlaps the last 5 and brings 4 new bars + 1 partial
    from datetime import timedelta
    feed = _mk(t0 + timedelta(minutes=25), 9)
    feed.append(_mkbar(t0 + timedelta(minutes=70, seconds=11), 1, 1, 1, 1, 0))
    r = sources.merge_into(p, feed, now=FIXTURE_NOW)
    assert r["added"] == 4 and r["overlap"] == 5 and r["refused"] is None
    bars = engine.load_bars(p)
    assert len(bars) == 14 and bars[-1]["time"] == t0 + timedelta(minutes=65)
    # third: nothing new -> no-op, file untouched
    before = p.read_bytes()
    r = sources.merge_into(p, feed, now=FIXTURE_NOW)
    assert r["added"] == 0 and p.read_bytes() == before


def test_merge_into_refuses_a_different_instrument(tmp_path):
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 7, 10, 0)
    sources.merge_into(p, _mk(t0, 20, px=3800.0), now=FIXTURE_NOW)
    before = p.read_bytes()
    # futures-like feed ~ +0.8 % over the same timestamps
    r = sources.merge_into(p, _mk(t0, 30, px=3830.0), now=FIXTURE_NOW)
    assert r["added"] == 0 and "different instrument" in r["refused"]
    assert p.read_bytes() == before


def test_merge_into_refuses_unverifiable_gap(tmp_path):
    from datetime import timedelta
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 1, 10, 0)
    sources.merge_into(p, _mk(t0, 20, px=3800.0), now=FIXTURE_NOW)
    r = sources.merge_into(p, _mk(t0 + timedelta(days=10), 20, px=3800.0), now=FIXTURE_NOW)
    assert r["added"] == 0 and "cannot verify" in r["refused"]
    # a short hole with a continuous price is fine
    r = sources.merge_into(p, _mk(t0 + timedelta(hours=3), 20, px=3801.0), now=FIXTURE_NOW)
    assert r["added"] == 20 and r["refused"] is None


def test_merge_keeps_existing_rows_verbatim_and_history_prefix(tmp_path):
    p = tmp_path / "g.csv"
    p.write_text("time,open,high,low,close,tick_volume,spread\n"
                 "2026-12-07 10:00:00,1,2,0.5,1.5,10,25\n"
                 "2026-12-07 10:05:00,1,2,0.5,1.5,10,25\n")
    from datetime import timedelta
    t0 = datetime(2026, 12, 7, 10, 5)
    sources.merge_into(p, _mk(t0, 3, px=1.5), now=FIXTURE_NOW)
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


# ------------------------------------------------ 2026-12-08: forming candle
def test_merge_into_drops_the_on_grid_forming_candle(tmp_path):
    """A poll returns the CURRENT candle on the grid (06:40:00 at 06:43).
    It must not be written as a closed bar — that is the bug the odd-second
    check could not see (seconds == 0)."""
    from datetime import datetime
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 8, 6, 30)

    def poll(n, at):
        return [_mkbar(t0 + timedelta(minutes=5 * k), 4000, 4001, 3999, 4000, 100)
                for k in range(n)]

    # poll at 06:41: 06:30 closed 06:35, 06:35 closed 06:40 -> both complete
    sources.merge_into(p, poll(2, None), now=datetime(2026, 12, 8, 6, 41))
    assert engine.load_bars(p)[-1]["time"] == datetime(2026, 12, 8, 6, 35)
    # poll at 06:43: the feed also carries 06:40, which closes at 06:45
    r = sources.merge_into(p, poll(3, None), now=datetime(2026, 12, 8, 6, 43))
    assert r["added"] == 0 and r["refused"] is None      # nothing new & complete
    assert engine.load_bars(p)[-1]["time"] == datetime(2026, 12, 8, 6, 35)


def test_merge_into_never_writes_the_forming_candle(tmp_path):
    from datetime import datetime
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 8, 6, 30)
    feed = [_mkbar(t0 + timedelta(minutes=5 * k), 4000, 4001, 3999, 4000, 100)
            for k in range(4)]                      # 06:30 .. 06:45
    r = sources.merge_into(p, feed, now=datetime(2026, 12, 8, 6, 48))
    # 06:45 closes at 06:50 -> the only one still forming
    assert r["added"] == 3 and r["dropped_forming"].startswith("2026-12-08T06:45")
    assert engine.load_bars(p)[-1]["time"] == datetime(2026, 12, 8, 6, 40)


def test_drop_forming_honours_the_interval():
    from datetime import datetime
    bars = _mk(datetime(2026, 12, 8, 6, 0), 2)   # 06:00 closes 06:05, 06:05 closes 06:10
    kept, info = sources.drop_forming(bars, interval=300,
                                      now=datetime(2026, 12, 8, 6, 6))
    assert [b["time"].strftime("%H:%M") for b in kept] == ["06:00"]
    assert info["dropped_forming"].endswith("06:05")   # still forming at 06:06
    kept, info = sources.drop_forming(bars, interval=300,
                                      now=datetime(2026, 12, 8, 6, 10, 30))
    assert len(kept) == 2 and info is None             # 06:05 closed at 06:10


def test_yahoo_url_converts_non_utc_timezone_aware_bounds():
    from datetime import timezone
    tz_plus8 = timezone(timedelta(hours=8))
    d1 = datetime(2026, 12, 7, 8, 0, tzinfo=tz_plus8)   # 00:00 UTC
    d2 = datetime(2026, 12, 8, 8, 0, tzinfo=tz_plus8)   # 00:00 UTC
    aware_url = sources.yahoo_url(d1=d1, d2=d2)
    utc_url = sources.yahoo_url(d1=datetime(2026, 12, 7, 0, 0), d2=datetime(2026, 12, 8, 0, 0))
    assert aware_url == utc_url


def test_parse_stooq_accepts_colon_separated_time():
    text = (
        "Date,Time,Open,High,Low,Close,Volume\n"
        "2026-08-24,02:13:00,4607.8,4608.63,4607.6,4608.6,82\n"
    )
    bars = sources.parse_stooq(text)
    assert len(bars) == 1 and bars[0]["time"] == datetime(2026, 8, 24, 2, 13)


def test_merge_into_deduplicates_new_bars_with_same_timestamp(tmp_path):
    p = tmp_path / "g.csv"
    t0 = datetime(2026, 12, 7, 10, 0)
    sources.merge_into(p, _mk(t0, 6), now=FIXTURE_NOW)
    dup_t = t0 + timedelta(minutes=30)
    feed = _mk(t0 + timedelta(minutes=5), 5) + [
        _mkbar(dup_t, 4000, 4001, 3999, 4000, 100),
        _mkbar(dup_t, 4000, 4001, 3999, 4000, 100),
    ]
    res = sources.merge_into(p, feed, now=FIXTURE_NOW)
    assert res["added"] == 1
    assert len(engine.load_bars(p)) == 7
