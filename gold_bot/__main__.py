"""python -m gold_bot [--host 0.0.0.0] [--port 8080] [--csv data/GOLD_M5.csv] [--no-autorun]"""
import argparse

from . import engine
from .server import serve


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="python -m gold_bot",
        description="Gold scalping bot: $200 dummy, auto-scalps, records W/L.")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--csv", default=str(engine.DEFAULT_CSV))
    ap.add_argument("--balance", type=float, default=engine.DEFAULT_BALANCE,
                    help="starting dummy balance (USD)")
    ap.add_argument("--risk", type=float, default=engine.DEFAULT_RISK,
                    help="risk per trade in %% of balance")
    ap.add_argument("--no-autorun", action="store_true",
                    help="do not run the full backtest on start-up "
                         "(default: run it, so the dashboard is populated)")
    a = ap.parse_args()
    serve(a.host, a.port, a.csv, a.balance, a.risk, autorun=not a.no_autorun)


if __name__ == "__main__":
    main()
