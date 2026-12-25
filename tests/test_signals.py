"""Unit tests for gold_bot.signals using synthetic OHLC data (no MT5 needed)."""

from __future__ import annotations

import pathlib
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from gold_bot import signals
from gold_bot.config import ConfigError, Settings, load_settings
from gold_bot.signals import (
    BIAS_LONG,
    BIAS_SHORT,
    BIAS_WARMUP,
    FLAT,
    LONG,
    SHORT,
    MicroContext,
    Position,
    compute_h1,
    current_bias,
    evaluate,
    make_plan,
    micro_trend_warning,
    replay,
    step,
)

UTC = timezone.utc
START = datetime(2026, 1, 1, tzinfo=UTC)
# H1 bars start after the 40 synthetic D1 bars have closed (D1 avail = open + 1 day).
H1_START = START + timedelta(days=41)


def make_bars(closes, start=START, step_delta=timedelta(hours=1), spread=0.5) -> pd.DataFrame:
    """Build OHLC bars from closes. Open is the previous close; high/low add ``spread``."""
    closes = list(closes)
    opens = [closes[0]] + closes[:-1]
    rows = []
    for i, (o, c) in enumerate(zip(opens, closes)):
        rows.append({
            "time": pd.Timestamp(start + i * step_delta),
            "open": float(o),
            "high": float(max(o, c) + spread),
            "low": float(min(o, c) - spread),
            "close": float(c),
            "tick_volume": 1,
        })
    frame = pd.DataFrame(rows)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return frame


def empty_bars() -> pd.DataFrame:
    return pd.DataFrame(columns=["time", "open", "high", "low", "close", "tick_volume"])


def small_cfg(**overrides) -> Settings:
    """Short lookbacks so synthetic series warm up quickly. Other defaults kept."""
    base = dict(symbol="XAUUSD", sma_len=20, d1_bars=60, baseline_len=10, atr_len=10,
                slope_lookback=5, rsi_len=5, bb_len=10)
    base.update(overrides)
    return Settings(**base)


def ramp_then_breakout(n: int = 60, step_up: float = 0.2, jump: float = 1.7) -> list[float]:
    """Slow uptrend, then one bar that closes well above the band."""
    closes = [100.0 + step_up * i for i in range(n)]
    closes.append(closes[-1] + jump)
    return closes


# ---------------------------------------------------------------------------
# D1 macro gate
# ---------------------------------------------------------------------------
def test_d1_bias_long_when_close_above_sma():
    cfg = small_cfg()
    d1 = make_bars([100 + i for i in range(40)], step_delta=timedelta(days=1))
    bias, close, sma = current_bias(d1, cfg)
    assert bias == BIAS_LONG
    assert close > sma


def test_d1_bias_short_when_close_below_sma():
    cfg = small_cfg()
    d1 = make_bars([200 - i for i in range(40)], step_delta=timedelta(days=1))
    bias, close, sma = current_bias(d1, cfg)
    assert bias == BIAS_SHORT
    assert close < sma


def test_d1_bias_warms_up_without_enough_bars():
    cfg = small_cfg()
    d1 = make_bars([100 + i for i in range(5)], step_delta=timedelta(days=1))
    bias, _, sma = current_bias(d1, cfg)
    assert bias == BIAS_WARMUP
    assert sma is None


def test_d1_bias_uses_only_bars_closed_before_h1_bar():
    """An H1 bar at 00:00 on day N must not see the D1 bar that opens on day N."""
    cfg = small_cfg()
    d1 = make_bars([100 + i for i in range(40)], step_delta=timedelta(days=1))
    # H1 bar opening exactly when the last D1 bar opens: that D1 bar is not complete yet.
    last_d1_open = d1["time"].iloc[-1]
    h1 = make_bars([150.0] * 3, start=last_d1_open.to_pydatetime(), step_delta=timedelta(hours=1))
    frame = compute_h1(h1, d1, cfg)
    assert frame["bias"].iloc[0] == BIAS_LONG  # from the previous D1 bar, which is complete
    # The bias must come from the D1 bar before the last one, not the forming one.
    d1_prev_only = d1.iloc[:-1]
    expected, _, _ = current_bias(d1_prev_only, cfg)
    assert frame["bias"].iloc[0] == expected


def test_no_buy_against_short_bias_even_with_breakout():
    cfg = small_cfg()
    d1 = make_bars([200 - i for i in range(40)], step_delta=timedelta(days=1))
    h1 = make_bars(ramp_then_breakout(), start=H1_START)
    frame = compute_h1(h1, d1, cfg)
    assert frame["bias"].iloc[-1] == BIAS_SHORT
    assert not frame["long_ok"].any()


def test_no_buy_against_short_bias_with_the_production_200_sma():
    """The literal SMA200 gate (production default) also blocks a breakout BUY."""
    cfg = small_cfg(sma_len=200)
    d1 = make_bars([200 - i for i in range(250)], step_delta=timedelta(days=1))
    h1 = make_bars(ramp_then_breakout(), start=START + timedelta(days=251))
    frame = compute_h1(h1, d1, cfg)
    assert frame["bias"].iloc[-1] == BIAS_SHORT
    assert not frame["long_ok"].any()


# ---------------------------------------------------------------------------
# H1 three-check breakout filter
# ---------------------------------------------------------------------------
def long_d1() -> pd.DataFrame:
    return make_bars([100 + i for i in range(40)], step_delta=timedelta(days=1))


def test_three_checks_pass_on_clean_breakout():
    cfg = small_cfg()
    frame = compute_h1(make_bars(ramp_then_breakout(), start=H1_START), long_d1(), cfg)
    last = frame.iloc[-1]
    assert last["close"] > last["upper"]
    assert last["slope"] > cfg.min_slope_atr * last["atr"]
    assert last["dist"] > cfg.min_dist_atr * last["atr"]
    assert bool(frame["long_ok"].iloc[-1]) is True


def test_check_a_breakout_needed():
    """Without a close above the upper band, no BUY, even if the other two pass."""
    cfg = small_cfg()
    frame = compute_h1(make_bars(ramp_then_breakout(jump=0.0), start=H1_START), long_d1(), cfg)
    last = frame.iloc[-1]
    assert last["close"] <= last["upper"]
    assert bool(frame["long_ok"].iloc[-1]) is False


def test_check_b_slope_threshold_blocks_signal():
    """Raising min_slope_atr above the real slope blocks the same bar."""
    frame = compute_h1(make_bars(ramp_then_breakout(), start=H1_START), long_d1(), small_cfg(min_slope_atr=50.0))
    assert not frame["long_ok"].any()


def test_check_c_distance_threshold_blocks_signal():
    frame = compute_h1(make_bars(ramp_then_breakout(), start=H1_START), long_d1(), small_cfg(min_dist_atr=50.0))
    assert not frame["long_ok"].any()


def test_short_side_is_symmetric():
    cfg = small_cfg()
    short_d1 = make_bars([200 - i for i in range(40)], step_delta=timedelta(days=1))
    closes = [200.0 - 0.2 * i for i in range(60)]
    closes.append(closes[-1] - 1.7)
    frame = compute_h1(make_bars(closes, start=H1_START), short_d1, cfg)
    assert bool(frame["short_ok"].iloc[-1]) is True
    assert not frame["long_ok"].any()


# ---------------------------------------------------------------------------
# Split-entry ladder and staged TP / HOLD %
# ---------------------------------------------------------------------------
def neutral_row(time, close, high, low, **extra) -> dict:
    """A bar row with no overheat and no new signal. Callers override fields as needed."""
    row = {
        "time": pd.Timestamp(time), "open": close, "high": high, "low": low, "close": close,
        "long_ok": False, "short_ok": False, "atr": 2.0, "rsi": 50.0, "prev_rsi": 50.0,
        "bb_upper": 500.0, "bb_lower": -500.0, "prev_close": close,
        "prev_bb_upper": 500.0, "prev_bb_lower": -500.0,
    }
    row.update(extra)
    return row


def open_long_row(t0=START, entry=100.0, atr_value=2.0) -> dict:
    return neutral_row(t0, entry, entry + 0.5, entry - 0.5, long_ok=True, atr=atr_value)


def test_plan_ladder_and_levels_for_long():
    cfg = small_cfg()
    plan = make_plan(LONG, close=100.0, atr_value=2.0, cfg=cfg)
    assert plan.e1 == 100.0
    assert plan.e2 == pytest.approx(100.0 - 0.5 * 2.0)      # 0.5 ATR pullback
    assert plan.e3 == pytest.approx(100.0 - 1.0 * 2.0)      # 1.0 ATR pullback
    assert plan.stop == pytest.approx(100.0 - 2.0 * 2.0)    # stop_atr_mult * ATR
    assert plan.tps == pytest.approx((103.0, 106.0, 109.0))  # 1.5 / 3.0 / 4.5 ATR
    assert plan.shares == (0.50, 0.25, 0.25)


def test_hold_pct_progression_100_75_56_42():
    cfg = small_cfg()
    pos, events = step(Position(), open_long_row(), cfg)
    assert pos.side == LONG and pos.hold_pct == 100.0
    assert [e.kind for e in events] == ["OPEN"]

    holds = []
    for bar_index, high in enumerate([103.5, 106.5, 109.5], start=1):
        row = neutral_row(START + timedelta(hours=bar_index), 101.0, high, 100.5)
        pos, events = step(pos, row, cfg)
        holds.append(round(pos.hold_pct))
        assert pos.tp_stage == bar_index
        assert events[0].kind == f"TP{bar_index}"
    assert holds == [75, 56, 42]


def test_tp_levels_are_checked_after_entry_bar_only():
    """Entry bar high already above TP1 must not count as a TP hit on the entry bar."""
    cfg = small_cfg()
    row = neutral_row(START, 100.0, 110.0, 99.5, long_ok=True, atr=2.0)
    pos, events = step(Position(), row, cfg)
    assert pos.tp_stage == 0 and pos.hold_pct == 100.0
    assert all(e.kind != "TP1" for e in events)


def test_break_even_exit_only_after_tp3():
    cfg = small_cfg()
    pos, _ = step(Position(), open_long_row(), cfg)
    # TP1 and TP2 hit, then a close below entry: not yet, TP3 not reached.
    for bar_index, high in enumerate([103.5, 106.5], start=1):
        pos, _ = step(pos, neutral_row(START + timedelta(hours=bar_index), 101.0, high, 100.5), cfg)
    close_below = neutral_row(START + timedelta(hours=3), 99.6, 100.2, 99.4)
    pos, events = step(pos, close_below, cfg)
    assert pos.is_open
    assert all(e.kind != "EXIT" for e in events)


def test_break_even_exit_after_tp3():
    cfg = small_cfg()
    pos, _ = step(Position(), open_long_row(), cfg)
    for bar_index, high in enumerate([103.5, 106.5, 109.5], start=1):
        pos, _ = step(pos, neutral_row(START + timedelta(hours=bar_index), 101.0, high, 100.5), cfg)
    assert pos.tp_stage == 3 and round(pos.hold_pct) == 42

    # Stop (96) is not touched; the H1 close falls back through the entry (100).
    close_below = neutral_row(START + timedelta(hours=4), 99.6, 100.2, 99.4)
    pos, events = step(pos, close_below, cfg)
    assert not pos.is_open
    exits = [e for e in events if e.kind == "EXIT"]
    assert len(exits) == 1 and "break-even" in exits[0].detail


def test_stop_hit_exits_position():
    cfg = small_cfg()
    pos, _ = step(Position(), open_long_row(), cfg)
    pos, events = step(pos, neutral_row(START + timedelta(hours=1), 95.0, 95.5, 95.0), cfg)
    assert not pos.is_open
    assert events[0].kind == "EXIT" and "stop" in events[0].detail


def test_opposite_confirmed_signal_exits_and_reverses():
    cfg = small_cfg()
    pos, _ = step(Position(), open_long_row(), cfg)
    flip = neutral_row(START + timedelta(hours=1), 99.0, 99.5, 98.5, short_ok=True, atr=2.0)
    pos, events = step(pos, flip, cfg)
    kinds = [e.kind for e in events]
    assert kinds == ["EXIT", "OPEN"]
    assert pos.side == SHORT


def test_overheat_alert_after_tp3_does_not_change_hold():
    cfg = small_cfg()
    pos, _ = step(Position(), open_long_row(), cfg)
    for bar_index, high in enumerate([103.5, 106.5, 109.5], start=1):
        pos, _ = step(pos, neutral_row(START + timedelta(hours=bar_index), 101.0, high, 100.5), cfg)
    hold_before = pos.hold_pct
    # RSI leaves overbought (was 75, now 65) while the close stays above entry.
    overheat = neutral_row(START + timedelta(hours=4), 108.0, 108.5, 107.5, rsi=65.0, prev_rsi=75.0)
    pos, events = step(pos, overheat, cfg)
    assert pos.is_open
    assert any(e.kind == "ALERT" for e in events)
    assert pos.hold_pct == hold_before


# ---------------------------------------------------------------------------
# Full pipeline on synthetic bars
# ---------------------------------------------------------------------------
def test_evaluate_reports_buy_on_clean_breakout_with_plan():
    cfg = small_cfg()
    guide = evaluate(long_d1(), make_bars(ramp_then_breakout(), start=H1_START), cfg)
    assert guide.status == "OK"
    assert guide.bias == BIAS_LONG
    assert guide.signal == "BUY"
    assert guide.plan is not None and guide.plan.side == LONG
    assert guide.position.side == LONG


def test_evaluate_no_setup_when_flat_and_no_breakout():
    cfg = small_cfg()
    closes = [100.0 + 0.2 * i for i in range(60)]
    guide = evaluate(long_d1(), make_bars(closes, start=H1_START), cfg)
    assert guide.signal == "NO SETUP"
    assert guide.position.side == FLAT


def test_evaluate_warms_up_with_empty_inputs():
    cfg = small_cfg()
    guide = evaluate(make_bars([100.0] * 3, step_delta=timedelta(days=1)), empty_bars(), cfg)
    assert guide.status.startswith("WARMING UP")
    assert guide.signal == "WARMING UP"


def test_replay_matches_step_by_step():
    cfg = small_cfg()
    frame = compute_h1(make_bars(ramp_then_breakout(), start=H1_START), long_d1(), cfg)
    result = replay(frame, cfg)
    assert result.position.side == LONG
    assert any(e.kind == "OPEN" for e in result.events)


# ---------------------------------------------------------------------------
# Settings and safety
# ---------------------------------------------------------------------------
def test_missing_symbol_fails_with_clear_message(tmp_path: pathlib.Path):
    with pytest.raises(ConfigError, match="GOLD_MT5_SYMBOL"):
        load_settings(env={}, dotenv_path=tmp_path / "missing.env")


def test_env_overrides_dotenv_and_parses_values(tmp_path: pathlib.Path):
    dotenv = tmp_path / ".env"
    dotenv.write_text('GOLD_MT5_SYMBOL="FILE"\nGOLD_SMA_LEN=150\n# comment\n', encoding="utf-8")
    settings = load_settings(env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_TP_ATR_MULTS": "1,2,3"},
                             dotenv_path=dotenv)
    assert settings.symbol == "XAUUSD"
    assert settings.sma_len == 150
    assert settings.tp_atr_mults == (1.0, 2.0, 3.0)


def test_invalid_number_is_a_config_error(tmp_path: pathlib.Path):
    with pytest.raises(ConfigError, match="GOLD_SMA_LEN"):
        load_settings(env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_SMA_LEN": "abc"},
                      dotenv_path=tmp_path / "none.env")


def test_persist_position_parses_bool_from_env(tmp_path: pathlib.Path):
    on = load_settings(env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_PERSIST_POSITION": "1"},
                       dotenv_path=tmp_path / "none.env")
    assert on.persist_position is True
    off = load_settings(env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_PERSIST_POSITION": "false"},
                        dotenv_path=tmp_path / "none.env")
    assert off.persist_position is False


def test_persist_position_requires_a_state_path():
    with pytest.raises(ConfigError, match="GOLD_POSITION_STATE_PATH"):
        Settings(symbol="XAUUSD", persist_position=True,
                 position_state_path="   ").validate()


def test_invalid_bool_is_a_config_error(tmp_path: pathlib.Path):
    with pytest.raises(ConfigError, match="GOLD_PERSIST_POSITION"):
        load_settings(env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_PERSIST_POSITION": "maybe"},
                      dotenv_path=tmp_path / "none.env")


def test_package_contains_no_order_calls():
    root = pathlib.Path(__file__).resolve().parents[1] / "gold_bot"
    forbidden = ("order_" + "send", "order_" + "check")
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for name in forbidden:
            assert name not in text, f"{name} found in {path.name}"


def test_indicator_helpers_are_finite_after_warmup():
    closes = pd.Series([100.0 + (i % 7) for i in range(60)])
    bars = make_bars(closes.tolist())
    assert signals.atr(bars, 10).dropna().gt(0).all()
    assert signals.rsi(closes, 5).dropna().between(0, 100).all()
    upper, lower = signals.bollinger(closes, 10, 2.0)
    assert (upper.dropna() >= lower.dropna()).all()


def test_tp_atr_mults_must_be_positive_and_increasing():
    for bad in ((0.0, 1.0, 2.0), (-1.0, 2.0, 3.0), (3.0, 2.0, 1.0), (1.0, 1.0, 2.0)):
        with pytest.raises(ConfigError, match="TP_ATR_MULTS"):
            small_cfg(tp_atr_mults=bad).validate()


def test_stale_replayed_position_is_ignored_for_display():
    """A position opened long before the last bar must not show as HOLD."""
    closes = ramp_then_breakout(jump=1.7) + [113.5] * 6  # breakout, then price holds above it
    h1 = make_bars(closes, start=H1_START)
    old_limit = small_cfg(max_position_age_bars=2)
    guide = evaluate(long_d1(), h1, old_limit)
    assert guide.position.side == FLAT
    assert guide.signal == "NO SETUP"
    assert "ignored" in guide.status and guide.plan is None

    fresh = evaluate(long_d1(), h1, small_cfg(max_position_age_bars=500))
    assert fresh.signal == "HOLD"
    assert fresh.position.side == LONG


def test_position_age_counts_bars_not_wall_clock_over_a_holiday_gap():
    """A Friday setup is a few *bars* old on Monday, however many hours passed.

    The guard used to measure wall-clock hours, so a still-open Friday plan
    silently vanished after every weekend/holiday (status even claimed it was
    "over N H1 bars" when it was only a handful of bars old).
    """
    closes = ramp_then_breakout(jump=1.7) + [113.5] * 6  # opens at bar 60 of 67
    h1 = make_bars(closes, start=H1_START)
    times = [H1_START + timedelta(hours=i) for i in range(61)]
    times += [H1_START + timedelta(hours=61 + 72 + i) for i in range(6)]  # 72h closed gap
    h1["time"] = pd.to_datetime(times, utc=True)
    guide = evaluate(long_d1(), h1, small_cfg(max_position_age_bars=48))
    assert guide.position.side == LONG
    assert guide.signal == "HOLD"
    assert "ignored" not in guide.status


def test_ignored_position_trims_do_not_leak_into_events():
    """An ignored old setup's TP trims must not draw markers or raise alerts.

    The replay events of an ignored position are filtered to those *before*
    it opened; a later spike through its TP levels belongs to the ignored
    plan, not to the (flat) guide being displayed.
    """
    closes = ramp_then_breakout(jump=1.7) + [113.5] * 6
    h1 = make_bars(closes, start=H1_START)
    h1.loc[len(h1) - 2, "high"] = 130.0  # spike through TP1..TP3, closes unchanged
    guide = evaluate(long_d1(), h1, small_cfg(max_position_age_bars=2))
    assert guide.position.side == FLAT
    assert guide.events == []
    # Control: with a generous age limit the same spike really hits the TPs.
    fresh = evaluate(long_d1(), h1, small_cfg(max_position_age_bars=500))
    assert {"TP1", "TP2", "TP3"} <= {event.kind for event in fresh.events}


def test_tracked_position_survives_the_age_guard():
    """A persisted (tracked) position is kept even when it is over the age limit."""
    cfg = small_cfg(max_position_age_bars=2)
    closes = ramp_then_breakout(jump=1.7) + [113.5] * 6  # breakout, then flat bars
    h1 = make_bars(closes, start=H1_START)
    opened_at = (H1_START + timedelta(hours=60)).replace(tzinfo=UTC)
    tracked = Position(side=LONG, entry=113.5,
                       plan=make_plan(LONG, 113.5, 0.5, cfg),
                       tp_stage=0, hold_pct=100.0,
                       opened_at=opened_at, tracked=True)
    guide = evaluate(long_d1(), h1, cfg, tracked=tracked)
    assert guide.position.side == LONG
    assert guide.position.tracked is True
    assert guide.signal == "HOLD"
    assert "ignored" not in guide.status

    # Control: without the tracked seed the same old setup is ignored.
    dropped = evaluate(long_d1(), h1, cfg)
    assert dropped.position.side == FLAT
    assert "ignored" in dropped.status


def test_tracked_position_is_replayed_forward_from_its_entry_bar():
    """Only bars after the persisted entry bar are stepped, so the entry is not re-run."""
    cfg = small_cfg(max_position_age_bars=2)
    closes = ramp_then_breakout(jump=1.7) + [113.5] * 6
    h1 = make_bars(closes, start=H1_START)
    opened_at = (H1_START + timedelta(hours=60)).replace(tzinfo=UTC)
    tracked = Position(side=LONG, entry=113.5,
                       plan=make_plan(LONG, 113.5, 0.5, cfg),
                       tp_stage=0, hold_pct=100.0,
                       opened_at=opened_at, tracked=True)
    guide = evaluate(long_d1(), h1, cfg, tracked=tracked)
    # No TP/stop on the flat bars after entry, and the entry bar did not re-open.
    assert guide.position.entry == 113.5
    assert guide.position.tp_stage == 0
    assert guide.position.hold_pct == 100.0
    assert all(event.kind != "OPEN" for event in guide.last_events)


# ---------------------------------------------------------------------------
# M1 / M5 micro-trend conflict warning
# ---------------------------------------------------------------------------
def test_micro_trend_warning_flags_up_micros_against_short_bias():
    m1 = MicroContext("M1", 100.0, 99.0, "UP", 1.0)
    m5 = MicroContext("M5", 100.0, 99.0, "UP", 1.0)
    assert micro_trend_warning(BIAS_SHORT, m1, m5) == (
        "M1/M5 UP vs D1 SHORT ONLY — watch for squeeze near upper band")


def test_micro_trend_warning_flags_down_micros_against_long_bias():
    m1 = MicroContext("M1", 100.0, 101.0, "DOWN", 1.0)
    m5 = MicroContext("M5", 100.0, 101.0, "DOWN", 1.0)
    assert micro_trend_warning(BIAS_LONG, m1, m5) == (
        "M1/M5 DOWN vs D1 LONG ONLY — watch for pullback toward lower band")


def test_micro_trend_warning_names_only_the_conflicting_timeframe():
    up = MicroContext("M1", 100.0, 99.0, "UP", 1.0)
    down = MicroContext("M5", 100.0, 101.0, "DOWN", 1.0)
    assert micro_trend_warning(BIAS_SHORT, up, down) == (
        "M1 UP vs D1 SHORT ONLY — watch for squeeze near upper band")


def test_micro_trend_warning_none_when_aligned_or_unavailable():
    up = MicroContext("M1", 100.0, 99.0, "UP", 1.0)
    down = MicroContext("M5", 100.0, 101.0, "DOWN", 1.0)
    flat = MicroContext("M1", 100.0, 100.0, "FLAT", 1.0)
    assert micro_trend_warning(BIAS_LONG, up, up) is None
    assert micro_trend_warning(BIAS_SHORT, down, down) is None
    assert micro_trend_warning(BIAS_LONG, flat, None) is None
    assert micro_trend_warning(BIAS_WARMUP, up, down) is None
