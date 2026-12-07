"""Load MT5-style M5/M1 CSV exports and label sessions in New York time."""
from __future__ import annotations

import numpy as np
import pandas as pd

# ASSUMPTION: MT5 CSV timestamps are UTC. If your broker's clock is different
# (e.g. UTC+2/+3 server time) change this so session times line up with ET.
SOURCE_TZ = "UTC"
NY_TZ = "America/New_York"

RTH_START = 9 * 60 + 30   # 09:30 ET
RTH_END = 16 * 60         # 16:00 ET
ON_START = 18 * 60        # 18:00 ET (overnight session opens)


def load_csv(path: str) -> pd.DataFrame:
    """Return OHLC + tick_volume + spread, indexed by tz-aware New York time."""
    df = pd.read_csv(path, parse_dates=["time"])
    df.index = df["time"].dt.tz_localize(SOURCE_TZ).dt.tz_convert(NY_TZ)
    df = df.drop(columns="time").sort_index()
    return df[["open", "high", "low", "close", "tick_volume", "spread"]].astype(
        {"open": float, "high": float, "low": float, "close": float,
         "tick_volume": float, "spread": float}
    )


def add_atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"],
         (df["high"] - prev_close).abs(),
         (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return tr.rolling(n).mean()


def label_sessions(index: pd.DatetimeIndex) -> np.ndarray:
    """Label each bar 'RTH|YYYY-MM-DD', 'ON|YYYY-MM-DD' or '' (16:00-18:00 gap).

    The overnight session that feeds RTH day D runs 18:00 on D-1 to 09:30 on D,
    so its key uses the RTH date it precedes.
    """
    tod = index.hour * 60 + index.minute
    overnight = tod >= ON_START
    day = index.normalize().tz_localize(None)
    day = day + pd.to_timedelta(overnight.astype(int), unit="D")
    rth = (tod >= RTH_START) & (tod < RTH_END)
    on = overnight | (tod < RTH_START)
    kind = np.where(rth, "RTH", np.where(on, "ON", ""))
    return np.array(
        [f"{k}|{d:%Y-%m-%d}" if k else "" for k, d in zip(kind, day)], dtype=object
    )
