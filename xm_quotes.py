"""Read-only local XM quote snapshot reader; never accesses MT5 or the network."""
import json
import math
import os
import time
from pathlib import Path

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
