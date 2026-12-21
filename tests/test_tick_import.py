"""Tests for the tick -> canonical M5 builder (the data path this EA actually has)."""
from datetime import datetime, timezone

import pytest

from gold_bot import tick_import
from gold_bot.consensus_eval import load_research_bars

V102 = ("time_msc_raw,time_raw,time_msc_minus_server_offset,time_minus_server_offset,"
        "server_offset_minutes_at_export,bid,ask,last,volume,flags")
LEGACY = "time_msc_utc,bid,ask,last,volume,flags"


def _ms(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _v102(rows):
    """rows: (server time ISO, bid, ask) with a +120 minute server offset."""
    lines = [V102]
    for stamp, bid, ask in rows:
        raw = _ms(stamp)
        lines.append(f"{raw},{stamp},{raw - 120 * 60_000},x,120,{bid},{ask},0,0,1254")
    return "\n".join(lines) + "\n"


def _legacy(rows, header=LEGACY):
    lines = [header]
    for stamp, bid, ask in rows:
        lines.append(f"{_ms(stamp)},{bid},{ask},0,0,1254")
    return "\n".join(lines) + "\n"


def _write(tmp_path, text, name="ticks.csv"):
    path = tmp_path / name
    path.write_text(text)
    return path


def _many(days=2, per_bar=3, start="2026-12-07T00:00:00"):
    """A dense, deterministic tick stream (weekday-aligned, one bar per 5 min)."""
    rows = []
    base = _ms(start)
    bars = days * 288
    for b in range(bars):
        for k in range(per_bar):
            stamp = datetime.fromtimestamp((base + b * 300_000) / 1000, timezone.utc)
            iso = stamp.strftime("%Y-%m-%dT%H:%M:%S")
            # server time = UTC + 2h, so the raw field must be shifted
            server = datetime.fromtimestamp(
                (base + b * 300_000 + k * 1000 + 120 * 60_000) / 1000,
                timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            bid = 4000 + b * 0.1 + k * 0.01
            rows.append((server, f"{bid:.2f}", f"{bid + 0.30 + k * 0.01:.2f}"))
            del iso
    return rows


def test_bars_use_bid_ohlc_and_median_spread(tmp_path):
    text = _v102([("2026-12-07T02:00:00", "4000.00", "4000.50"),
                  ("2026-12-07T02:01:00", "4001.00", "4001.40"),
                  ("2026-12-07T02:04:00", "3999.00", "3999.60")])
    path = _write(tmp_path, text)
    ticks, meta = tick_import._ticks(path, server_offset_minutes=None,
                                     legacy_utc_column="server", start_ms=None, end_ms=None)
    assert meta["time_source"] == "utc column"
    bars, stats = tick_import.build_bars(ticks)
    assert len(bars) == 1
    bar = bars[0]
    assert bar["time"] == datetime(2026, 12, 7, 0, 0)      # 02:00 server -> 00:00 UTC
    assert (bar["open"], bar["high"], bar["low"], bar["close"]) == (4000.0, 4001.0, 3999.0, 3999.0)
    assert bar["volume"] == 3.0
    # median of 0.50, 0.40, 0.60 -> 0.50
    assert bar["spread"] == pytest.approx(0.50)


def test_legacy_column_is_server_time_by_default_and_utc_on_request(tmp_path):
    text = _legacy([("2026-12-07T09:00:00", "4000.00", "4000.50")])
    path = _write(tmp_path, text)
    ticks, meta = tick_import._ticks(path, server_offset_minutes=120,
                                     legacy_utc_column="server", start_ms=None, end_ms=None)
    assert "treated as server time" in meta["time_source"]
    bars, _ = tick_import.build_bars(ticks)
    assert bars[0]["time"] == datetime(2026, 12, 7, 7, 0)

    ticks, meta = tick_import._ticks(path, server_offset_minutes=None,
                                     legacy_utc_column="utc", start_ms=None, end_ms=None)
    assert meta["time_source"].startswith("time_msc_utc taken as UTC")
    bars, _ = tick_import.build_bars(ticks)
    assert bars[0]["time"] == datetime(2026, 12, 7, 9, 0)


def test_raw_timestamps_without_an_offset_are_refused(tmp_path, capsys):
    path = _write(tmp_path, "time_msc_raw,bid,ask\n1797498000036,4000.00,4000.50\n")
    assert tick_import.convert([path], tmp_path / "o.csv") == 2
    assert "--server-offset-minutes" in capsys.readouterr().err


def test_a_file_without_a_time_column_is_refused(tmp_path, capsys):
    path = _write(tmp_path, "bid,ask\n4000.00,4000.50\n")
    assert tick_import.convert([path], tmp_path / "o.csv") == 2
    assert "no time_msc_* column" in capsys.readouterr().err


def test_overlapping_exports_are_deduplicated(tmp_path, capsys):
    rows = [("2026-12-07T02:00:00", "4000.00", "4000.50"),
            ("2026-12-07T02:01:00", "4000.10", "4000.60")]
    first = _write(tmp_path, _v102(rows), "a.csv")
    second = _write(tmp_path, _v102(rows[1:]), "b.csv")
    ticks, _ = tick_import._ticks(first, server_offset_minutes=None,
                                  legacy_utc_column="server", start_ms=None, end_ms=None)
    more, _ = tick_import._ticks(second, server_offset_minutes=None,
                                 legacy_utc_column="server", start_ms=None, end_ms=None)
    bars, stats = tick_import.build_bars(ticks + more)
    assert stats["duplicates"] == 1
    assert bars[0]["volume"] == 2.0


def test_stale_zero_spread_buckets_are_dropped(tmp_path):
    text = _v102([("2026-12-07T02:00:00", "4000.00", "4000.50"),
                  ("2026-12-07T02:05:00", "4000.00", "4000.00")])   # ask == bid
    path = _write(tmp_path, text)
    ticks, _ = tick_import._ticks(path, server_offset_minutes=None,
                                  legacy_utc_column="server", start_ms=None, end_ms=None)
    assert len(ticks) == 1                                   # the stale quote is skipped
    bars, stats = tick_import.build_bars(ticks)
    assert len(bars) == 1 and stats["zero_spread_bars"] == 0


def test_a_dense_stream_converts_and_passes_the_evaluator_loader(tmp_path, capsys):
    path = _write(tmp_path, _v102(_many(days=2)))
    out = tmp_path / "GOLD_M5_TICKS.csv"
    assert tick_import.convert([path], out) == 0
    bars = load_research_bars(out)
    assert len(bars) == 2 * 288
    assert bars[0]["spread"] == pytest.approx(0.31)          # median of .30/.31/.32
    assert bars[0]["time"] == datetime(2026, 12, 7, 0, 0)
    printed = capsys.readouterr().out
    assert "loader check" in printed and "cannot produce a verdict" in printed


def test_short_files_are_refused_without_writing(tmp_path, capsys):
    path = _write(tmp_path, _v102([("2026-12-07T02:00:00", "4000.00", "4000.50")]))
    out = tmp_path / "o.csv"
    assert tick_import.convert([path], out) == 3
    assert not out.exists()
    assert "under the 500-bar floor" in capsys.readouterr().err


def test_existing_output_needs_force(tmp_path):
    path = _write(tmp_path, _v102(_many(days=2)))
    out = tmp_path / "o.csv"
    out.write_text("precious\n")
    assert tick_import.convert([path], out) == 2
    assert out.read_text() == "precious\n"
    assert tick_import.convert([path], out, force=True) == 0
    assert out.read_text().startswith("time,open")


def test_date_window_filters_ticks(tmp_path):
    rows = [("2026-12-07T02:00:00", "4000.00", "4000.50"),
            ("2026-12-07T09:00:00", "4010.00", "4010.50")]
    path = _write(tmp_path, _v102(rows))
    ticks, _ = tick_import._ticks(path, server_offset_minutes=None,
                                  legacy_utc_column="server",
                                  start_ms=_ms("2026-12-07T05:00:00"), end_ms=None)
    bars, _ = tick_import.build_bars(ticks)
    assert len(bars) == 1 and bars[0]["time"] == datetime(2026, 12, 7, 7, 0)


# ------------------------------------------------ cross-check vs the EA's bars

def _diag_csv(bars, spread_points=55):
    lines = ["bar_server_epoch,bar_server_time,bar_utc_epoch,bar_utc_time,"
             "utc_offset_minutes,point_size,open,high,low,close,tick_volume,spread_points"]
    for bar in bars:
        utc = int(bar["time"].replace(tzinfo=timezone.utc).timestamp())
        lines.append(f"{utc + 7200},x,{utc},x,120,0.01000000,"
                     f"{bar['open']:.2f},{bar['high']:.2f},{bar['low']:.2f},"
                     f"{bar['close']:.2f},{int(bar['volume'])},{spread_points}")
    return "\n".join(lines) + "\n"


def test_cross_check_passes_when_the_sources_agree(tmp_path, capsys):
    path = _write(tmp_path, _v102(_many(days=2)))
    ticks, _ = tick_import._ticks(path, server_offset_minutes=None,
                                  legacy_utc_column="server", start_ms=None, end_ms=None)
    bars, _ = tick_import.build_bars(ticks)
    diag = tmp_path / "gold_m5_diag.csv"
    diag.write_text(_diag_csv(bars, spread_points=31))
    out = tmp_path / "o.csv"
    assert tick_import.convert([path], out, cross_check_path=diag) == 0
    printed = capsys.readouterr().out
    assert "CROSS-CHECK" in printed and "VERDICT: PASS" in printed
    assert f"overlap {len(bars)}" in printed


def test_cross_check_flags_bars_that_disagree(tmp_path, capsys):
    path = _write(tmp_path, _v102(_many(days=1)))
    ticks, _ = tick_import._ticks(path, server_offset_minutes=None,
                                  legacy_utc_column="server", start_ms=None, end_ms=None)
    bars, _ = tick_import.build_bars(ticks)
    shifted = [dict(bar) for bar in bars]
    shifted[3] = {**shifted[3], "close": shifted[3]["close"] + 3.0}
    diag = tmp_path / "gold_m5_diag.csv"
    diag.write_text(_diag_csv(shifted))
    out = tmp_path / "o.csv"
    assert tick_import.convert([path], out, cross_check_path=diag) == 4
    printed = capsys.readouterr().out
    assert "VERDICT: DIFFERS" in printed
    assert "worst closes" in printed
    assert not out.exists(), "a file that disagrees with the terminal must not be written"

    assert tick_import.convert([path], out, cross_check_path=diag,
                               accept_mismatch=True) in (0, 3)


def test_cross_check_without_overlap_says_so(tmp_path, capsys):
    path = _write(tmp_path, _v102(_many(days=1)))
    diag = tmp_path / "gold_m5_diag.csv"
    diag.write_text(_diag_csv([{"time": datetime(2020, 1, 1), "open": 1, "high": 1,
                                "low": 1, "close": 1, "volume": 1}]))
    code = tick_import.convert([path], tmp_path / "o.csv", cross_check_path=diag)
    printed = capsys.readouterr().out
    assert "no overlap" in printed
    assert "VERDICT" not in printed
    assert code in (0, 3), "a source with no overlap is unverified, not a disagreement"


def test_cross_check_rejects_a_file_that_is_not_a_bar_log(tmp_path, capsys):
    path = _write(tmp_path, _v102(_many(days=1)))
    diag = tmp_path / "bogus.csv"
    diag.write_text("a,b,c\n1,2,3\n")
    assert tick_import.convert([path], tmp_path / "o.csv", cross_check_path=diag) == 2
    assert "not an EA bar log" in capsys.readouterr().err


def test_from_to_converts_non_utc_offset_instead_of_overwriting():
    assert tick_import._iso_to_utc_ms("2026-12-07T08:00:00+08:00") == _ms("2026-12-07T00:00:00")
    assert tick_import._iso_to_utc_ms("2026-12-07T00:00:00Z") == _ms("2026-12-07T00:00:00")


def test_convert_validates_tmp_file_before_replacing_output(tmp_path, monkeypatch, capsys):
    path = _write(tmp_path, _v102(_many(days=2)))
    out = tmp_path / "o.csv"
    import gold_bot.consensus_eval as ce
    monkeypatch.setattr(ce, "load_research_bars", lambda _p: (_ for _ in ()).throw(ValueError("bad csv")))
    assert tick_import.convert([path], out) == 3
    assert not out.exists()
    assert not out.with_suffix(".tmp.csv").exists()
    assert "bad csv" in capsys.readouterr().err


def test_load_diag_bars_uses_point_size_and_keeps_zero_spread(tmp_path):
    bars = [{"time": datetime(2026, 12, 7, 0, 0), "open": 4000.0, "high": 4001.0,
             "low": 3999.0, "close": 4000.5, "volume": 5.0, "spread": 0.30}]
    diag_path = tmp_path / "diag.csv"
    diag_path.write_text(_diag_csv(bars, spread_points=300))
    diag = tick_import.load_diag_bars(diag_path, point_size=0.001)
    assert diag[bars[0]["time"]]["spread"] == pytest.approx(0.30)

    diag_zero = tmp_path / "diag_zero.csv"
    diag_zero.write_text(_diag_csv(bars, spread_points=0))
    res = tick_import.cross_check(bars, tick_import.load_diag_bars(diag_zero))
    assert res["spread"] == [pytest.approx(0.30)]
