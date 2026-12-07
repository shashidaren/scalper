import numpy as np
import pandas as pd

from scalper.data import label_sessions, load_csv
from scalper.profile import build_profile
from scalper.strategy import run_backtest
from scalper.strategy import Trade

import pytest


def _bars(rows):
    idx = pd.date_range("2026-01-05 10:00", periods=len(rows), freq="5min", tz="America/New_York")
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close", "tick_volume"], index=idx)
    return df


def test_poc_and_value_area_on_known_profile():
    rows = []
    # heavy volume around 100.00-100.49, lighter above and below
    for lo, vol in [(99.0, 10), (99.5, 10), (100.0, 100), (100.5, 15), (101.0, 10)]:
        rows.append((lo + 0.25, lo + 0.49, lo, lo + 0.4, vol))
    p = build_profile(_bars(rows))
    assert p.poc == 100.25
    assert p.val <= 100.0 and p.vah >= 100.5
    assert p.val < p.poc < p.vah


def test_session_labels():
    idx = pd.to_datetime(["2026-01-06 10:00", "2026-01-06 17:00",
                          "2026-01-05 19:00", "2026-01-06 08:00"]).tz_localize("America/New_York")
    lab = label_sessions(idx)
    assert lab[0] == "RTH|2026-01-06"
    assert lab[1] == ""                      # 16:00-18:00 maintenance gap
    assert lab[2] == "ON|2026-01-06"         # overnight that feeds the 06th RTH
    assert lab[3] == "ON|2026-01-06"


def test_backtest_on_real_sample_is_sane():
    df = load_csv("data/GOLD_M5.csv")
    trades = run_backtest(df)
    assert trades, "expected at least one trade on the sample"
    for t in trades:
        assert t.risk > 0
        assert t.entry_time.hour * 60 + t.entry_time.minute >= 9 * 60 + 30
        assert t.exit_reason in {"stop", "target", "session_end"}
        if t.side == "long":
            assert t.stop < t.entry < t.target
        else:
            assert t.target < t.entry < t.stop
