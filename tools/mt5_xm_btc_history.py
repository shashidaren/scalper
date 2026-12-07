#!/usr/bin/env python3
"""Publish an observational XM BTCUSD candle snapshot from the MT5 Wine prefix.

No trading, positions, orders, account IDs, engine state or public feeds. MT5
bar timestamps are preserved as raw broker-clock values, NOT assumed UTC. This
snapshot is only for a labelled inspection view, not strategy or consensus.
"""
import argparse
import json
import math
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mt5_location  # noqa: E402  (sibling helper; no package needed)

SYMBOL = "BTCUSD"
GOLD_SYMBOL = "GOLD"
FRAMES = {"5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15", "1h": "TIMEFRAME_H1",
          "4h": "TIMEFRAME_H4", "1d": "TIMEFRAME_D1"}
# The GOLD page reads native M1 for the 1m/2m/3m/4m block; the other bars feed
# 5m/15m/1h/1D native frames. H4 is derived by the page from 1h.
GOLD_FRAMES = {"1m": "TIMEFRAME_M1", "5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15",
               "1h": "TIMEFRAME_H1", "1d": "TIMEFRAME_D1"}
COUNT = 300


def _bar(row):
    try:
        stamp = int(row["time"])
        values = {k: float(row[k]) for k in ("open", "high", "low", "close")}
        volume = int(row["tick_volume"])
        if (stamp <= 0 or not all(math.isfinite(v) and v > 0 for v in values.values())
                or values["high"] < max(values["open"], values["close"])
                or values["low"] > min(values["open"], values["close"])
                or values["low"] > values["high"] or volume < 0):
            return None
        return {"server_time": stamp, **values, "tick_volume": volume}
    except (TypeError, ValueError, OverflowError, KeyError, IndexError):
        return None


def sample_symbol(mt5, symbol, frames_map, now=None):
    """Candles for one symbol; a disconnected terminal publishes connected:false."""
    terminal, account = mt5.terminal_info(), mt5.account_info()
    connected = bool(terminal and terminal.connected and account
                     and str(account.company).strip().casefold() == "xm global limited")
    frames = {}
    if connected:
        for tf, constant in frames_map.items():
            try:
                rates = mt5.copy_rates_from_pos(symbol, getattr(mt5, constant), 0, COUNT)
                if rates is None:
                    continue
                bars = [_bar(row) for row in rates]
                # Never repair, reorder or silently discard malformed data.
                if not 2 <= len(bars) <= COUNT or any(b is None for b in bars):
                    continue
                if any(a["server_time"] >= b["server_time"] for a, b in zip(bars, bars[1:])):
                    continue
                frames[tf] = bars
            except (AttributeError, RuntimeError, ValueError, TypeError, OverflowError):
                continue
    return {"version": 1, "source": "XM MT5", "symbol": symbol,
            "published_at": time.time() if now is None else now,
            "connected": connected, "frames": frames,
            # Identity of the producing terminal (server/path, never a login).
            "location": mt5_location.read_location(mt5)}


def sample(mt5, now=None):
    return sample_symbol(mt5, SYMBOL, FRAMES, now=now)


def sample_gold(mt5, now=None):
    return sample_symbol(mt5, GOLD_SYMBOL, GOLD_FRAMES, now=now)


def atomic_write(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    prefix = ".xm-gold-history-" if data.get("symbol") == GOLD_SYMBOL else ".xm-btc-history-"
    fd, temp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, allow_nan=False, separators=(",", ":"))
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="private JSON snapshot path")
    parser.add_argument("--gold-out", default="/var/lib/scalper-mt5/xm-gold-history.json",
                        help="GOLD candles snapshot path (default: alongside the BTCUSD one)")
    parser.add_argument("--interval", type=float, default=30.0)
    args = parser.parse_args()
    if not math.isfinite(args.interval) or not 5 <= args.interval <= 60:
        parser.error("interval must be between 5 and 60 seconds")
    import MetaTrader5 as mt5  # Windows package, loaded only inside Wine
    atomic_write(args.out, {"version": 1, "source": "XM MT5", "symbol": SYMBOL,
                            "published_at": time.time(), "connected": False, "frames": {},
                            "location": {}})
    atomic_write(args.gold_out, {"version": 1, "source": "XM MT5", "symbol": GOLD_SYMBOL,
                                 "published_at": time.time(), "connected": False,
                                 "frames": {}, "location": {}})
    if not mt5.initialize(timeout=10000):
        print("MT5 initialization failed:", mt5.last_error(), flush=True)
        return 1
    # Say which terminal this is once, so a publish that cannot be attributed is
    # obvious in the log instead of showing up later as a bare None.
    try:
        initial = sample(mt5)
        gold = sample_gold(mt5)
        where = mt5_location.describe(initial.get("location") or {})
        print(f"publishing BTCUSD candles as: {where} -> {args.out}", flush=True)
        print(f"publishing GOLD candles as: {where} -> {args.gold_out}", flush=True)
        atomic_write(args.out, initial)
        atomic_write(args.gold_out, gold)
    except Exception as exc:                                   # noqa: BLE001
        print(f"WARN: could not stamp identity at startup: {exc}", flush=True)
    try:
        while True:
            atomic_write(args.out, sample(mt5))
            atomic_write(args.gold_out, sample_gold(mt5))
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
