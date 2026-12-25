"""Tests for the read-only browser dashboard.

Covers the ``/api/state`` payload, the entry-window traffic light, session and
news-window labels, and the HTTP routes. Synthetic OHLC data only: no MT5, no
network, and nothing here can place an order.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pandas as pd
import pytest

from gold_bot import news_windows, timing, web_state
from gold_bot.config import ConfigError, Settings
from gold_bot.dashboard import Snapshot, error_snapshot, next_h1_close
from gold_bot.mt5_feed import Tick
from gold_bot.news_windows import NewsEvent, NewsSchedule
from gold_bot.signals import LONG, Event, evaluate, micro_context
from gold_bot.web import (
    CHART_ASSET,
    CHART_ROUTE,
    CONTENT_SECURITY_POLICY,
    TEMPLATE_PATH,
    make_handler,
    read_template,
)
from gold_bot.web_state import build_state

UTC = timezone.utc
START = datetime(2026, 1, 1, tzinfo=UTC)
H1_START = START + timedelta(days=41)
NOW = datetime(2026, 12, 24, 12, 0, 30, tzinfo=UTC)  # a Thursday, 30s after an H1 close


# ---------------------------------------------------------------------------
# synthetic data helpers
# ---------------------------------------------------------------------------
def bars(closes, start=START, step=timedelta(hours=1), spread=0.5) -> pd.DataFrame:
    """OHLC bars from closes: open is the previous close, high/low add ``spread``."""
    closes = list(closes)
    opens = [closes[0]] + closes[:-1]
    rows = []
    for index, (open_price, close) in enumerate(zip(opens, closes)):
        rows.append({
            "time": pd.Timestamp(start + index * step),
            "open": float(open_price),
            "high": float(max(open_price, close) + spread),
            "low": float(min(open_price, close) - spread),
            "close": float(close),
            "tick_volume": 1,
        })
    frame = pd.DataFrame(rows)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return frame


def settings(**overrides) -> Settings:
    """Short lookbacks so the synthetic series warm up quickly."""
    base = dict(symbol="XAUUSD", sma_len=20, d1_bars=60, baseline_len=10, atr_len=10,
                slope_lookback=5, rsi_len=5, bb_len=10)
    base.update(overrides)
    return Settings(**base)


def long_d1() -> pd.DataFrame:
    return bars([100 + i for i in range(40)], step=timedelta(days=1))


def breakout_h1() -> pd.DataFrame:
    """Slow drift inside the band, then one bar that closes well above it."""
    closes = [100 + 0.2 * i for i in range(60)]
    closes.append(closes[-1] + 1.7)
    return bars(closes, start=H1_START)


def quiet_h1() -> pd.DataFrame:
    """A drift that never clears the band, so the guide stays FLAT."""
    return bars([100 + 0.05 * i for i in range(60)], start=H1_START)


def make_snapshot(cfg: Settings, h1: pd.DataFrame, *, now: datetime = NOW,
                  bid: float = 113.40, ask: float = 113.44, tick_age: float = 4.0,
                  live: pd.DataFrame | None = None) -> Snapshot:
    """Snapshot around the synthetic H1 frame, with a 4-point spread."""
    guide = evaluate(long_d1(), h1, cfg)
    tick = Tick(bid=bid, ask=ask, time_utc=now - timedelta(seconds=tick_age))
    return Snapshot(
        now_utc=now,
        symbol=cfg.symbol,
        tick=tick,
        spread_points=(ask - bid) / 0.01,
        guide=guide,
        m1=micro_context(h1.tail(20), "M1", cfg),
        m5=micro_context(h1.tail(20), "M5", cfg),
        next_h1_close_utc=next_h1_close(now),
        point=0.01,
        digits=2,
        spread_value=ask - bid,
        last_tick_age_sec=tick_age,
        chart_frame=h1,
        chart_live=live,
    )


def live_bar(index: int, close: float = 114.10) -> pd.DataFrame:
    """One forming H1 bar after the closed frame (``index`` bars after H1_START)."""
    frame = bars([close], start=H1_START + timedelta(hours=index), spread=0.4)
    return frame


@pytest.fixture()
def cfg() -> Settings:
    return settings()


@pytest.fixture()
def active_snapshot(cfg: Settings) -> Snapshot:
    snapshot = make_snapshot(cfg, breakout_h1(), live=live_bar(61))
    assert snapshot.guide is not None and snapshot.guide.plan is not None
    return snapshot


# ---------------------------------------------------------------------------
# /api/state payload
# ---------------------------------------------------------------------------
def test_state_has_every_required_section(cfg, active_snapshot):
    state = build_state(active_snapshot, cfg)
    for key in ("ok", "error", "price", "spread", "feed", "clock", "session", "news",
                "window", "action", "style_line", "macro", "plan", "chart", "micro",
                "footer"):
        assert key in state, key
    # The page must never receive NaN or infinity.
    json.dumps(state, allow_nan=False)
    assert state["ok"] is True
    assert state["price"]["text"] == "113.42"        # mid of 113.40 / 113.44
    assert state["price"]["bid_text"] == "113.40"
    assert state["price"]["ask_text"] == "113.44"
    assert state["spread"]["text"] == "4 pts / $0.04"
    assert state["spread"]["over_limit"] is False
    assert state["spread"]["tone"] == "slate"
    assert state["footer"]["disclaimer"] == web_state.DISCLAIMER
    assert "H1 close" in state["style_line"]


def test_header_clock_and_feed_age(cfg, active_snapshot):
    state = build_state(active_snapshot, cfg)
    clock = state["clock"]
    assert clock["now_myt"] == "2026-12-24 20:00:30"      # UTC+8
    assert clock["next_h1_close_myt"] == "21:00"
    assert clock["seconds_to_close"] == pytest.approx(3570.0)
    assert clock["seconds_since_close"] == pytest.approx(30.0)
    assert clock["countdown"] == "59m 30s"
    assert 2.0 <= clock["refresh_seconds"] <= 5.0
    assert state["feed"]["state"] == "live"
    assert state["feed"]["label"] == "LIVE"


def test_feed_turns_stale_after_the_limit(cfg):
    snapshot = make_snapshot(cfg, breakout_h1(), tick_age=120.0)
    state = build_state(snapshot, cfg)
    assert state["feed"]["state"] == "stale"
    assert state["feed"]["label"] == "STALE"
    assert state["window"]["key"] == "AVOID"
    assert any("stale" in reason for reason in state["window"]["reasons"])


def test_spread_over_the_limit_is_red_and_avoids():
    tight = settings(max_spread_points=40.0)
    snapshot = make_snapshot(tight, breakout_h1(), bid=3646.41, ask=3646.92)  # 51 pts
    state = build_state(snapshot, tight)
    assert state["spread"]["points"] == pytest.approx(51.0)
    assert state["spread"]["text"] == "51 pts / $0.51"
    assert state["spread"]["over_limit"] is True
    assert state["spread"]["tone"] == "red"
    assert state["window"]["key"] == "AVOID"
    assert "high spread 51 pts" in state["window"]["title"]
    assert state["window"]["reasons"] == ["high spread 51 pts"]


def test_spread_tone_is_amber_near_the_limit(cfg):
    near = settings(max_spread_points=60.0)
    snapshot = make_snapshot(near, breakout_h1(), bid=3646.41, ask=3646.92)  # 51 of 60
    state = build_state(snapshot, near)
    assert state["spread"]["over_limit"] is False
    assert state["spread"]["tone"] == "amber"
    assert state["window"]["key"] != "AVOID"


def test_poll_interval_is_clamped_to_two_five_seconds(cfg):
    slow = settings(poll_seconds=30.0)
    assert build_state(make_snapshot(slow, breakout_h1()), slow)["clock"]["refresh_seconds"] == 5.0
    fast = settings(poll_seconds=0.5)
    assert build_state(make_snapshot(fast, breakout_h1()), fast)["clock"]["refresh_seconds"] == 2.0


def test_active_plan_action_line_matches_the_spec(cfg, active_snapshot):
    state = build_state(active_snapshot, cfg)
    plan = state["plan"]
    assert plan["active"] is True
    assert plan["side"] == "LONG"
    assert plan["hold_pct"] == 100.0
    assert [step["label"] for step in plan["hold_steps"]] == ["100%", "75%", "56%", "42%", "0%"]
    assert plan["hold_steps"][0]["state"] == "current"
    assert len(plan["levels"]) == 4              # E1, E2, E3, invalidation
    assert len(plan["tps"]) == 3
    text = state["action"]["text"]
    assert text.startswith("HOLD 100% (No TP hit yet) · Next TP1: ")
    assert " away) · SL: " in text
    assert state["action"]["position"] == "LONG"


def test_after_tp1_the_labels_show_hit_and_remaining_hold(cfg, active_snapshot):
    guide = active_snapshot.guide
    assert guide is not None and guide.position.plan is not None
    position = replace(guide.position, tp_stage=1, hold_pct=75.0)
    guide = replace(guide, position=position, plan=position.plan, signal="HOLD")
    state = build_state(replace(active_snapshot, guide=guide), cfg)

    titles = {line["id"]: line["title"] for line in state["chart"]["price_lines"]}
    assert titles["e1"] == "E1 · 50%"
    assert titles["e2"] == "E2 · 25%"
    assert titles["sl"] == "SL / Invalidation"
    assert titles["tp1"] == "TP1 [HIT]"
    assert titles["tp2"] == "TP2 · Close 25% (Keep 56%)"
    assert "HOLD 75% (TP1 Hit)" in state["action"]["text"]
    assert any(step["state"] == "current" and step["label"] == "75%"
               for step in state["plan"]["hold_steps"])
    assert state["plan"]["tps"][0]["hit"] is True
    assert state["plan"]["tps"][0]["keep_after"] == 75.0


def test_flat_guide_has_no_plan_no_price_lines(cfg):
    snapshot = make_snapshot(cfg, quiet_h1())
    assert snapshot.guide is not None and snapshot.guide.position.is_open is False
    state = build_state(snapshot, cfg)
    assert state["plan"]["active"] is False
    assert state["plan"]["side"] == "FLAT"
    assert state["plan"]["levels"] == []
    assert state["plan"]["tps"] == []
    assert state["plan"]["empty_text"] == "No active plan — wait for H1 close"
    assert state["chart"]["price_lines"] == []
    assert state["action"]["text"] == "NO ACTIVE PLAN — Wait for H1 close"


# ---------------------------------------------------------------------------
# chart payload
# ---------------------------------------------------------------------------
def test_chart_draws_closed_bars_plus_the_live_candle(cfg, active_snapshot):
    state = build_state(active_snapshot, cfg)
    chart = state["chart"]
    frame = active_snapshot.guide.frame
    assert chart["count"] <= 120
    assert chart["count"] == min(cfg.chart_bars, len(frame))
    # candles are the closed bars, in order, oldest first
    assert chart["candles"][-1]["time"] == int(pd.Timestamp(frame["time"].iloc[-1]).timestamp())
    assert [candle["time"] for candle in chart["candles"]] == sorted(
        candle["time"] for candle in chart["candles"])
    # the forming candle is separate from the closed bars
    assert chart["live"] is not None
    assert chart["live"]["time"] > chart["candles"][-1]["time"]
    assert chart["live"]["close"] == pytest.approx(114.10)


def test_chart_has_aligned_band_overlays(cfg, active_snapshot):
    chart = build_state(active_snapshot, cfg)["chart"]
    candle_times = {candle["time"] for candle in chart["candles"]}
    for name in ("baseline", "upper", "lower"):
        series = chart["overlays"][name]
        assert series, name
        assert all(point["time"] in candle_times for point in series)
        assert all(isinstance(point["value"], float) for point in series)


def test_markers_are_built_from_closed_bars_and_sorted(cfg, active_snapshot):
    chart = build_state(active_snapshot, cfg)["chart"]
    candle_times = {candle["time"] for candle in chart["candles"]}
    markers = chart["markers"]
    assert markers, "the breakout bar should produce a BUY marker"
    assert [marker["time"] for marker in markers] == sorted(marker["time"] for marker in markers)
    assert all(marker["time"] in candle_times for marker in markers)
    assert all(marker["time"] != chart["live"]["time"] for marker in markers)


# ---------------------------------------------------------------------------
# chart timeframe (display only — the signal stays on H1)
# ---------------------------------------------------------------------------
def m5_bars(h1: pd.DataFrame) -> pd.DataFrame:
    """A contiguous M5 frame covering the same span as the H1 frame.

    Twelve M5 bars per H1 hour, each five minutes apart, so the result is a
    genuine M5 series rather than five bars compressed into 25 minutes.
    """
    h1 = h1.sort_values("time").reset_index(drop=True)
    first = pd.Timestamp(h1["time"].iloc[0])
    last = pd.Timestamp(h1["time"].iloc[-1])
    closes = h1.set_index("time")["close"]

    rows = []
    count = int((last - first).total_seconds() // 300) + 12
    for i in range(count):
        stamp = first + timedelta(minutes=5 * i)
        # Take the H1 close in force at this moment and drift inside it.
        hour = stamp.floor("h")
        base = float(closes.get(hour, closes.iloc[-1]))
        o = base + 0.01 * (i % 12)
        c = o + 0.005
        rows.append({
            "time": stamp,
            "open": o,
            "high": max(o, c) + 0.1,
            "low": min(o, c) - 0.1,
            "close": c,
            "tick_volume": 1,
        })
    frame = pd.DataFrame(rows)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return frame


def test_chart_tf_defaults_to_h1_and_is_reported(cfg, active_snapshot):
    assert cfg.chart_tf == "H1"
    chart = build_state(active_snapshot, cfg)["chart"]
    assert chart["tf"] == "H1"


def test_chart_can_draw_a_faster_timeframe_with_h1_band_forward_filled():
    cfg = settings(chart_tf="M5", chart_bars=200)
    h1 = breakout_h1()
    snapshot = make_snapshot(cfg, h1)
    m5 = m5_bars(h1)
    snapshot = replace(snapshot, chart_frame=m5, chart_live=None)
    chart = build_state(snapshot, cfg)["chart"]
    assert chart["tf"] == "M5"
    # five M5 candles per H1 bar
    assert chart["count"] == min(cfg.chart_bars, len(m5))
    assert chart["count"] > len(h1)
    # the H1 signal band is forward-filled onto the faster candles
    candle_times = {candle["time"] for candle in chart["candles"]}
    for name in ("baseline", "upper", "lower"):
        series = chart["overlays"][name]
        assert series, name
        assert all(point["time"] in candle_times for point in series)


def test_chart_tf_does_not_change_the_h1_signal(cfg):
    h1 = breakout_h1()
    default = build_state(make_snapshot(cfg, h1), cfg)
    faster_cfg = settings(chart_tf="M5", chart_bars=200)
    faster = build_state(make_snapshot(faster_cfg, h1), faster_cfg)
    # The whole signal path is identical — only the displayed timeframe moves.
    assert faster["macro"]["signal"] == default["macro"]["signal"] == "BUY"
    assert faster["macro"]["bias"] == default["macro"]["bias"]
    assert faster["macro"]["band"] == default["macro"]["band"]
    assert faster["window"]["key"] == default["window"]["key"]
    assert faster["action"]["text"] == default["action"]["text"]
    assert faster["plan"]["side"] == default["plan"]["side"]
    assert faster["plan"]["levels"] == default["plan"]["levels"]
    assert faster["chart"]["tf"] == "M5"
    assert default["chart"]["tf"] == "H1"


def test_chart_tf_must_be_a_supported_timeframe():
    with pytest.raises(ConfigError):
        settings(chart_tf="H4").validate()
    for tf in ("D1", "H1", "M15", "M5", "M1"):
        assert settings(chart_tf=tf).chart_tf == tf
        settings(chart_tf=tf).validate()


def test_m5_chart_draws_five_minute_candles_with_a_forming_m5_candle():
    """The forming candle must step by the chart timeframe, not by one hour."""
    cfg = settings(chart_tf="M5", chart_bars=60)
    h1 = breakout_h1()
    guide = evaluate(long_d1(), h1, cfg)
    closed = m5_bars(h1).tail(60).reset_index(drop=True)
    last_closed = pd.Timestamp(closed["time"].iloc[-1])
    forming = bars([114.20], start=last_closed + timedelta(minutes=5), spread=0.4)
    snapshot = Snapshot(
        now_utc=NOW, symbol=cfg.symbol,
        tick=Tick(bid=113.40, ask=113.44, time_utc=NOW - timedelta(seconds=4)),
        spread_points=4.0, guide=guide, m1=None, m5=None,
        next_h1_close_utc=next_h1_close(NOW), point=0.01, digits=2,
        spread_value=0.04, last_tick_age_sec=4.0,
        chart_frame=closed, chart_live=forming)
    chart = build_state(snapshot, cfg)["chart"]
    assert chart["tf"] == "M5"
    assert chart["count"] == 60
    # every candle is five minutes after the previous one
    assert all(chart["candles"][i + 1]["time"] - chart["candles"][i]["time"] == 300
               for i in range(len(chart["candles"]) - 1))
    # the forming candle sits one M5 slot after the last closed M5 bar
    assert chart["live"] is not None
    assert chart["live"]["time"] - chart["candles"][-1]["time"] == 300
    assert all(chart["overlays"][name] for name in ("baseline", "upper", "lower"))


def test_every_other_section_is_identical_whatever_the_chart_timeframe(cfg):
    """GOLD_CHART_TF moves the candles only — nothing else may change."""
    h1 = breakout_h1()
    base = build_state(make_snapshot(cfg, h1), cfg)
    for tf in ("D1", "H1", "M15", "M5", "M1"):
        other_cfg = settings(chart_tf=tf, chart_bars=200)
        other = build_state(make_snapshot(other_cfg, h1), other_cfg)
        assert other["chart"]["tf"] == tf
        for key in base:
            if key == "chart":
                continue
            assert other[key] == base[key], f"{key} changed for chart_tf={tf}"


def test_default_h1_chart_payload_is_unchanged(cfg, active_snapshot):
    """Default config must behave exactly as before: H1 candles, H1 band."""
    chart = build_state(active_snapshot, cfg)["chart"]
    frame = active_snapshot.guide.frame
    assert chart["tf"] == "H1"
    assert chart["count"] == min(cfg.chart_bars, len(frame))
    # candles are the H1 bars themselves, in order
    assert [candle["close"] for candle in chart["candles"]] == [
        pytest.approx(float(v)) for v in frame["close"].tail(cfg.chart_bars)]
    # and the band is the H1 band, not a resampled one
    for name in ("baseline", "upper", "lower"):
        expected = [pytest.approx(float(v))
                    for v in frame[name].tail(cfg.chart_bars) if not pd.isna(v)]
        assert [point["value"] for point in chart["overlays"][name]] == expected


def test_chart_span_reports_the_history_on_screen(cfg, active_snapshot):
    """GOLD_CHART_BARS counts candles, so a faster chart shows less history."""
    h1 = breakout_h1()
    default = build_state(make_snapshot(cfg, h1), cfg)["chart"]
    assert default["span"]                       # H1 chart reports a span
    assert web_state._chart_span([0, 60]) == "1m"
    assert web_state._chart_span([0, 300 * 119]) == "9h 55m"
    assert web_state._chart_span([0, 3600 * 119]) == "4d 23h"
    assert web_state._chart_span([0, 300]) == "5m"
    assert web_state._chart_span([0]) is None
    assert web_state._chart_span([]) is None
    # the span is shorter on a faster timeframe for the same candle count
    m5_cfg = settings(chart_tf="M5", chart_bars=60)
    snapshot = replace(make_snapshot(m5_cfg, h1), chart_frame=m5_bars(h1).tail(60))
    m5_span = build_state(snapshot, m5_cfg)["chart"]["span"]
    assert m5_span is not None and m5_span != default["span"]


def test_chart_tf_is_read_from_the_environment():
    from gold_bot.config import load_settings

    cfg = load_settings(
        env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_CHART_TF": "m5"},
        dotenv_path=Path("/nonexistent/.env"))
    assert cfg.chart_tf == "M5"
    with pytest.raises(ConfigError):
        load_settings(env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_CHART_TF": "H4"},
                      dotenv_path=Path("/nonexistent/.env"))


def test_chart_tf_tolerates_hand_edited_env_values():
    """Quotes, a trailing comma or a trailing comment still mean M5."""
    from gold_bot.config import load_settings

    for raw in ("M5", "m5", " M5 ", "M5,", '"M5"', "M5 # scalping view"):
        cfg = load_settings(
            env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_CHART_TF": raw},
            dotenv_path=Path("/nonexistent/.env"))
        assert cfg.chart_tf == "M5", raw


def test_buy_marker_is_labelled_and_coloured(cfg, active_snapshot):
    chart = build_state(active_snapshot, cfg)["chart"]
    markers = chart["markers"]
    assert markers, "the breakout bar should produce a BUY marker"
    buy = markers[-1]
    assert buy["text"] == "BUY"
    assert buy["shape"] == "arrowUp"
    assert buy["color"] == "#2dd4bf"


def test_tp_sl_and_exit_markers(cfg, active_snapshot):
    guide = active_snapshot.guide
    assert guide is not None and guide.frame is not None
    times = [pd.Timestamp(value).to_pydatetime()
             for value in guide.frame["time"].tail(6)]
    events = [
        Event(times[0], "OPEN", "BUY at 113.10", LONG),
        Event(times[2], "TP1", "hit 114.60, trim 25%, hold 75%", LONG),
        Event(times[3], "TP2", "hit 115.10, trim 25%, hold 56%", LONG),
        Event(times[4], "ALERT", "overheat reversion: consider extra trim", LONG),
        Event(times[5], "EXIT", "stop hit at 111.20", LONG),
    ]
    guide = replace(guide, events=events)
    state = build_state(replace(active_snapshot, guide=guide), cfg)
    markers = state["chart"]["markers"]
    by_text = {marker["text"]: marker for marker in markers}
    assert by_text["BUY"]["color"] == "#2dd4bf"
    assert by_text["TP1"]["color"] == "#f5c542"
    assert by_text["TP2"]["color"] == "#f5c542"
    assert by_text["TRIM"]["color"] == "#f5c542"
    assert by_text["SL"]["color"] == "#ef4444"
    assert by_text["SL"]["shape"] == "square"
    assert by_text["SL"]["position"] == "belowBar"     # a long stop sits under the bar
    assert [marker["time"] for marker in markers] == sorted(marker["time"] for marker in markers)


def test_marker_snaps_to_the_covering_candle_on_a_daily_chart(cfg):
    """On a D1 chart an intra-day H1 event lands on its day candle.

    The breakout bar opens mid-day (H1_START + 60h), which is not itself a
    D1 candle time; exact-match markers used to vanish on this timeframe.
    """
    daily_cfg = settings(chart_tf="D1")
    snapshot = make_snapshot(daily_cfg, breakout_h1())
    daily = bars([110.0, 111.0, 112.0, 113.0, 114.0, 115.0],
                 start=H1_START - timedelta(days=2), step=timedelta(days=1))
    snapshot = replace(snapshot, chart_frame=daily, chart_live=None)
    chart = build_state(snapshot, daily_cfg)["chart"]
    assert chart["tf"] == "D1"
    buy = [marker for marker in chart["markers"] if marker["text"] == "BUY"]
    assert buy, "the breakout marker should snap to its covering D1 candle"
    covering_day = H1_START + timedelta(days=2)  # the BUY bar is at +60h on this day
    assert buy[0]["time"] == int(pd.Timestamp(covering_day).timestamp())


def test_flip_exit_marker_is_not_labelled_sl(cfg, active_snapshot):
    guide = active_snapshot.guide
    times = [pd.Timestamp(value).to_pydatetime() for value in guide.frame["time"].tail(2)]
    guide = replace(guide, events=[Event(times[0], "EXIT", "opposite confirmed signal", LONG)])
    markers = build_state(replace(active_snapshot, guide=guide), cfg)["chart"]["markers"]
    assert markers[0]["text"] == "EXIT"
    assert markers[0]["color"] == "#94a3b8"


# ---------------------------------------------------------------------------
# cards
# ---------------------------------------------------------------------------
def test_macro_card_reports_bias_signal_and_band(cfg, active_snapshot):
    macro = build_state(active_snapshot, cfg)["macro"]
    assert macro["bias"] == "LONG ONLY"
    assert macro["bias_tone"] == "green"
    assert macro["signal"] in ("BUY", "HOLD")
    band = macro["band"]
    assert band["lower"] < band["baseline"] < band["upper"]
    assert 0.0 <= band["position"] <= 1.0
    assert band["zone"] in ("inside", "above", "below")
    assert [metric["label"] for metric in macro["metrics"]] == ["Close", "Baseline", "ATR", "RSI"]


def test_micro_card_and_counter_trend_warning(cfg):
    snapshot = make_snapshot(cfg, quiet_h1())
    # M1/M5 rising while the guide is LONG-bias: no warning. Flip the bias by hand.
    guide = snapshot.guide
    guide_down = replace(guide, bias="SHORT ONLY")
    state = build_state(replace(snapshot, guide=guide_down), cfg)
    assert [row["tf"] for row in state["micro"]["rows"]] == ["M1", "M5"]
    assert state["micro"]["warning"] is not None
    assert "SHORT ONLY" in state["micro"]["warning"]


def test_market_open_reminder_shows_in_footer_only_while_open(cfg):
    """The CHANGELOG reminder appears while the market is open, then goes."""
    # NOW is Thursday midday UTC: market open.
    open_lines = build_state(make_snapshot(cfg, breakout_h1()), cfg)["footer"]["lines"]
    assert any("run through CHANGELOG" in line for line in open_lines)
    # Saturday and Christmas Day: market closed, no reminder.
    for closed_now in (datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
                       datetime(2026, 12, 25, 10, 0, tzinfo=UTC)):
        state = build_state(make_snapshot(cfg, breakout_h1(), now=closed_now), cfg)
        assert state["session"]["open"] is False
        assert not any("run through CHANGELOG" in line for line in state["footer"]["lines"])


def test_footer_explains_expired_setup(cfg):
    snapshot = make_snapshot(cfg, breakout_h1())
    guide = snapshot.guide
    stale_note = ("OK | older LONG from 2026-01-01 00:00:00 ignored "
                  "(over 48 H1 bars)")
    state = build_state(replace(snapshot, guide=replace(guide, status=stale_note)), cfg)
    assert state["footer"]["status"] == stale_note
    assert state["footer"]["note"].startswith("older LONG from")
    assert state["footer"]["lines"]


def test_error_snapshot_renders_avoid_and_no_chart(cfg):
    snapshot = error_snapshot(cfg, "MT5 initialize() failed")
    state = build_state(snapshot, cfg)
    json.dumps(state, allow_nan=False)
    assert state["ok"] is False
    assert state["error"] == "MT5 initialize() failed"
    assert state["window"]["key"] == "AVOID"
    assert "no live data" in state["window"]["title"].lower()
    assert state["chart"]["candles"] == []
    assert state["plan"]["active"] is False
    assert state["feed"]["label"] == "NO DATA"
    assert state["footer"]["error"] == "MT5 initialize() failed"


# ---------------------------------------------------------------------------
# entry window traffic light
# ---------------------------------------------------------------------------
def window_for(cfg: Settings, now: datetime, **kwargs):
    return timing.entry_window(now, next_h1_close(now), cfg, **kwargs)


def test_ready_within_two_minutes_of_the_close(cfg):
    window = window_for(cfg, NOW, spread_points=4.0, tick_age_sec=3.0)
    assert window.key == "READY"
    assert window.title == "READY TO CHECK"
    assert window.tone == "green"


def test_wait_mid_candle(cfg):
    window = window_for(cfg, NOW + timedelta(minutes=20), spread_points=4.0, tick_age_sec=3.0)
    assert window.key == "WAIT"
    assert window.title == "WAIT (mid-candle)"
    assert window.tone == "amber"
    assert "Next H1 close in 39m 30s" in window.detail


def test_avoid_on_wide_spread_stale_feed_and_news_lock(cfg):
    wide = window_for(cfg, NOW, spread_points=90.0, tick_age_sec=3.0)
    assert wide.key == "AVOID" and wide.tone == "red"
    assert any("high spread" in reason for reason in wide.reasons)

    stale = window_for(cfg, NOW, spread_points=4.0, tick_age_sec=300.0)
    assert stale.key == "AVOID"
    assert any("stale feed" in reason for reason in stale.reasons)

    locked = window_for(cfg, NOW, spread_points=4.0, tick_age_sec=3.0, news_lock=True)
    assert locked.key == "AVOID"
    assert locked.title == "AVOID (news lock)"

    closed = window_for(cfg, NOW, spread_points=4.0, tick_age_sec=3.0, market_open=False)
    assert closed.key == "AVOID"
    assert any("market closed" in reason for reason in closed.reasons)


def test_avoid_wins_over_ready(cfg):
    window = window_for(cfg, NOW, spread_points=4.0, tick_age_sec=3.0, news_lock=True)
    assert window.key == "AVOID"


# ---------------------------------------------------------------------------
# session pills
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("hour,name", [
    (3, "ASIAN"),
    (9, "LONDON"),
    (13, "LONDON-NY OVERLAP"),
    (18, "NY LATE / ROLLOVER"),
    (23, "ASIAN"),
])
def test_session_names_by_utc_hour(hour, name):
    when = datetime(2026, 12, 23, hour, 5, tzinfo=UTC)  # a Wednesday
    assert timing.session_info(when).name == name
    assert timing.session_info(when).open is True


def test_weekend_session_is_closed():
    saturday = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    friday_late = datetime(2026, 12, 25, 21, 30, tzinfo=UTC)
    sunday_late = datetime(2026, 12, 27, 23, 0, tzinfo=UTC)
    assert timing.session_info(saturday).name == "MARKET CLOSED"
    assert timing.session_info(saturday).open is False
    assert timing.is_market_open(friday_late) is False
    assert timing.is_market_open(sunday_late) is True


def test_christmas_day_and_new_year_are_closed():
    """A weekday Christmas must not read as a normal London session."""
    christmas = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)  # a Friday
    assert timing.is_market_open(christmas) is False
    assert timing.session_info(christmas).name == "MARKET CLOSED"
    assert timing.session_info(christmas).open is False
    assert timing.is_market_open(datetime(2027, 1, 1, 10, 0, tzinfo=UTC)) is False
    # Control: the day before Christmas is a normal trading day.
    assert timing.is_market_open(datetime(2026, 12, 24, 10, 0, tzinfo=UTC)) is True


def test_future_tick_timestamp_avoids_and_reads_stale(cfg):
    """A tick far in the future (offset/clock wrong) is not a fresh tick."""
    window = window_for(cfg, NOW, spread_points=4.0, tick_age_sec=-3600.0)
    assert window.key == "AVOID"
    assert "future" in window.title
    # A couple of seconds of skew is fine and stays READY.
    assert window_for(cfg, NOW, spread_points=4.0, tick_age_sec=-2.0).key == "READY"
    snapshot = make_snapshot(cfg, breakout_h1(), tick_age=-3600.0)
    state = build_state(snapshot, cfg)
    assert state["feed"]["state"] == "stale"
    assert state["feed"]["text"] == "tick in future"


# ---------------------------------------------------------------------------
# news windows
# ---------------------------------------------------------------------------
def schedule_at(*times: str) -> NewsSchedule:
    return NewsSchedule(tuple(NewsEvent(news_windows.parse_utc(time)) for time in times),
                        source="test")


def test_news_window_severity_around_an_event():
    event = "2026-12-24T13:30:00Z"
    block = schedule_at(event)
    red_before = block.status(datetime(2026, 12, 24, 13, 20, tzinfo=UTC))
    red_after = block.status(datetime(2026, 12, 24, 13, 40, tzinfo=UTC))
    amber = block.status(datetime(2026, 12, 24, 12, 50, tzinfo=UTC))
    quiet_before = block.status(datetime(2026, 12, 24, 12, 10, tzinfo=UTC))
    quiet_after = block.status(datetime(2026, 12, 24, 14, 30, tzinfo=UTC))

    assert red_before.state == "red" and red_before.is_lock
    assert red_after.state == "red" and red_after.is_lock
    assert amber.state == "amber" and amber.is_lock is False
    assert amber.label == "NEWS IN 40m"
    assert quiet_before.state == "none"
    assert quiet_after.state == "none"
    assert red_before.detail.endswith("— no new entries")


def test_news_lock_turns_the_state_to_avoid(cfg, active_snapshot):
    schedule = schedule_at("2026-12-24T12:05:00Z")  # 5 minutes before NOW
    state = build_state(active_snapshot, cfg, schedule)
    assert state["news"]["state"] == "red"
    assert state["news"]["lock"] is True
    assert state["window"]["key"] == "AVOID"
    assert any("news" in reason for reason in state["window"]["reasons"])


def test_news_windows_load_from_json_file(tmp_path, monkeypatch):
    path = tmp_path / "news_windows.json"
    path.write_text(json.dumps({"events": [
        {"time_utc": "2026-12-25T13:30:00Z", "title": "US CPI"},
        {"time": "2026-12-24T12:05:00", "title": "FOMC minutes"},
    ]}), encoding="utf-8")
    schedule = NewsSchedule.load(path, "")
    assert schedule.error is None
    assert [event.title for event in schedule.events] == ["FOMC minutes", "US CPI"]
    assert schedule.events[1].when_utc.tzinfo is not None
    status = schedule.status(NOW)
    assert status.state == "red"
    assert "FOMC minutes" in status.detail


def test_news_windows_load_from_an_env_list():
    schedule = NewsSchedule.load("does-not-exist.json", "2026-12-24T12:05Z, 2026-12-24T18:00Z")
    assert schedule.source == "GOLD_NEWS_WINDOWS_UTC"
    assert len(schedule.events) == 2
    assert schedule.status(NOW).state == "red"


def test_malformed_news_list_is_reported_not_raised(tmp_path):
    path = tmp_path / "news_windows.json"
    path.write_text("{not json", encoding="utf-8")
    schedule = NewsSchedule.load(path, "")
    assert schedule.events == ()
    assert schedule.error
    state_cfg = settings()
    snapshot = make_snapshot(state_cfg, breakout_h1())
    state = build_state(snapshot, state_cfg, schedule)
    assert state["news"]["state"] == "none"
    assert any("News windows ignored" in line for line in state["footer"]["lines"])


def test_missing_news_file_means_no_windows(tmp_path):
    schedule = NewsSchedule.load(tmp_path / "absent.json", "")
    assert schedule.events == ()
    assert schedule.error is None
    assert schedule.status(NOW).state == "none"


def test_news_cache_reloads_when_the_file_changes(tmp_path):
    path = tmp_path / "news_windows.json"
    path.write_text(json.dumps([{"time_utc": "2026-12-24T13:30:00Z"}]), encoding="utf-8")
    first = news_windows.load_cached(path, "")
    assert len(first.events) == 1
    path.write_text(json.dumps([{"time_utc": "2026-12-24T13:30:00Z"},
                                {"time_utc": "2026-12-25T13:30:00Z"}]), encoding="utf-8")
    import os
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + 5))
    second = news_windows.load_cached(path, "")
    assert len(second.events) == 2


def test_news_times_are_parsed_as_utc():
    assert news_windows.parse_utc("2026-12-24T13:30:00Z") == datetime(2026, 12, 24, 13, 30, tzinfo=UTC)
    assert news_windows.parse_utc("2026-12-24T13:30:00") == datetime(2026, 12, 24, 13, 30, tzinfo=UTC)
    assert news_windows.parse_utc("2026-12-24T15:30:00+02:00") == datetime(2026, 12, 24, 13, 30, tzinfo=UTC)
    with pytest.raises(news_windows.NewsWindowError):
        news_windows.parse_utc("tomorrow lunchtime")


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------
class FixedMonitor:
    """Stands in for :class:`gold_bot.dashboard.Monitor` in the route tests."""

    def __init__(self, snapshot):
        self._snapshot = snapshot

    @property
    def latest(self):
        return self._snapshot

    def close(self):
        pass


def serve_for(monitor, cfg):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(monitor, cfg))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def get(server, path: str) -> tuple[int, str, str]:
    url = f"http://127.0.0.1:{server.server_address[1]}{path}"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read().decode()


def test_page_and_api_state_are_served(cfg, active_snapshot):
    server = serve_for(FixedMonitor(active_snapshot), cfg)
    try:
        status, content_type, page = get(server, "/")
        assert status == 200 and "text/html" in content_type
        assert "GOLD TRADE GUIDE" in page
        assert "Read-only" in page
        assert 'id="chart"' in page
        assert CHART_ROUTE in page
        assert "lightweight-charts" in page
        assert "unpkg.com" not in page
        assert "cdn.jsdelivr.net" not in page
        assert "/api/state" in page
        assert "http-equiv=" not in page          # no full-page refresh, no flicker

        status, content_type, chart = get(server, CHART_ROUTE)
        assert status == 200 and "javascript" in content_type
        assert "window.LightweightCharts" in chart
        assert 'version:function(){return"4.2.3"}' in chart

        status, content_type, body = get(server, "/api/state")
        assert status == 200 and "application/json" in content_type
        payload = json.loads(body)
        assert payload["ok"] is True
        assert payload["chart"]["candles"]
        assert payload["plan"]["active"] is True
        assert "no-store" not in body             # sanity: body is JSON, not headers

        status, _, health = get(server, "/health")
        assert status == 200
        health_payload = json.loads(health)
        assert health_payload["ok"] is True
        assert health_payload["read_only"] is True
        assert health_payload["mt5_connected"] is True

        status, _, _ = get(server, "/favicon.ico")
        assert status == 204
        status, _, _ = get(server, "/nope")
        assert status == 404
    finally:
        server.shutdown()
        server.server_close()


def test_api_state_reports_a_dead_feed(cfg):
    server = serve_for(FixedMonitor(error_snapshot(cfg, "MT5 initialize() failed")), cfg)
    try:
        status, _, body = get(server, "/api/state")
        assert status == 200
        payload = json.loads(body)
        assert payload["ok"] is False
        assert "initialize" in payload["error"]
        assert payload["window"]["key"] == "AVOID"
        status, _, health = get(server, "/health")
        assert json.loads(health)["mt5_connected"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_api_state_waits_for_the_first_read(cfg):
    server = serve_for(FixedMonitor(None), cfg)
    try:
        status, _, body = get(server, "/api/state")
        payload = json.loads(body)
        assert status == 200
        assert payload["ok"] is False
        assert "waiting for the first MT5 read" in payload["error"]
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# read-only guarantees
# ---------------------------------------------------------------------------
def test_template_uses_the_vendored_chart_with_no_build_step():
    page = read_template()
    assert page.count("<script src=") == 1          # one local chart tag
    assert f'src="{CHART_ROUTE}"' in page
    assert "unpkg.com" not in page
    assert "cdn.jsdelivr.net" not in page
    assert "require(" not in page
    assert "node_modules" not in page
    assert TEMPLATE_PATH.is_file()
    assert CHART_ASSET.is_file()
    assert CHART_ASSET.read_bytes().startswith(b"/*!")


def test_content_security_policy_has_no_cdn_dependencies():
    assert "https://unpkg.com" not in CONTENT_SECURITY_POLICY
    assert "https://cdn.jsdelivr.net" not in CONTENT_SECURITY_POLICY
    assert "script-src 'self'" in CONTENT_SECURITY_POLICY


def test_web_layer_contains_no_order_functions():
    package = Path(web_state.__file__).resolve().parent
    forbidden = ("order_" + "send", "order_" + "check", "order_" + "modify",
                 "positions_" + "close", "trade_" + "request")
    for path in sorted(package.rglob("*.py")) + sorted(package.rglob("*.html")):
        source = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in source, f"{token} found in {path.name}"


def test_state_never_exposes_credentials(cfg, active_snapshot):
    secret = "hunter2-secret"
    secret_cfg = settings(mt5_password=secret)
    state = build_state(make_snapshot(secret_cfg, breakout_h1()), secret_cfg)
    assert secret not in json.dumps(state)


# ---------------------------------------------------------------------------
# browser alarms: stable event_key values, window and feed gate
# ---------------------------------------------------------------------------
from types import SimpleNamespace  # noqa: E402

from gold_bot.signals import SHORT  # noqa: E402


def _ev(kind: str, when: datetime, side: str = LONG, detail: str = "") -> Event:
    return Event(pd.Timestamp(when), kind, detail, side)


def test_sig_alert_has_a_stable_event_key_across_polls(cfg):
    snapshot = make_snapshot(cfg, breakout_h1(), live=live_bar(61))
    bar = snapshot.guide.events[0].time.to_pydatetime()
    first = build_state(snapshot, cfg, now=bar + timedelta(minutes=2))["alerts"]
    later = build_state(snapshot, cfg, now=bar + timedelta(minutes=2, seconds=5))["alerts"]
    assert [i["event_key"] for i in first["items"]] == [i["event_key"] for i in later["items"]]
    sig = first["items"][0]
    assert sig["kind"] == "sig" and sig["level"] == "ACTION"
    assert sig["event_key"] == f"sig:BUY:{int(bar.timestamp())}"
    assert first["window_minutes"] == cfg.alert_window_minutes


def test_alerts_expire_outside_the_window(cfg):
    snapshot = make_snapshot(cfg, breakout_h1(), live=live_bar(61))
    bar = snapshot.guide.events[0].time.to_pydatetime()
    late = bar + timedelta(minutes=cfg.alert_window_minutes + 1)
    assert build_state(snapshot, cfg, now=late)["alerts"]["items"] == []


def test_no_alerts_without_a_live_feed(cfg):
    snapshot = make_snapshot(cfg, breakout_h1(), live=live_bar(61))
    dead = replace(snapshot, error="MT5 initialize() failed")
    bar = snapshot.guide.events[0].time.to_pydatetime()
    assert build_state(dead, cfg, now=bar + timedelta(minutes=1))["alerts"]["items"] == []


def test_tp_hold_and_sl_keys_from_replay_events(cfg):
    bar = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    guide = SimpleNamespace(events=[
        _ev("OPEN", bar, LONG, "BUY at 100.00"),
        _ev("TP1", bar + timedelta(hours=1), LONG, "TP1 hit"),
        _ev("TP2", bar + timedelta(hours=2), LONG, "TP2 hit"),
    ])
    now = bar + timedelta(hours=2, minutes=3)
    items = web_state._alert_items(guide, now, cfg)
    keys = [i["event_key"] for i in items]
    stamp1 = int((bar + timedelta(hours=1)).timestamp())
    stamp2 = int((bar + timedelta(hours=2)).timestamp())
    assert f"tp:{stamp1}:TP1" in keys and f"tp:{stamp2}:TP2" in keys
    assert f"hold:{stamp1}:1" in keys and f"hold:{stamp2}:2" in keys
    assert len(keys) == len(set(keys))
    by_key = {i["event_key"]: i for i in items}
    assert by_key[f"tp:{stamp1}:TP1"]["level"] == "ACTION"   # manual partial trim = action
    assert by_key[f"hold:{stamp1}:1"]["level"] == "INFO"
    assert by_key[f"hold:{stamp1}:1"]["title"] == "Keep HOLD at 75%"


def test_only_a_stop_hit_raises_sl_critical(cfg):
    bar = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    now = bar + timedelta(minutes=5)
    stop = _ev("EXIT", bar, LONG, "stop hit at 110.80")
    other = _ev("EXIT", bar, LONG, "opposite confirmed signal")
    items = web_state._alert_items(SimpleNamespace(events=[stop, other]), now, cfg)
    by_kind = {i["kind"]: i for i in items}
    assert set(by_kind) == {"sl", "exit"}
    assert by_kind["sl"]["level"] == "CRITICAL" and by_kind["sl"]["sound"] is True
    assert by_kind["sl"]["event_key"] == f"sl:{int(bar.timestamp())}"
    assert by_kind["exit"]["title"].startswith("Flip")


def test_flip_and_break_even_exits_are_silent_info(cfg):
    bar = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    now = bar + timedelta(minutes=5)
    flip = _ev("EXIT", bar, LONG, "opposite confirmed signal")
    be = _ev("EXIT", bar + timedelta(minutes=1), LONG,
             "break-even: H1 close back through entry 100.00")
    items = web_state._alert_items(SimpleNamespace(events=[flip, be]), now, cfg)
    assert [i["kind"] for i in items] == ["exit", "exit"]
    assert all(i["level"] == "INFO" and i["sound"] is False for i in items)
    assert {i["title"][:9] for i in items} == {"Flip: opp", "Break-eve"}
    assert items[0]["event_key"].startswith("exit:")


def test_sell_signal_key_uses_the_short_side(cfg):
    bar = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    items = web_state._alert_items(
        SimpleNamespace(events=[_ev("OPEN", bar, SHORT, "SELL at 100.00")]),
        bar + timedelta(minutes=1), cfg)
    assert items[0]["event_key"] == f"sig:SELL:{int(bar.timestamp())}"


def test_page_carries_the_alarm_controls_and_dedupe_hooks():
    page = read_template()
    for element_id in ("btn-mute", "btn-test", "btn-ack", "btn-notify", "toasts"):
        assert f'id="{element_id}"' in page
    assert "localStorage" in page and "gold_guide_alarms_v1" in page
    assert "AudioContext" in page
    assert "tag: item.event_key" in page
    assert "silent: true" in page
    assert "requestPermission" in page
    assert "SIG_STEPS" in page
    assert "http-equiv=" not in page              # alarms never force a reload
    # Alert text must be inserted as text, never as HTML.
    assert "innerHTML" not in page.split("function toastEl", 1)[1].split("function showToast", 1)[0]


def test_alert_window_is_validated():
    with pytest.raises(ConfigError, match="GOLD_ALERT_WINDOW_MINUTES"):
        settings(alert_window_minutes=0).validate()
    settings(alert_window_minutes=120).validate()
