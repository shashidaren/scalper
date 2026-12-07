"""Summary statistics for a list of backtest trades."""
from __future__ import annotations

import pandas as pd

from .strategy import Trade


def trades_frame(trades: list[Trade]) -> pd.DataFrame:
    rows = [{
        "date": t.date, "setup": t.setup, "side": t.side,
        "entry_time": t.entry_time, "entry": t.entry, "stop": t.stop,
        "target": t.target, "exit_time": t.exit_time, "exit": t.exit,
        "exit_reason": t.exit_reason, "cost": t.cost,
        "pnl": t.pnl, "r": t.r,
    } for t in trades]
    return pd.DataFrame(rows)


def summarise(df: pd.DataFrame) -> pd.DataFrame:
    def stats(g: pd.DataFrame) -> pd.Series:
        wins = g.loc[g.pnl > 0, "pnl"].sum()
        losses = -g.loc[g.pnl <= 0, "pnl"].sum()
        equity = g.pnl.cumsum()
        dd = (equity - equity.cummax()).min() if len(g) else 0.0
        return pd.Series({
            "trades": len(g),
            "win_rate": (g.pnl > 0).mean() if len(g) else float("nan"),
            "avg_R": g.r.mean() if len(g) else float("nan"),
            "net_points": g.pnl.sum() / 0.01 if len(g) else 0.0,
            "profit_factor": (wins / losses) if losses > 0 else float("nan"),
            "max_dd_points": dd / 0.01,
        })

    overall = stats(df).to_frame("ALL").T
    by_setup = df.groupby("setup").apply(stats, include_groups=False)
    return pd.concat([overall, by_setup])
