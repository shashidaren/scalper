"""Price feed. Reads the canonical CSV that sources.py (Yahoo/Stooq) or any
broker export writes, so nothing else cares where the bars came from.

Each bar is a dict: time (naive datetime, MT5 export clock), open, high,
low, close, volume (tick volume).
"""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CSV = ROOT / "data" / "GOLD_M5.csv"


def load_bars(path: str | Path = DEFAULT_CSV, limit: int | None = None) -> list[dict]:
    bars = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            bars.append({
                "time": datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S"),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["tick_volume"]),
            })
    bars.sort(key=lambda b: b["time"])
    return bars[-limit:] if limit else bars
