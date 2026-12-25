"""Tests for the read-only Pre-London / Asian range module.

Synthetic closed-bar fixtures only: no MT5, no network, and nothing here can
place an order. Covers the FORMING -> LOCKED_WAITING transition, closed-bar
(BREAK_UP / BREAK_DOWN) detection with ``start_pos=1``, the exact buy/sell
reference maths, runner states, deduplicated ``lon_*`` alarm keys, and
graceful UNAVAILABLE handling when MT5 returns no bars or the feed is stale.
"""

from __future__ import annotations

import json
import re
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from gold_bot.config import ConfigError, Settings, load_settings
from gold_bot.dashboard import Snapshot, build_snapshot, error_snapshot, next_h1_close
from gold_bot.mt5_feed import MT5Feed, Tick
from gold_bot.signals import BIAS_LONG, BIAS_SHORT, evaluate
from gold_bot.web import read_template
from gold_bot.web_state import build_london_range, build_state

UTC = timezone.utc
DAY = date(2026, 12, 24)
DAY0 = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
LOCK_END = datetime(2026, 12, 24, 7, 0, tzinfo=UTC)     # ASIA_RANGE_END_UTC
BREAK_EPOCH = int(LOCK_END.timestamp())
DATE = "2026-12-24"

BOX_HIGH = 2650.0
BOX_LOW = 2640.0
BOX_SIZE = 10.0   # defaults: TP1/TP2/TP3 at +1.0/+1.5/+2.0 x size

RATE_DTYPE = [("time", "i8"), ("open", "f8"), ("high", "f8"), ("low", "f8"),
              ("close", "f8"), ("tick_volume", "i8"), ("spread", "i4"),
              ("real_volume", "i8")]


# ---------------------------------------------------------------------------
# synthetic closed-bar fixtures
# ---------------------------------------------------------------------------
def rows_to_frame(rows) -> pd.DataFrame:
    """Closed bars from ``(time, high, low, close)`` rows; open = previous close."""
    records = []
    previous = None
    for when, high, low, close in rows:
        records.append({
            "time": pd.Timestamp(when),
            "open": float(previous if previous is not None else close),
            "high": float(high),
            "low": float(low),
            "close": float(close),
            "tick_volume": 1,
        })
        previous = close
    frame = pd.DataFrame(records, columns=["time", "open", "high", "low",
                                           "close", "tick_volume"])
    if not frame.empty:
        frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return frame


def box_rows(count: int = 28) -> list:
    """Closed M15 bars of the 00:00-07:00 window: low on the first bar,
    high on the 28th (06:45), closes flat at 2645 (inside the box)."""
    rows = []
    for index in range(count):
        when = DAY0 + timedelta(minutes=15 * index)
        high = BOX_HIGH if index == 27 else 2647.0
        low = BOX_LOW if index == 0 else 2643.0
        rows.append((when, high, low, 2645.0))
    return rows


def settings(**overrides) -> Settings:
    base = dict(symbol="XAUUSD")
    base.update(overrides)
    return Settings(**base)


def quiet_settings() -> Settings:
    """Short lookbacks so a synthetic flat series produces a real guide."""
    return settings(sma_len=20, d1_bars=60, baseline_len=10, atr_len=10,
                    slope_lookback=5, rsi_len=5, bb_len=10)


def make_snapshot(cfg: Settings, london_bars: pd.DataFrame | None, *,
                  now: datetime, bid: float = 2645.0, ask: float = 2645.04,
                  tick_age: float = 4.0, error: str | None = None,
                  guide=None) -> Snapshot:
    dead = error is not None
    tick = None if dead else Tick(bid=bid, ask=ask,
                                  time_utc=now - timedelta(seconds=tick_age))
    return Snapshot(
        now_utc=now,
        symbol=cfg.symbol,
        tick=tick,
        spread_points=None if dead else (ask - bid) / 0.01,
        guide=guide,
        m1=None,
        m5=None,
        next_h1_close_utc=next_h1_close(now),
        point=0.01,
        digits=2,
        spread_value=None if dead else ask - bid,
        last_tick_age_sec=None if dead else tick_age,
        chart_live=None,
        chart_frame=None,
        london_bars=london_bars,
    )


def state_for(cfg: Settings, london_bars, now: datetime, **kwargs):
    snapshot = make_snapshot(cfg, london_bars, now=now, **kwargs)
    return build_state(snapshot, cfg, now=now)


def london_of(cfg: Settings, london_bars, now: datetime, **kwargs) -> dict:
    return state_for(cfg, london_bars, now, **kwargs)["london_range"]


def ohlc(closes, start, step, spread=0.5) -> pd.DataFrame:
    closes = list(closes)
    opens = [closes[0]] + closes[:-1]
    rows = [(start + index * step, max(o, c) + spread, min(o, c) - spread, c)
            for index, (o, c) in enumerate(zip(opens, closes))]
    return rows_to_frame(rows)


def quiet_guide(cfg: Settings):
    d1 = ohlc([100 + i for i in range(40)], DAY0 - timedelta(days=40),
              timedelta(days=1))
    h1 = ohlc([100 + 0.05 * i for i in range(60)], DAY0 - timedelta(hours=60),
              timedelta(hours=1))
    return evaluate(d1, h1, cfg)


@pytest.fixture()
def cfg() -> Settings:
    return settings()


# ---------------------------------------------------------------------------
# FORMING -> LOCKED_WAITING transition
# ---------------------------------------------------------------------------
def test_forming_then_locked_waiting_transition(cfg):
    forming_now = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)
    forming = london_of(cfg, rows_to_frame(box_rows(24)), forming_now)
    assert forming["status"] == "FORMING"
    assert forming["date_utc"] == DATE
    assert forming["window_utc"] == "00:00-07:00"
    assert forming["window_myt"] == "08:00-15:00 MYT"
    assert forming["range_high"] == 2647.0          # high not printed yet
    assert forming["range_low"] == BOX_LOW
    assert forming["range_size"] == pytest.approx(7.0)
    assert forming["break_bar_epoch"] is None
    assert forming["runner_state"] == "NONE"

    locked_now = LOCK_END + timedelta(minutes=30)
    locked = london_of(cfg, rows_to_frame(box_rows()), locked_now)
    assert locked["status"] == "LOCKED_WAITING"
    assert locked["range_high"] == BOX_HIGH         # the 06:45 bar closed the box
    assert locked["range_low"] == BOX_LOW
    assert locked["range_size"] == pytest.approx(BOX_SIZE)
    assert locked["break_bar_epoch"] is None
    assert locked["note"]

    # Both payloads must be JSON-clean (no NaN) for /api/state.
    json.dumps(state_for(cfg, rows_to_frame(box_rows(24)), forming_now),
               allow_nan=False)
    json.dumps(state_for(cfg, rows_to_frame(box_rows()), locked_now),
               allow_nan=False)


def test_window_display_follows_the_configured_utc_window():
    cfg = settings(asia_range_end_utc="06:00")      # GMT/BST-style shift
    block = london_of(cfg, rows_to_frame(box_rows()), LOCK_END + timedelta(hours=1))
    assert block["window_utc"] == "00:00-06:00"
    assert block["window_myt"] == "08:00-14:00 MYT"


# ---------------------------------------------------------------------------
# BREAK_UP / BREAK_DOWN from closed bars only
# ---------------------------------------------------------------------------
def test_break_up_from_the_first_closed_bar_after_the_window(cfg):
    rows = box_rows() + [(LOCK_END, 2651.0, 2644.0, 2651.0)]
    block = london_of(cfg, rows_to_frame(rows), LOCK_END + timedelta(minutes=20))
    assert block["status"] == "BREAK_UP"
    assert block["break_bar_epoch"] == BREAK_EPOCH
    assert block["range_high"] == BOX_HIGH


def test_break_down_from_the_first_closed_bar_after_the_window(cfg):
    rows = box_rows() + [(LOCK_END, 2641.0, 2639.0, 2639.0)]
    block = london_of(cfg, rows_to_frame(rows), LOCK_END + timedelta(minutes=20))
    assert block["status"] == "BREAK_DOWN"
    assert block["break_bar_epoch"] == BREAK_EPOCH


def test_break_needs_a_close_outside_the_box_not_a_wick(cfg):
    rows = box_rows() + [
        (LOCK_END, 2655.0, 2644.0, 2646.0),                        # wick above, close inside
        (LOCK_END + timedelta(minutes=15), 2648.0, 2638.0, 2647.0),  # wick below, close inside
    ]
    block = london_of(cfg, rows_to_frame(rows), LOCK_END + timedelta(minutes=40))
    assert block["status"] == "LOCKED_WAITING"
    assert block["break_bar_epoch"] is None


def test_live_price_alone_never_breaks_the_box(cfg):
    # No closed bar outside the box: even a live print above range_high keeps
    # the status locked (breaks come from start_pos=1 bars only).
    block = london_of(cfg, rows_to_frame(box_rows()), LOCK_END + timedelta(minutes=30),
                      bid=2655.0, ask=2655.04)
    assert block["status"] == "LOCKED_WAITING"
    assert block["break_bar_epoch"] is None
    assert block["runner_state"] == "NONE"


def test_h1_break_timeframe_follows_the_same_rules():
    cfg = settings(london_break_tf="H1")
    # Seven closed H1 bars inside the window (00:00-06:00 opens); the 06:00
    # bar closes exactly at 07:00 and still belongs to the box by open time.
    rows = [(DAY0 + timedelta(hours=i), 2647.0, 2643.0, 2645.0) for i in range(7)]
    rows[0] = (DAY0, 2647.0, BOX_LOW, 2645.0)
    rows[6] = (DAY0 + timedelta(hours=6), BOX_HIGH, 2643.0, 2645.0)
    # First closed H1 bar opened after the window: 07:00, closes above the box.
    rows.append((LOCK_END, 2652.0, 2644.0, 2651.0))
    block = london_of(cfg, rows_to_frame(rows), LOCK_END + timedelta(minutes=30))
    assert block["status"] == "BREAK_UP"
    assert block["range_high"] == BOX_HIGH
    assert block["range_low"] == BOX_LOW
    assert block["break_bar_epoch"] == BREAK_EPOCH
    assert block["buy_ref"]["tp1"] == BOX_HIGH + BOX_SIZE


def test_the_first_closed_bar_outside_the_box_sets_the_epoch(cfg):
    rows = box_rows() + [
        (LOCK_END, 2648.0, 2644.0, 2646.0),                      # closes inside
        (LOCK_END + timedelta(minutes=15), 2653.0, 2645.0, 2653.0),  # closes above
    ]
    block = london_of(cfg, rows_to_frame(rows), LOCK_END + timedelta(minutes=40))
    assert block["status"] == "BREAK_UP"
    assert block["break_bar_epoch"] == int(
        (LOCK_END + timedelta(minutes=15)).timestamp())


# ---------------------------------------------------------------------------
# exact buy_ref / sell_ref maths
# ---------------------------------------------------------------------------
def test_buy_and_sell_reference_math(cfg):
    block = london_of(cfg, rows_to_frame(box_rows()), LOCK_END + timedelta(minutes=30))
    buy = block["buy_ref"]
    sell = block["sell_ref"]
    assert block["range_size"] == BOX_HIGH - BOX_LOW
    # BUY: trigger at the box top, SL one buffer below the box bottom,
    # BE exactly at the entry price, TPs at 1.0/1.5/2.0 x range size.
    assert buy["entry_trigger"] == BOX_HIGH
    assert buy["sl_ref"] == BOX_LOW - 1.0
    assert buy["be_level"] == BOX_HIGH
    assert buy["tp1"] == BOX_HIGH + 1.0 * BOX_SIZE
    assert buy["tp2"] == BOX_HIGH + 1.5 * BOX_SIZE
    assert buy["tp3"] == BOX_HIGH + 2.0 * BOX_SIZE
    # SELL: the mirror image.
    assert sell["entry_trigger"] == BOX_LOW
    assert sell["sl_ref"] == BOX_HIGH + 1.0
    assert sell["be_level"] == BOX_LOW
    assert sell["tp1"] == BOX_LOW - 1.0 * BOX_SIZE
    assert sell["tp2"] == BOX_LOW - 1.5 * BOX_SIZE
    assert sell["tp3"] == BOX_LOW - 2.0 * BOX_SIZE


def test_sl_ref_moves_with_the_configured_buffer():
    cfg = settings(london_sl_buffer_price=2.5)
    block = london_of(cfg, rows_to_frame(box_rows()), LOCK_END + timedelta(minutes=30))
    assert block["buy_ref"]["sl_ref"] == BOX_LOW - 2.5
    assert block["sell_ref"]["sl_ref"] == BOX_HIGH + 2.5


def test_d1_alignment_matches_the_bias(cfg):
    bars = rows_to_frame(box_rows())
    now = LOCK_END + timedelta(minutes=30)
    long_bias = build_london_range(bars, cfg, now, bias=BIAS_LONG)
    assert long_bias["buy_ref"]["aligns_with_d1"] is True
    assert long_bias["sell_ref"]["aligns_with_d1"] is False
    short_bias = build_london_range(bars, cfg, now, bias=BIAS_SHORT)
    assert short_bias["buy_ref"]["aligns_with_d1"] is False
    assert short_bias["sell_ref"]["aligns_with_d1"] is True
    no_bias = build_london_range(bars, cfg, now, bias="NO BIAS")
    assert no_bias["buy_ref"]["aligns_with_d1"] is False
    assert no_bias["sell_ref"]["aligns_with_d1"] is False


def test_alignment_through_the_state_payload_uses_the_real_d1_bias():
    cfg = quiet_settings()
    guide = quiet_guide(cfg)
    assert guide.bias == BIAS_LONG
    block = london_of(cfg, rows_to_frame(box_rows()),
                      LOCK_END + timedelta(minutes=30), guide=guide)
    assert block["status"] == "LOCKED_WAITING"
    assert block["buy_ref"]["aligns_with_d1"] is True
    assert block["sell_ref"]["aligns_with_d1"] is False


# ---------------------------------------------------------------------------
# runner states
# ---------------------------------------------------------------------------
def runner_state(post_high: float | None, *, post_low: float | None = None,
                 mid: float = 2645.0, hold: bool = True, direction: str = "UP") -> str:
    cfg = settings(london_runner_hold_enabled=hold)
    if direction == "UP":
        break_bar = (LOCK_END, post_high, 2644.0, 2651.0)
    else:
        break_bar = (LOCK_END, 2641.0, post_low, 2639.0)
    rows = box_rows() + [break_bar]
    now = LOCK_END + timedelta(minutes=30)
    block = london_of(cfg, rows_to_frame(rows), now,
                      bid=mid - 0.02, ask=mid + 0.02)
    return block["runner_state"]


def test_runner_states_up_break():
    assert runner_state(2655.0) == "NONE"            # below TP1 (2660)
    assert runner_state(2661.0) == "TP1_HIT"         # closed high through TP1
    assert runner_state(2670.0) == "TP3_HIT"         # exactly at TP3 (2670)
    assert runner_state(2671.0) == "HOLD_PAST_TP3"   # past TP3, hold enabled
    assert runner_state(2671.0, hold=False) == "TP3_HIT"  # hold cues disabled
    assert runner_state(2651.0, mid=2662.0) == "TP1_HIT"  # live mid reaches TP1


def test_runner_states_down_break():
    assert runner_state(None, post_low=2635.0, direction="DOWN") == "NONE"
    assert runner_state(None, post_low=2630.0, direction="DOWN") == "TP1_HIT"
    assert runner_state(None, post_low=2620.0, direction="DOWN") == "TP3_HIT"
    assert runner_state(None, post_low=2619.0, direction="DOWN") == "HOLD_PAST_TP3"
    assert runner_state(None, post_low=2619.0, hold=False,
                        direction="DOWN") == "TP3_HIT"


def test_runner_is_none_before_any_break(cfg):
    block = london_of(cfg, rows_to_frame(box_rows()), LOCK_END + timedelta(minutes=30))
    assert block["status"] == "LOCKED_WAITING"
    assert block["runner_state"] == "NONE"


# ---------------------------------------------------------------------------
# deduplicated alarms
# ---------------------------------------------------------------------------
def lon_items(payload: dict) -> list[dict]:
    return [item for item in payload["alerts"]["items"]
            if item["event_key"].startswith("lon_")]


def test_lon_lock_key_is_stable_across_polls(cfg):
    bars = rows_to_frame(box_rows())
    first = state_for(cfg, bars, LOCK_END + timedelta(minutes=30))
    later = state_for(cfg, bars, LOCK_END + timedelta(minutes=30, seconds=5))
    assert first["alerts"]["items"] == later["alerts"]["items"]  # byte-identical
    keys = [item["event_key"] for item in first["alerts"]["items"]]
    assert len(keys) == len(set(keys))
    items = lon_items(first)
    assert len(items) == 1
    lock = items[0]
    assert lock["event_key"] == f"lon_lock:{DATE}"
    assert lock["severity"] == "INFO" and lock["level"] == "INFO"
    assert lock["message"] == "Asian range locked — review pre-London plan & D1 alignment"
    assert lock["kind"] == "lon_lock"
    assert lock["epoch"] == BREAK_EPOCH      # stamped at the window end


def test_lon_break_tp1_tp3_and_hold_keys(cfg):
    rows = box_rows() + [(LOCK_END, 2671.0, 2644.0, 2651.0)]  # closes up, wick past TP3
    now = LOCK_END + timedelta(minutes=45)
    first = state_for(cfg, rows_to_frame(rows), now)
    later = state_for(cfg, rows_to_frame(rows), now + timedelta(seconds=5))
    assert first["alerts"]["items"] == later["alerts"]["items"]

    keys = [item["event_key"] for item in first["alerts"]["items"]]
    assert len(keys) == len(set(keys))
    by_key = {item["event_key"]: item for item in first["alerts"]["items"]}

    break_item = by_key[f"lon_break:UP:{BREAK_EPOCH}"]
    assert break_item["severity"] == "ACTION" and break_item["level"] == "ACTION"
    assert break_item["message"] == (
        "London range break UP — verify D1 bias, spread & SL (read-only)")

    tp1 = by_key[f"lon_tp1:UP:{DATE}"]
    assert tp1["severity"] == "ACTION"
    assert tp1["message"] == ("TP1 hit — take 50% partial & move SL to ENTRY "
                              "(exact BE) manually on MT5")

    tp3 = by_key[f"lon_tp3:UP:{DATE}"]
    assert tp3["severity"] == "ACTION"
    assert tp3["message"] == ("TP3 hit — close position or leave small runner "
                              "with trailed SL")

    hold = by_key[f"lon_hold:UP:{DATE}"]
    assert hold["severity"] == "INFO"
    assert hold["message"] == ("Runner active past TP3 — hold while trailing "
                               "SL holds (read-only)")

    # The lock reminder is still part of the state while the box is broken.
    assert f"lon_lock:{DATE}" in by_key


def test_lon_tp1_fires_at_tp1_without_tp3_or_hold(cfg):
    rows = box_rows() + [(LOCK_END, 2661.0, 2644.0, 2651.0)]
    items = lon_items(state_for(cfg, rows_to_frame(rows),
                                LOCK_END + timedelta(minutes=30)))
    keys = {item["event_key"] for item in items}
    assert keys == {f"lon_lock:{DATE}", f"lon_break:UP:{BREAK_EPOCH}",
                    f"lon_tp1:UP:{DATE}"}


def test_lon_hold_is_optional_and_down_break_uses_down_keys(cfg):
    rows = box_rows() + [(LOCK_END, 2671.0, 2644.0, 2651.0)]
    no_hold = settings(london_runner_hold_enabled=False)
    items = lon_items(state_for(no_hold, rows_to_frame(rows),
                                LOCK_END + timedelta(minutes=30)))
    keys = {item["event_key"] for item in items}
    assert f"lon_hold:UP:{DATE}" not in keys
    assert f"lon_tp3:UP:{DATE}" in keys

    down_rows = box_rows() + [(LOCK_END, 2641.0, 2619.0, 2639.0)]
    down = lon_items(state_for(cfg, rows_to_frame(down_rows),
                               LOCK_END + timedelta(minutes=30)))
    down_keys = {item["event_key"] for item in down}
    assert f"lon_break:DOWN:{BREAK_EPOCH}" in down_keys
    assert f"lon_tp1:DOWN:{DATE}" in down_keys
    assert f"lon_tp3:DOWN:{DATE}" in down_keys
    assert f"lon_hold:DOWN:{DATE}" in down_keys


def test_no_london_alerts_while_forming_or_unavailable(cfg):
    forming = lon_items(state_for(cfg, rows_to_frame(box_rows(24)),
                                  datetime(2026, 12, 24, 6, 0, tzinfo=UTC)))
    assert forming == []
    unavailable = lon_items(state_for(cfg, None, LOCK_END + timedelta(hours=1)))
    assert unavailable == []
    stale = lon_items(state_for(cfg, rows_to_frame(box_rows()),
                                LOCK_END + timedelta(minutes=30), tick_age=120.0))
    assert stale == []


# ---------------------------------------------------------------------------
# UNAVAILABLE: no bars, stale feed, dead feed, disabled module
# ---------------------------------------------------------------------------
def test_unavailable_when_mt5_returns_no_bars(cfg):
    now = LOCK_END + timedelta(hours=1)
    for bars in (None, rows_to_frame([])):
        block = london_of(cfg, bars, now)
        assert block["status"] == "UNAVAILABLE"
        assert block["date_utc"] == DATE
        assert block["range_high"] is None
        assert block["range_size"] is None
        assert block["buy_ref"] is None and block["sell_ref"] is None
        assert block["break_bar_epoch"] is None
        assert block["runner_state"] == "NONE"
        assert block["note"]
        json.dumps(state_for(cfg, bars, now), allow_nan=False)


def test_unavailable_when_the_feed_is_stale_or_dead(cfg):
    now = LOCK_END + timedelta(minutes=30)
    bars = rows_to_frame(box_rows())
    stale = london_of(cfg, bars, now, tick_age=120.0)   # limit is 60 s
    assert stale["status"] == "UNAVAILABLE"

    dead = build_state(error_snapshot(cfg, "MT5 initialize() failed"), cfg, now=now)
    assert dead["ok"] is False
    assert dead["london_range"]["status"] == "UNAVAILABLE"
    json.dumps(dead, allow_nan=False)


def test_unavailable_when_there_are_no_bars_for_this_utc_day(cfg):
    old = rows_to_frame([(DAY0 - timedelta(days=1), 2650.0, 2640.0, 2645.0)])
    block = london_of(cfg, old, LOCK_END + timedelta(minutes=30))
    assert block["status"] == "UNAVAILABLE"
    assert "UTC day" in block["note"]


def test_disabled_module_reports_unavailable():
    cfg = settings(london_range_enabled=False)
    block = london_of(cfg, rows_to_frame(box_rows()), LOCK_END + timedelta(minutes=30))
    assert block["enabled"] is False
    assert block["status"] == "UNAVAILABLE"
    assert block["buy_ref"] is None


# ---------------------------------------------------------------------------
# chart overlay lines (locked box only)
# ---------------------------------------------------------------------------
def test_chart_price_lines_show_the_locked_box_only():
    cfg = quiet_settings()
    guide = quiet_guide(cfg)
    now = LOCK_END + timedelta(minutes=30)

    locked = state_for(cfg, rows_to_frame(box_rows()), now, guide=guide)
    lines = {line["id"]: line for line in locked["chart"]["price_lines"]}
    assert lines["lon_high"]["price"] == BOX_HIGH
    assert lines["lon_low"]["price"] == BOX_LOW
    assert lines["lon_high"]["lineStyle"] == "dashed"
    assert lines["lon_low"]["lineStyle"] == "dashed"
    assert lines["lon_high"]["dim"] is True
    json.dumps(locked, allow_nan=False)

    forming = state_for(cfg, rows_to_frame(box_rows(24)),
                        datetime(2026, 12, 24, 6, 0, tzinfo=UTC), guide=guide)
    assert not any(line["id"].startswith("lon_")
                   for line in forming["chart"]["price_lines"])

    broken = state_for(cfg, rows_to_frame(box_rows() + [
        (LOCK_END, 2651.0, 2644.0, 2651.0)]), now, guide=guide)
    assert any(line["id"] == "lon_high"
               for line in broken["chart"]["price_lines"])


# ---------------------------------------------------------------------------
# MT5 fetch path: closed bars only (start_pos=1), current UTC day
# ---------------------------------------------------------------------------
def m15_module(calls: list):
    """Minimal read-only fake MT5 exposing TIMEFRAME_M15 as well."""

    def copy_rates_from_pos(symbol, tf, start_pos, count):
        calls.append((symbol, tf, start_pos, count))
        rates = np.zeros(4, dtype=RATE_DTYPE)
        base = int(DAY0.timestamp()) + 2 * 3600          # broker clock is UTC+2
        for i in range(4):
            rates[i] = (base + i * 900, 2645.0, 2647.0, 2643.0, 2645.0, 1, 0, 0)
        return rates

    return types.SimpleNamespace(
        TIMEFRAME_D1=1440, TIMEFRAME_H1=60, TIMEFRAME_M15=15,
        TIMEFRAME_M5=5, TIMEFRAME_M1=1,
        initialize=lambda **kwargs: True,
        shutdown=lambda: None,
        last_error=lambda: (1, "fake"),
        symbol_select=lambda symbol, enable: True,
        symbol_info_tick=lambda symbol: types.SimpleNamespace(
            bid=2645.0, ask=2645.04,
            time=int(datetime(2026, 12, 24, 6, 0, tzinfo=UTC).timestamp()) + 2 * 3600),
        symbol_info=lambda symbol: types.SimpleNamespace(point=0.01, digits=2),
        copy_rates_from_pos=copy_rates_from_pos,
    )


def test_london_bars_are_pulled_with_start_pos_one_for_the_utc_day():
    cfg = settings(server_utc_offset_hours=2)
    calls: list = []
    feed = MT5Feed(cfg, module=m15_module(calls))
    feed.connect()
    snap = build_snapshot(feed, cfg,
                          now_utc=datetime(2026, 12, 24, 6, 0, tzinfo=UTC))
    assert snap.london_bars is not None and not snap.london_bars.empty
    m15_calls = [c for c in calls if c[1] == 15]
    assert m15_calls, "the configured break timeframe must be read from MT5"
    assert all(c[2] == 1 for c in m15_calls)      # closed bars only
    # 00:00 -> 06:00 is 24 M15 bars, plus a small margin.
    assert m15_calls[0][3] == 30
    # The signal path is untouched: H1 closed bars still use start_pos=1 too.
    h1_closed = [c for c in calls if c[1] == 60 and c[2] == 1]
    assert h1_closed


def test_london_fetch_is_skipped_when_the_module_is_disabled():
    cfg = settings(server_utc_offset_hours=2, london_range_enabled=False)
    calls: list = []
    feed = MT5Feed(cfg, module=m15_module(calls))
    feed.connect()
    snap = build_snapshot(feed, cfg,
                          now_utc=datetime(2026, 12, 24, 6, 0, tzinfo=UTC))
    assert snap.london_bars is None
    assert not any(c[1] == 15 for c in calls)


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
def test_config_defaults_match_the_spec():
    cfg = settings()
    assert cfg.london_range_enabled is True
    assert cfg.asia_range_start_utc == "00:00"
    assert cfg.asia_range_end_utc == "07:00"
    assert cfg.london_break_tf == "M15"
    assert cfg.london_sl_buffer_price == 1.0
    assert cfg.london_tp_multiples == (1.0, 1.5, 2.0)
    assert cfg.london_runner_hold_enabled is True
    cfg.validate()


def test_config_reads_the_environment():
    cfg = load_settings(
        env={
            "GOLD_MT5_SYMBOL": "XAUUSD",
            "GOLD_LONDON_RANGE_ENABLED": "0",
            "GOLD_ASIA_RANGE_START_UTC": "01:00",
            "GOLD_ASIA_RANGE_END_UTC": "06:00",
            "GOLD_LONDON_BREAK_TF": "h1",
            "GOLD_LONDON_SL_BUFFER_PRICE": "2.5",
            "GOLD_LONDON_TP_MULTIPLES": "1,2,3",
            "GOLD_LONDON_RUNNER_HOLD_ENABLED": "false",
        },
        dotenv_path=Path("does-not-exist.env"),
    )
    assert cfg.london_range_enabled is False
    assert cfg.asia_range_start_utc == "01:00"
    assert cfg.asia_range_end_utc == "06:00"
    assert cfg.london_break_tf == "H1"
    assert cfg.london_sl_buffer_price == 2.5
    assert cfg.london_tp_multiples == (1.0, 2.0, 3.0)
    assert cfg.london_runner_hold_enabled is False


def test_config_rejects_invalid_london_values():
    with pytest.raises(ConfigError, match="LONDON_BREAK_TF"):
        settings(london_break_tf="M5").validate()
    with pytest.raises(ConfigError, match="HH:MM"):
        settings(asia_range_end_utc="7am").validate()
    with pytest.raises(ConfigError, match="before"):
        settings(asia_range_start_utc="08:00", asia_range_end_utc="07:00").validate()
    with pytest.raises(ConfigError, match="TP_MULTIPLES"):
        settings(london_tp_multiples=(1.0, 2.0)).validate()
    with pytest.raises(ConfigError, match="TP_MULTIPLES"):
        settings(london_tp_multiples=(3.0, 2.0, 1.0)).validate()
    with pytest.raises(ConfigError, match="TP_MULTIPLES"):
        settings(london_tp_multiples=(1.0, 1.0, 2.0)).validate()
    with pytest.raises(ConfigError, match="BUFFER"):
        settings(london_sl_buffer_price=-1.0).validate()


# ---------------------------------------------------------------------------
# frontend card: read-only, no order controls
# ---------------------------------------------------------------------------
def test_template_carries_the_read_only_london_card():
    page = read_template()
    assert "Pre-London / Asian Range" in page
    for element_id in ("london-card", "london-status", "london-runner",
                       "london-window", "london-metrics", "london-refs"):
        assert f'id="{element_id}"' in page, element_id
    card = re.search(r'<section class="card" id="london-card">.*?</section>',
                     page, re.S)
    assert card, "the London card must be in the page"
    assert "<button" not in card.group(0)      # no order / execution controls
    assert "BUY NOW" not in page.upper()
    assert "renderLondon(s)" in page           # wired into the poll render
