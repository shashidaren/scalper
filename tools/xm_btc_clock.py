#!/usr/bin/env python3
"""Fail-closed XM BTCUSD broker-clock conversion for future dashboard integration.

This module is deliberately not wired to a view or alert. It has no default
broker timezone, does not infer historical DST, and consumes no files or MT5
connections. The caller must supply bounded, independently established offset
intervals for the *same server* and a validated XM history snapshot. A source
label is required but is not proof: verifying the source is the caller's job.
"""
import math
import time
from datetime import datetime, timezone

BAR_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


class ClockError(ValueError):
    """The broker-time conversion cannot be safely performed."""


def _integer(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ClockError(f"{label} must be an integer")
    return value


def validate_intervals(intervals):
    """Validate finite, bounded and unambiguous server-clock offset coverage.

    Each interval is [server_start, server_end), measured in the numeric
    broker-clock epoch encoding, and uses offset = broker clock minus UTC.
    Overlaps in either server time or their UTC projections are refused; gaps
    are allowed but no candle in or spanning a gap can be converted. This
    intentionally rejects ambiguous repeated hours at fall-back.
    """
    if not isinstance(intervals, (list, tuple)) or not intervals:
        raise ClockError("no verified broker-clock intervals provided")
    checked = []
    for entry in intervals:
        if not isinstance(entry, dict):
            raise ClockError("invalid broker-clock interval")
        start = _integer(entry.get("server_start"), "server_start")
        end = _integer(entry.get("server_end"), "server_end")
        offset = _integer(entry.get("offset_seconds"), "offset_seconds")
        source = entry.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ClockError("each clock interval requires a provenance label")
        if not (946684800 <= start < end <= 4102444800):
            raise ClockError("invalid or unbounded clock interval")
        if abs(offset) > 14 * 3600 or offset % 900:
            raise ClockError("invalid broker UTC offset")
        checked.append({"server_start": start, "server_end": end,
                        "offset_seconds": offset, "source": source.strip()})
    checked.sort(key=lambda x: x["server_start"])
    for left, right in zip(checked, checked[1:]):
        if left["server_end"] > right["server_start"]:
            raise ClockError("overlapping broker-clock intervals")
        if left["server_end"] - left["offset_seconds"] > right["server_start"] - right["offset_seconds"]:
            raise ClockError("clock intervals overlap or reverse in UTC")
    return checked


def convert_history(snapshot, intervals, *, now=None):
    """Convert an entire XM snapshot or raise ClockError; never trim or guess.

    Snapshot format is the result of `xm_quotes.read_btc_history`: it must
    already have passed its publisher-age, connection, symbol and OHLC checks.
    Preserve raw server time and tick volume, never label tick count exchange
    volume. Bars spanning a clock boundary are refused because their actual
    duration is not established. Native H4/D1 broker boundaries are preserved,
    not silently realigned to UTC days. Publisher freshness does not establish
    that market data is current, that timestamps are plausible, or that bars
    are closed. This is not a trading or signal API.
    """
    if not isinstance(snapshot, dict) or snapshot.get("available") is not True:
        raise ClockError("XM history snapshot unavailable")
    if snapshot.get("source") != "XM MT5" or snapshot.get("symbol") not in ("BTCUSD", "GOLD"):
        raise ClockError("wrong history source or symbol")
    published = snapshot.get("published_at")
    if isinstance(published, bool):
        raise ClockError("invalid publisher timestamp")
    try:
        published = float(published)
        now = time.time() if now is None else float(now)
    except (TypeError, ValueError, OverflowError):
        raise ClockError("invalid publisher timestamp") from None
    if not math.isfinite(published) or not math.isfinite(now) or not -2 <= now - published <= 90:
        raise ClockError("XM history publisher stale or clock inconsistent")
    tf = snapshot.get("tf")
    if tf not in BAR_SECONDS:
        raise ClockError("unsupported timeframe")
    bars = snapshot.get("bars")
    if not isinstance(bars, list) or not 2 <= len(bars) <= 300:
        raise ClockError("invalid history size")
    periods = validate_intervals(intervals)
    duration = BAR_SECONDS[tf]
    converted = []
    for bar in bars:
        if not isinstance(bar, dict):
            raise ClockError("invalid candle")
        stamp = _integer(bar.get("server_time"), "server_time")
        if stamp % 60:
            raise ClockError("candle timestamp is not minute-aligned")
        volume = _integer(bar.get("tick_volume"), "tick_volume")
        if volume < 0:
            raise ClockError("invalid tick volume")
        prices = {}
        for key in ("open", "high", "low", "close"):
            val = bar.get(key)
            if isinstance(val, bool):
                raise ClockError("invalid OHLC price")
            try:
                val = float(val)
            except (TypeError, ValueError, OverflowError):
                raise ClockError("invalid OHLC price") from None
            if not math.isfinite(val) or val <= 0:
                raise ClockError("invalid OHLC price")
            prices[key] = val
        if (prices["high"] < max(prices["open"], prices["close"])
                or prices["low"] > min(prices["open"], prices["close"])
                or prices["high"] < prices["low"]):
            raise ClockError("invalid OHLC range")
        match = next((p for p in periods if p["server_start"] <= stamp
                      and stamp + duration <= p["server_end"]), None)
        if match is None:
            raise ClockError("candle outside verified clock coverage or spans a boundary")
        utc = stamp - match["offset_seconds"]
        if converted and (stamp <= converted[-1]["server_time"] or utc <= converted[-1]["utc_epoch"]):
            raise ClockError("duplicate or non-monotonic candle time")
        try:
            label = datetime.fromtimestamp(utc, timezone.utc).strftime("%Y-%m-%d %H:%M")
        except (OSError, ValueError, OverflowError):
            raise ClockError("UTC timestamp out of range") from None
        converted.append({"time": label, "utc_epoch": utc, "server_time": stamp,
                          **prices, "tick_volume": volume})
    return {"source": "XM MT5", "symbol": snapshot["symbol"], "tf": tf,
            "time_basis": "UTC from supplied broker-clock intervals; verify provenance",
            "volume_basis": "XM broker tick count, not exchange volume", "bars": converted}
