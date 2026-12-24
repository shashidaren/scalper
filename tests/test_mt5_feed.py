"""Tests for the read-only MT5 feed, using a fake MetaTrader5 module (no terminal needed)."""

from __future__ import annotations

import types
from datetime import datetime, timezone

import numpy as np
import pytest

from gold_bot.config import Settings
from gold_bot.dashboard import build_snapshot, error_snapshot, render
from gold_bot.mt5_feed import MT5Error, MT5Feed, bars_to_frame

RATE_DTYPE = [("time", "i8"), ("open", "f8"), ("high", "f8"), ("low", "f8"),
              ("close", "f8"), ("tick_volume", "i8"), ("spread", "i4"), ("real_volume", "i8")]


def fake_module(calls: list, *, init_ok: bool = True, symbol_ok: bool = True):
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
        TIMEFRAME_D1=1440, TIMEFRAME_H1=60, TIMEFRAME_M5=5, TIMEFRAME_M1=1,
        initialize=initialize,
        shutdown=lambda: calls.append(("shutdown",)),
        last_error=lambda: (1, "fake"),
        symbol_select=lambda symbol, enable: symbol_ok,
        symbol_info_tick=lambda symbol: types.SimpleNamespace(
            bid=2650.10, ask=2650.14,
            time=int(datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc).timestamp()) + 2 * 3600),
        symbol_info=lambda symbol: types.SimpleNamespace(point=0.01),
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


def test_dashboard_renders_live_snapshot_in_myt():
    calls: list = []
    feed = MT5Feed(settings(), module=fake_module(calls))
    feed.connect()
    snap = build_snapshot(feed, settings(d1_bars=300),
                          now_utc=datetime(2026, 12, 24, 12, 30, tzinfo=timezone.utc))
    text = render(snap, settings())
    assert "MYT" in text
    assert "spread 4 pts" in text  # (2650.14 - 2650.10) / 0.01
    assert "next H1 close in" in text
    assert "NO SETUP" in text or "WARMING UP" in text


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
        assert "GOLD TRADE GUIDE" in page and 'http-equiv="refresh"' in page
        health = urllib.request.urlopen(base + "/health", timeout=5).read().decode()
        assert '"mt5_connected": true' in health
    finally:
        server.shutdown()
        server.server_close()
        monitor.close()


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
