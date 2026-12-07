"""Command line.

  python -m scalper backtest [CSV] [--out out/trades.csv]
  python -m scalper levels   [CSV] [--sessions 5]
"""
from __future__ import annotations

import argparse
import os

import pandas as pd

from . import report
from .data import load_csv
from .strategy import build_profiles, run_backtest

DEFAULT_CSV = "data/GOLD_M5.csv"


def _backtest(args) -> None:
    df = load_csv(args.csv)
    trades = run_backtest(df)
    tf = report.trades_frame(trades)
    print(f"Data: {args.csv}  {df.index.min()} -> {df.index.max()}  ({len(df)} M5 bars)")
    print("NOTE: in-sample only. Rules were written before looking at results;")
    print("      any parameter change must be validated on fresh data.\n")
    if tf.empty:
        print("No trades.")
        return
    pd.set_option("display.width", 120)
    print(report.summarise(tf).round(3).to_string())
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    tf.to_csv(args.out, index=False)
    print(f"\nTrades written to {args.out}")


def _levels(args) -> None:
    df = load_csv(args.csv)
    profiles = build_profiles(df)
    keys = sorted(profiles, key=lambda k: k.split("|")[1])[-(args.sessions * 2):]
    for k in keys:
        p = profiles[k]
        print(f"{k:<18} POC {p.poc:>9.2f}  VAH {p.vah:>9.2f}  VAL {p.val:>9.2f}  "
              f"HVN {p.hvn}  LVN {p.lvn}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="scalper", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    bt = sub.add_parser("backtest", help="run the rules over a CSV")
    bt.add_argument("csv", nargs="?", default=DEFAULT_CSV)
    bt.add_argument("--out", default="out/trades.csv")
    bt.set_defaults(fn=_backtest)
    lv = sub.add_parser("levels", help="print recent session profiles")
    lv.add_argument("csv", nargs="?", default=DEFAULT_CSV)
    lv.add_argument("--sessions", type=int, default=5)
    lv.set_defaults(fn=_levels)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
