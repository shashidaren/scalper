#!/usr/bin/env python3
"""Publish XM GOLD/BTCUSD bid/ask snapshots from Windows Python in the MT5 prefix.

Read-only market data only: no positions, orders, account credentials or engine
state. Initial ticks are UNKNOWN until a later tick is observed, so a freshly
started process cannot make an old terminal quote look live. Output belongs in
a private host directory, not the repo. See docs/xm_quote_feed.md.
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

SYMBOLS = ("GOLD", "BTCUSD")
MAX_QUIET_SECONDS = 30.0


def _number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) and value > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


class QuoteSampler:
    def __init__(self):
        self.previous = {}
        self.changed_at = {}

    def sample(self, mt5, now):
        terminal = mt5.terminal_info()
        account = mt5.account_info()
        connected = bool(terminal and terminal.connected and account
                         and str(account.company).strip().casefold() == "xm global limited")
        if not connected:
            self.previous.clear()
            self.changed_at.clear()
            return {"version": 1, "source": "XM MT5", "published_at": now,
                    "connected": False, "quotes": {},
                    "location": mt5_location.read_location(mt5)}
        quotes = {}
        for name in SYMBOLS:
            tick = mt5.symbol_info_tick(name)
            bid = _number(getattr(tick, "bid", None))
            ask = _number(getattr(tick, "ask", None))
            stamp = getattr(tick, "time_msc", None)
            if stamp is None:
                stamp = getattr(tick, "time", 0)
            try:
                stamp = int(stamp)
            except (ValueError, TypeError, OverflowError):
                stamp = 0
            if bid is None or ask is None or ask < bid or stamp <= 0:
                self.previous.pop(name, None)
                self.changed_at.pop(name, None)
                continue
            # A change of either the timestamp or the quote proves a subsequent
            # observation, not the age or timezone of the broker's tick itself.
            observation = (stamp, bid, ask)
            previous = self.previous.get(name)
            if previous is not None and observation != previous:
                self.changed_at[name] = now
            self.previous[name] = observation
            changed = self.changed_at.get(name)
            quotes[name] = {"bid": bid, "ask": ask, "last_change_at": changed}
        return {"version": 1, "source": "XM MT5", "published_at": now,
                "connected": True, "quotes": quotes,
                # Which terminal produced this, so a stated claim can be checked
                # instead of believed. Server/path only; never a login.
                "location": mt5_location.read_location(mt5)}


def atomic_write(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    fd, temp = tempfile.mkstemp(prefix=".xm-quotes-", suffix=".tmp", dir=parent)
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
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args()
    if not math.isfinite(args.interval) or not 1 <= args.interval <= 30:
        parser.error("interval must be between 1 and 30 seconds")
    import MetaTrader5 as mt5  # Windows package, only inside Wine
    sampler = QuoteSampler()
    # Fail closed immediately, including when initialization fails.
    atomic_write(args.out, {"version": 1, "source": "XM MT5", "published_at": time.time(),
                            "connected": False, "quotes": {}, "location": {}})
    if not mt5.initialize(timeout=10000):
        print("MT5 initialization failed:", mt5.last_error(), flush=True)
        return 1
    try:
        while True:
            atomic_write(args.out, sampler.sample(mt5, time.time()))
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
