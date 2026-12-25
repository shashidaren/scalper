"""Tests for the read-only MT5 feed, using a fake MetaTrader5 module (no terminal needed)."""

from __future__ import annotations

import json
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from gold_bot.config import Settings
from gold_bot.dashboard import Monitor, build_snapshot, error_snapshot, render
from gold_bot.mt5_feed import MT5Error, MT5Feed, bars_to_frame
from gold_bot.signals import LONG

RATE_DTYPE = [("time", "i8"), ("open", "f8"), ("high", "f8"), ("low", "f8"),
              ("close", "f8"), ("tick_volume", "i8"), ("spread", "i4"), ("real_volume", "i8")]


def fake_module(calls: list, *, init_ok: bool = True, symbol_ok: bool = True,
                bid: float = 2650.10, ask: float = 2650.14):
    """Minimal stand-in for MetaTrader5. Records calls; exposes read functions only."""
    def initialize(**kwargs):
        calls.append(("initialize", kwargs))
        return init_ok

    def copy_rates_from_pos(symbol, tf, start_pos, count):
        calls.append(("copy_rates_from_pos", symbol, tf, start_pos, count))
        rates = np.zeros(3, dtype=RATE_DTYPE)
        # Broker clock is UTC+2, so these epochs are 2 hours ahead of UTC.
        base = int(datetime(2026, 12, 23, 10, tzinfo=timezone.utc).timestamp()) + 2 * 3600
        rates["time"] = [base, base + 3600, base + 7200]
        rates["open"] = rates["high"] = rates["low"] = rates["close"] = [2600.0, 2601.0, 2602.0]
        rates["tick_volume"] = [5, 6, 7]
        return rates

    return types.SimpleNamespace(
        TIMEFRAME_D1=1440, TIMEFRAME_H1=60, TIMEFRAME_M15=15, TIMEFRAME_M5=5, TIMEFRAME_M1=1,
        initialize=initialize,
        shutdown=lambda: calls.append(("shutdown",)),
        last_error=lambda: (1, "fake"),
        symbol_select=lambda symbol, enable: symbol_ok,
        symbol_info_tick=lambda symbol: types.SimpleNamespace(
            bid=bid, ask=ask,
            time=int(datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc).timestamp()) + 2 * 3600),
        symbol_info=lambda symbol: types.SimpleNamespace(point=0.01, digits=2),
        copy_rates_from_pos=copy_rates_from_pos,
    )


def trend_module(calls: list, *, n_h1: int = 600, breakout: int = 599):
    """Fake MT5 with a rising D1 and one H1 breakout near the end of the window."""
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    offset = 2 * 3600

    d1 = np.zeros(300, dtype=RATE_DTYPE)
    for i in range(300):
        moment = int((start + timedelta(days=i)).timestamp()) + offset
        close = 100.0 + i
        d1[i] = (moment, close, close + 0.5, close - 0.5, close, 1, 0, 0)

    closes: list[float] = []
    previous = 100.0
    for j in range(n_h1):
        if j == breakout:
            close = previous + 3.0
        elif j > breakout:
            close = previous
        else:
            # Slow enough that the ramp alone stays inside the band; only the
            # jump bar closes beyond it.
            close = 100.0 + 0.05 * j
        closes.append(close)
        previous = close

    h1 = np.zeros(n_h1, dtype=RATE_DTYPE)
    base = start + timedelta(days=300)
    previous = 100.0
    for j, close in enumerate(closes):
        moment = int((base + timedelta(hours=j)).timestamp()) + offset
        h1[j] = (moment, previous, max(previous, close) + 0.5,
                 min(previous, close) - 0.5, close, 1, 0, 0)
        previous = close

    def copy_rates_from_pos(symbol, tf, start_pos, count):
        calls.append(("copy_rates_from_pos", symbol, tf, start_pos, count))
        if tf == 1440:  # D1
            return d1[-count:]
        if tf == 60:  # H1
            return h1[-count:]
        n = max(count, 60)
        micro = np.zeros(n, dtype=RATE_DTYPE)
        for i in range(n):
            moment = int((base + timedelta(minutes=i)).timestamp()) + offset
            micro[i] = (moment, 2600.0, 2600.5, 2599.5, 2600.0, 1, 0, 0)
        return micro

    return types.SimpleNamespace(
        TIMEFRAME_D1=1440, TIMEFRAME_H1=60, TIMEFRAME_M15=15, TIMEFRAME_M5=5, TIMEFRAME_M1=1,
        initialize=lambda **kwargs: calls.append(("initialize", kwargs)) or True,
        shutdown=lambda: calls.append(("shutdown",)),
        last_error=lambda: (1, "fake"),
        symbol_select=lambda symbol, enable: True,
        symbol_info_tick=lambda symbol: types.SimpleNamespace(
            bid=2650.10, ask=2650.14,
            time=int(datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc).timestamp()) + offset),
        symbol_info=lambda symbol: types.SimpleNamespace(point=0.01, digits=2),
        copy_rates_from_pos=copy_rates_from_pos,
    )


def settings(**overrides) -> Settings:
    base = dict(symbol="XAUUSD", server_utc_offset_hours=2)
    base.update(overrides)
    return Settings(**base)


def test_closed_bars_use_start_pos_one_and_live_bars_use_zero():
    calls: list = []
    feed = MT5Feed(settings(), module=fake_module(calls))
    feed.connect()
    feed.closed_bars("H1", 10)
    feed.live_bars("M5", 10)
    rate_calls = [c for c in calls if c[0] == "copy_rates_from_pos"]
    assert rate_calls[0][3] == 1  # closed bars
    assert rate_calls[1][3] == 0  # live bars
    assert rate_calls[0][1] == "XAUUSD"


def test_bar_times_are_utc_after_broker_offset():
    frame = bars_to_frame(fake_module([]).copy_rates_from_pos("XAUUSD", 60, 1, 3), 2)
    assert str(frame["time"].dt.tz) == "UTC"
    assert frame["time"].iloc[0].hour == 10  # 12:00 broker time minus 2h offset
    assert frame["time"].is_monotonic_increasing


def test_connect_failure_raises_clear_error():
    feed = MT5Feed(settings(), module=fake_module([], init_ok=False))
    with pytest.raises(MT5Error, match="initialize"):
        feed.connect()


def test_missing_symbol_raises_clear_error():
    feed = MT5Feed(settings(), module=fake_module([], symbol_ok=False))
    with pytest.raises(MT5Error, match="XAUUSD"):
        feed.connect()


def test_reads_fail_when_not_connected():
    feed = MT5Feed(settings(), module=fake_module([]))
    with pytest.raises(MT5Error):
        feed.tick()


def test_no_order_functions_are_referenced_in_feed():
    import inspect

    from gold_bot import mt5_feed

    source = inspect.getsource(mt5_feed)
    assert "order_" + "send" not in source
    assert "order_" + "check" not in source


def test_dashboard_renders_error_screen_without_data():
    text = render(error_snapshot(settings(), "MT5 initialize() failed"), settings())
    assert "NOT CONNECTED" in text
    assert "No replay or CSV" in text


def test_symbol_info_reports_point_and_digits():
    feed = MT5Feed(settings(), module=fake_module([]))
    feed.connect()
    info = feed.symbol_info()
    assert info.point == 0.01
    assert info.digits == 2
    assert feed.point() == 0.01


def test_dashboard_renders_live_snapshot_in_myt():
    calls: list = []
    feed = MT5Feed(settings(), module=fake_module(calls))
    feed.connect()
    snap = build_snapshot(feed, settings(d1_bars=300),
                          now_utc=datetime(2026, 12, 24, 12, 0, 30, tzinfo=timezone.utc))
    assert snap.last_tick_age_sec == 30.0
    assert snap.spread_value == pytest.approx(0.04)
    text = render(snap, settings())
    assert "MYT" in text
    assert "spread 4 pts / $0.04" in text  # (2650.14 - 2650.10) / 0.01
    assert "point 0.01 (digits 2)" in text
    assert "last tick 30s ago" in text
    assert "STALE FEED" not in text
    assert "next H1 close in" in text
    assert "NO SETUP" in text or "WARMING UP" in text


def test_spread_shows_points_and_dollar_value():
    """The reported 51-point spread on 3,646.41 / 3,646.92 is also $0.51."""
    feed = MT5Feed(settings(), module=fake_module([], bid=3646.41, ask=3646.92))
    feed.connect()
    snap = build_snapshot(feed, settings(d1_bars=300),
                          now_utc=datetime(2026, 12, 24, 12, 0, 30, tzinfo=timezone.utc))
    assert snap.spread_points == pytest.approx(51.0)
    assert snap.spread_value == pytest.approx(0.51)
    text = render(snap, settings())
    assert "spread 51 pts / $0.51" in text


def test_terminal_shows_market_open_reminder_only_while_open():
    """Terminal mirror of the footer reminder: market open only."""
    feed = MT5Feed(settings(), module=fake_module([]))
    feed.connect()
    open_snap = build_snapshot(
        feed, settings(d1_bars=300),
        now_utc=datetime(2026, 12, 24, 12, 0, 30, tzinfo=timezone.utc))  # Thursday
    assert "run through CHANGELOG.md" in render(open_snap, settings())
    closed_snap = build_snapshot(
        feed, settings(d1_bars=300),
        now_utc=datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc))  # Saturday
    assert "run through CHANGELOG.md" not in render(closed_snap, settings())


def test_dashboard_warns_when_tick_is_stale():
    calls: list = []
    feed = MT5Feed(settings(), module=fake_module(calls))
    feed.connect()
    snap = build_snapshot(feed, settings(d1_bars=300),
                          now_utc=datetime(2026, 12, 24, 12, 2, 0, tzinfo=timezone.utc))
    assert snap.last_tick_age_sec == 120.0
    text = render(snap, settings())
    assert "STALE FEED" in text
    assert "last tick 120s ago" in text
    assert "limit 60s" in text


def test_monitor_persists_and_restores_tracked_position(tmp_path):
    """With persistence on, an old tracked position is restored, not dropped."""
    path = tmp_path / "position_state.json"
    cfg = settings(persist_position=True, position_state_path=str(path),
                   max_position_age_bars=2)
    first = Monitor(cfg, feed=MT5Feed(cfg, module=trend_module([])))
    snap1 = first.poll_once()
    assert snap1.guide is not None
    assert snap1.guide.position.side == LONG
    assert snap1.guide.position.tracked is False
    assert path.is_file()
    first.close()

    # A later session with ten more H1 bars: the saved position is now old.
    second = Monitor(cfg, feed=MT5Feed(cfg, module=trend_module([], n_h1=610)))
    snap2 = second.poll_once()
    assert snap2.guide is not None
    assert snap2.guide.position.side == LONG
    assert snap2.guide.position.tracked is True
    assert snap2.guide.signal == "HOLD"
    assert "ignored" not in snap2.guide.status
    assert "(persisted)" in render(snap2, cfg)
    second.close()


def test_monitor_keeps_persisted_state_when_guide_warms_up(tmp_path):
    """A too-short feed (WARMING UP) must not erase the saved tracked position."""
    path = tmp_path / "position_state.json"
    cfg = settings(persist_position=True, position_state_path=str(path),
                   max_position_age_bars=2)
    first = Monitor(cfg, feed=MT5Feed(cfg, module=trend_module([])))
    first.poll_once()
    assert path.is_file()
    first.close()

    second = Monitor(cfg, feed=MT5Feed(cfg, module=trend_module([], n_h1=3, breakout=2)))
    snap = second.poll_once()
    assert snap.guide is not None and snap.guide.signal == "WARMING UP"
    assert path.is_file()
    second.close()


def test_monitor_without_persistence_does_not_write_state(tmp_path):
    cfg = settings(persist_position=False, position_state_path=str(tmp_path / "none.json"))
    monitor = Monitor(cfg, feed=MT5Feed(cfg, module=trend_module([])))
    monitor.poll_once()
    assert not (tmp_path / "none.json").exists()
    monitor.close()


def test_monitor_poll_once_survives_unexpected_feed_errors():
    """A non-MT5Error from the feed must become an error snapshot, not raise.

    In --web mode poll_once runs in the background reader thread; an escaped
    exception would kill that thread and freeze the dashboard forever.
    """

    class BoomFeed:
        connected = True

        def tick(self):
            raise ValueError("boom")

        def shutdown(self):
            pass

    monitor = Monitor(settings(), feed=BoomFeed())
    snapshot = monitor.poll_once()
    assert snapshot.error is not None and "boom" in snapshot.error
    assert monitor.latest is snapshot


def test_monitor_poll_once_survives_corrupt_position_file(tmp_path):
    path = tmp_path / "position_state.json"
    path.write_bytes(b"\xff\xfe not json at all")
    cfg = settings(persist_position=True, position_state_path=str(path))
    monitor = Monitor(cfg, feed=MT5Feed(cfg, module=trend_module([])))
    snapshot = monitor.poll_once()
    assert snapshot.error is None
    assert snapshot.guide is not None and snapshot.guide.position.side == LONG
    monitor.close()


def test_web_page_and_health_serve_latest_snapshot():
    import threading
    import urllib.request

    from gold_bot.dashboard import Monitor
    from gold_bot.web import make_handler
    from http.server import ThreadingHTTPServer

    cfg = settings()
    calls: list = []
    monitor = Monitor(cfg, feed=MT5Feed(cfg, module=fake_module(calls)))
    monitor.poll_once()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(monitor, cfg))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        page = urllib.request.urlopen(base + "/", timeout=5).read().decode()
        assert "GOLD TRADE GUIDE" in page
        # The dashboard polls /api/state; a meta refresh would reset the chart.
        assert 'http-equiv="refresh"' not in page
        assert "/api/state" in page
        state = json.loads(urllib.request.urlopen(base + "/api/state", timeout=5).read())
        assert state["ok"] is True
        assert state["symbol"] == "XAUUSD"
        assert state["clock"]["refresh_seconds"] >= 2
        health = urllib.request.urlopen(base + "/health", timeout=5).read().decode()
        assert '"mt5_connected": true' in health
    finally:
        server.shutdown()
        server.server_close()
        monitor.close()


def test_snapshot_fetches_the_forming_h1_bar_for_the_chart_only():
    """Signals read closed H1 bars (start_pos=1); the chart also gets the live bar."""
    cfg = settings()
    calls: list = []
    feed = MT5Feed(cfg, module=fake_module(calls))
    feed.connect()
    build_snapshot(feed, cfg, now_utc=datetime(2026, 12, 24, 12, 0, 30, tzinfo=timezone.utc))
    h1_calls = [c for c in calls if c[0] == "copy_rates_from_pos" and c[2] == 60]
    assert [c[3] for c in h1_calls] == [1, 0]      # closed first, then the live bar
    assert h1_calls[0][4] == cfg.h1_bars
    assert "order_" + "send" not in Path("gold_bot/dashboard.py").read_text(encoding="utf-8")


def test_snapshot_reads_the_configured_chart_timeframe_for_the_chart_only():
    """With GOLD_CHART_TF=M5 the chart reads M5; the signal still reads H1."""
    cfg = settings(chart_tf="M5", chart_bars=120)
    calls: list = []
    module = fake_module(calls)
    feed = MT5Feed(cfg, module=module)
    feed.connect()
    snapshot = build_snapshot(feed, cfg,
                              now_utc=datetime(2026, 12, 24, 12, 0, 30, tzinfo=timezone.utc))
    starts = {(c[2], c[3], c[4]) for c in calls if c[0] == "copy_rates_from_pos"}
    # signal path: closed D1 and closed H1, exactly as before
    assert (module.TIMEFRAME_D1, 1, cfg.d1_bars) in starts
    assert (module.TIMEFRAME_H1, 1, cfg.h1_bars) in starts
    # chart path: closed M5 (start_pos=1) then the forming M5 (start_pos=0)
    assert (module.TIMEFRAME_M5, 1, cfg.chart_bars) in starts
    assert (module.TIMEFRAME_M5, 0, 2) in starts
    assert snapshot.chart_frame is not None
    assert "order_" + "send" not in Path("gold_bot/dashboard.py").read_text(encoding="utf-8")


def test_signal_bars_never_follow_the_chart_timeframe():
    """Whatever GOLD_CHART_TF is, the guide is built from closed D1 + H1 bars."""
    for tf in ("D1", "H1", "M15", "M5", "M1"):
        cfg = settings(chart_tf=tf, chart_bars=120)
        calls: list = []
        module = fake_module(calls)
        feed = MT5Feed(cfg, module=module)
        feed.connect()
        snapshot = build_snapshot(
            feed, cfg, now_utc=datetime(2026, 12, 24, 12, 0, 30, tzinfo=timezone.utc))
        starts = {(c[2], c[3], c[4]) for c in calls if c[0] == "copy_rates_from_pos"}
        # the signal always reads closed D1 and closed H1, never the chart TF
        assert (module.TIMEFRAME_D1, 1, cfg.d1_bars) in starts, tf
        assert (module.TIMEFRAME_H1, 1, cfg.h1_bars) in starts, tf
        assert snapshot.guide is not None
        assert snapshot.chart_frame is not None, tf


def test_default_h1_chart_reuses_the_h1_signal_frame():
    """Default config must not add an extra MT5 round-trip for the chart."""
    cfg = settings()                      # chart_tf defaults to H1
    calls: list = []
    module = fake_module(calls)
    feed = MT5Feed(cfg, module=module)
    feed.connect()
    snapshot = build_snapshot(
        feed, cfg, now_utc=datetime(2026, 12, 24, 12, 0, 30, tzinfo=timezone.utc))
    h1_reads = [c for c in calls
                if c[0] == "copy_rates_from_pos" and c[2] == module.TIMEFRAME_H1
                and c[3] == 1]
    # exactly one closed-H1 read: the signal's. The chart reuses it.
    assert len(h1_reads) == 1
    assert h1_reads[0][4] == cfg.h1_bars
    assert snapshot.chart_frame is not None
    assert len(snapshot.chart_frame) <= cfg.chart_bars


def test_web_page_shows_error_when_mt5_missing():
    from gold_bot.dashboard import Monitor
    from gold_bot.web import make_handler
    from http.server import ThreadingHTTPServer
    import threading, urllib.request

    cfg = settings()
    monitor = Monitor(cfg, feed=None)
    monitor._feed = None
    # Force the import path to fail: no fake module is supplied and MetaTrader5 is absent here.
    snap = monitor.poll_once()
    assert snap.error is not None
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(monitor, cfg))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        page = urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/", timeout=5).read().decode()
        assert "NOT CONNECTED" in page
    finally:
        server.shutdown()
        server.server_close()
