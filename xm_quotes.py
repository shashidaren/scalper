"""Read-only local XM quote snapshot reader; never accesses MT5 or the network."""
import json
import math
import os
import time
from pathlib import Path
from datetime import datetime, timezone

DEFAULT_PATH = "/var/lib/scalper-mt5/xm-quotes.json"
SYMBOLS = ("GOLD", "BTCUSD")
MAX_AGE = 30.0


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError, OverflowError):
        return None


def read_snapshot(path=None, now=None):
    """Return only validated market fields. A stale writer never looks live."""
    now = time.time() if now is None else float(now)
    result = {"source": "XM MT5", "connected": False,
              "error": "XM quote feed unavailable", "quotes": {}}
    try:
        with Path(path or os.environ.get("XM_QUOTES_FILE", DEFAULT_PATH)).open(encoding="utf-8") as f:
            raw = f.read(16385)
        if len(raw) > 16384:
            return result
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("version") != 1 or data.get("source") != "XM MT5":
            return result
        published = _number(data.get("published_at"))
        if published is None or not -2 <= now - published <= MAX_AGE:
            result["error"] = "XM quote feed is stale or clock is inconsistent"
            return result
        if data.get("connected") is not True:
            result["error"] = "XM terminal disconnected or wrong broker"
            return result
        quotes = data.get("quotes")
        if not isinstance(quotes, dict):
            return result
        result.update(connected=True, error=None)
        for name in SYMBOLS:
            row = quotes.get(name)
            if not isinstance(row, dict):
                result["quotes"][name] = {"status": "unavailable"}
                continue
            bid, ask = _number(row.get("bid")), _number(row.get("ask"))
            if bid is None or ask is None or bid <= 0 or ask < bid:
                result["quotes"][name] = {"status": "unavailable"}
                continue
            changed = _number(row.get("last_change_at"))
            status, age = "waiting for an update", None
            if changed is not None:
                age = now - changed
                if changed > published + 2 or age < -2:
                    status, age = "clock inconsistent", None
                elif age <= MAX_AGE:
                    status = "recently changed"
                else:
                    status = "stale"
            result["quotes"][name] = {"bid": bid, "ask": ask,
                                      "status": status, "seconds_since_change": age}
        return result
    except (OSError, ValueError, TypeError, UnicodeError):
        return result

BTC_HISTORY_PATH = "/var/lib/scalper-mt5/xm-btc-history.json"
BTC_HISTORY_FRAMES = ("5m", "15m", "1h", "4h", "1d")
BTC_HISTORY_MAX_AGE = 90.0


def read_btc_history(tf, path=None, now=None):
    """Return labelled broker-clock bars; never infer UTC or use a fallback."""
    result = {"source": "XM MT5", "symbol": "BTCUSD", "tf": tf,
              "available": False, "error": "XM candle snapshot unavailable", "bars": []}
    if tf not in BTC_HISTORY_FRAMES:
        result["error"] = "Unsupported timeframe"
        return result
    now = time.time() if now is None else float(now)
    try:
        with Path(path or os.environ.get("XM_BTC_HISTORY_FILE", BTC_HISTORY_PATH)).open(encoding="utf-8") as f:
            raw = f.read(524289)
        if len(raw) > 524288:
            return result
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("version") != 1
                or data.get("source") != "XM MT5" or data.get("symbol") != "BTCUSD"):
            return result
        stamp = _number(data.get("published_at"))
        if stamp is None or not -2 <= now - stamp <= BTC_HISTORY_MAX_AGE:
            result["error"] = "XM candle publisher stale or host clock inconsistent"
            return result
        if data.get("connected") is not True:
            result["error"] = "XM terminal disconnected or wrong broker"
            return result
        frames = data.get("frames")
        rows = frames.get(tf) if isinstance(frames, dict) else None
        if not isinstance(rows, list) or not 2 <= len(rows) <= 300:
            result["error"] = "XM candles unavailable for this timeframe"
            return result
        bars = []
        for row in rows:
            if not isinstance(row, dict):
                return result
            server = row.get("server_time")
            vol = row.get("tick_volume")
            if (isinstance(server, bool) or not isinstance(server, int)
                    or not 946684800 <= server <= 4102444800
                    or isinstance(vol, bool) or not isinstance(vol, int) or vol < 0):
                return result
            prices = {k: _number(row.get(k)) for k in ("open", "high", "low", "close")}
            if (any(v is None or v <= 0 for v in prices.values())
                    or prices["high"] < max(prices["open"], prices["close"])
                    or prices["low"] > min(prices["open"], prices["close"])
                    or prices["low"] > prices["high"]
                    or (bars and server <= bars[-1]["server_time"])):
                return result
            # Decoding the numeric clock label with UTC avoids host timezone
            # conversion; the resulting text is broker time, NOT UTC.
            label = datetime.fromtimestamp(server, timezone.utc).strftime("%Y-%m-%d %H:%M")
            bars.append({"server_time": server, "broker_time": label,
                         **prices, "tick_volume": vol})
        result.update(available=True, error=None, bars=bars,
                      published_at=stamp, publisher_age_seconds=max(0.0, now - stamp),
                      time_basis="Broker server clock; UTC offset and historical DST rules not verified")
        return result
    except (OSError, ValueError, TypeError, UnicodeError, OverflowError):
        return result
