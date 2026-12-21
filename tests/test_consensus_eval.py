from datetime import datetime, timedelta

import pytest

from gold_bot import consensus_eval as CE


def _bar(i=0, **changes):
    t = datetime(2026, 12, 7, 9, 30) + timedelta(minutes=5 * i)
    row = {"time": t, "open": 100.0, "high": 100.2, "low": 99.8,
           "close": 100.0, "volume": 100.0, "spread": 0.30}
    row.update(changes)
    return row


def _csv(rows):
    return "time,open,high,low,close,tick_volume,spread\n" + "\n".join(
        f"{b['time']:%Y-%m-%d %H:%M:%S},{b['open']},{b['high']},{b['low']},"
        f"{b['close']},{b['volume']},{round(b['spread'] * 100)}" for b in rows
    ) + "\n"


def test_research_loader_requires_explicit_positive_spread_and_order(tmp_path):
    p = tmp_path / "bars.csv"
    p.write_text(_csv([_bar(0), _bar(1)]))
    bars = CE.load_research_bars(p)
    assert len(bars) == 2 and bars[0]["spread"] == pytest.approx(.30)

    p.write_text(_csv([_bar(0, spread=0)]))
    with pytest.raises(ValueError, match="spread must be observed"):
        CE.load_research_bars(p)

    p.write_text(_csv([_bar(1), _bar(0)]))
    with pytest.raises(ValueError, match="strictly increasing"):
        CE.load_research_bars(p)


def test_loader_rejects_bad_ohlc_and_unaligned_timestamp(tmp_path):
    p = tmp_path / "bars.csv"
    p.write_text(_csv([_bar(0, high=99.0)]))
    with pytest.raises(ValueError, match="inconsistent OHLC"):
        CE.load_research_bars(p)
    p.write_text(_csv([_bar(0, time=datetime(2026, 12, 7, 9, 32))]))
    with pytest.raises(ValueError, match="aligned"):
        CE.load_research_bars(p)


def test_next_open_fills_pay_spread_and_slippage_on_both_sides():
    b = _bar()
    assert CE._entry_fill(b, "long", .05, 1) == pytest.approx(100.20)
    assert CE._entry_fill(b, "short", .05, 1) == pytest.approx(99.80)
    assert CE._exit_fill(100, b, "long", .10, 1) == pytest.approx(99.75)
    assert CE._exit_fill(100, b, "short", .10, 1) == pytest.approx(100.25)


def test_ambiguous_same_bar_stop_and_target_resolves_stop_first():
    pos = {"side": "long", "stop": 99.0, "target": 101.0}
    b = _bar(low=98.5, high=101.5)
    fill, reason = CE._exit_on_bar(pos, b, .10, 1)
    assert reason == "stop"
    assert fill < 99.0

    pos = {"side": "short", "stop": 101.0, "target": 99.0}
    fill, reason = CE._exit_on_bar(pos, b, .10, 1)
    assert reason == "stop"
    assert fill > 101.0


def test_replay_enters_on_next_open_and_closes_with_costs(monkeypatch):
    bars = [_bar(i) for i in range(75)]
    bars[61].update(open=100.0, high=100.5, low=99.5, close=100.0)
    plan = {"side": "long", "stop": 99.0, "targets": [101.0]}

    def analyze(_bars, i, quote=None):
        return {"i": i, "levels": plan if i == 60 else None}

    def timing(result, _bars, _live):
        return {"technical_checks_passed": result["i"] == 60,
                "side": "BUY", "status": "WAIT — RISK NOT VERIFIED"}

    monkeypatch.setattr(CE.consensus, "analyze", analyze)
    monkeypatch.setattr(CE.consensus, "entry_timing", timing)
    result = CE.run(bars)
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.signal_time == bars[60]["time"].isoformat()
    assert trade.entry_time == bars[61]["time"].isoformat()
    assert trade.entry == pytest.approx(100.20)
    assert trade.exit_reason == "time exit"
    assert trade.r < 0  # round-trip spread and slippage are charged


def test_open_trade_is_flattened_before_friday_weekend_gap(monkeypatch):
    friday = datetime(2026, 12, 11, 14, 50)
    bars = [_bar(i, time=friday + timedelta(minutes=5 * i)) for i in range(75)]
    bars[62]["time"] = datetime(2026, 12, 13, 22, 0)
    for i in range(63, len(bars)):
        bars[i]["time"] = bars[i - 1]["time"] + timedelta(minutes=5)
    plan = {"side": "long", "stop": 99.0, "targets": [101.0]}

    monkeypatch.setattr(CE.consensus, "analyze",
                        lambda _bars, i, quote=None: {"i": i, "levels": plan if i == 60 else None})
    monkeypatch.setattr(CE.consensus, "entry_timing",
                        lambda result, _bars, _live: {
                            "technical_checks_passed": result["i"] == 60,
                            "side": "BUY", "status": "WAIT — RISK NOT VERIFIED"})
    result = CE.run(bars)
    assert result.trades
    assert result.trades[0].exit_reason == "weekend flat"
    assert result.trades[0].exit_time == bars[61]["time"].isoformat()


def test_screening_verdict_fails_short_unverified_sample(capsys):
    bars = [_bar(i) for i in range(2)]
    passed = CE.evaluate(bars, provenance="test fixture, not broker-verified",
                         holdout_start="2026-12-07T09:35:00")
    output = capsys.readouterr().out
    assert not passed
    assert "FAIL — not enough evidence" in output
    assert "need at least 60 holdout days" in output
    assert "need at least 30 holdout trades" in output


def test_entry_gap_is_skipped_and_midweek_gap_flattens(monkeypatch):
    # Signal on bar 60, then a 2-hour midweek gap before bar 61 -> skip fill.
    monday = datetime(2026, 12, 7, 9, 30)
    bars = [_bar(i, time=monday + timedelta(minutes=5 * i)) for i in range(75)]
    for i in range(61, len(bars)):
        bars[i]["time"] = bars[i]["time"] + timedelta(hours=2)
    plan = {"side": "long", "stop": 99.0, "targets": [101.0]}
    monkeypatch.setattr(CE.consensus, "analyze",
                        lambda _bars, i, quote=None: {"i": i, "levels": plan if i == 60 else None})
    monkeypatch.setattr(CE.consensus, "entry_timing",
                        lambda result, _bars, _live: {
                            "technical_checks_passed": result["i"] == 60,
                            "side": "BUY", "status": "WAIT — RISK NOT VERIFIED"})
    res = CE.run(bars)
    assert res.trades == []
    assert res.skipped.get("feed gap at the fill") == 1

    # Signal on bar 60, fills on bar 61, then 2-hour gap on Wednesday -> gap flat.
    wed = datetime(2026, 12, 9, 9, 30)
    bars2 = [_bar(i, time=wed + timedelta(minutes=5 * i)) for i in range(75)]
    for i in range(62, len(bars2)):
        bars2[i]["time"] = bars2[i]["time"] + timedelta(hours=2)
    res2 = CE.run(bars2)
    assert len(res2.trades) == 1
    assert res2.trades[0].exit_reason == "gap flat"
    assert res2.trades[0].exit_time == bars2[61]["time"].isoformat()


def test_fvg_slice_report_uses_real_newline(capsys):
    CE._report_fvg_slices(CE.RunResult([], {}), "TEST")
    out = capsys.readouterr().out
    assert out.startswith("\nTEST · FVG CONTEXT")
    assert "\\n" not in out
