"""python -m gold_bot [--host 0.0.0.0] [--port 8080] [--csv data/GOLD_M5.csv] [--autorun]"""
import argparse

from . import engine
from .server import serve


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="python -m gold_bot",
        description="Gold live trade-guide dashboard; MT5 feed is read-only.")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--csv", default=str(engine.DEFAULT_CSV))
    ap.add_argument("--balance", type=float, default=engine.DEFAULT_BALANCE,
                    help="starting dummy balance for the legacy simulator (USD)")
    ap.add_argument("--risk", type=float, default=engine.DEFAULT_RISK,
                    help="risk per trade in %% of balance")
    autorun = ap.add_mutually_exclusive_group()
    autorun.add_argument("--autorun", dest="autorun", action="store_true",
                         help="run the legacy CSV simulator at startup (not used by live dashboard)")
    autorun.add_argument("--no-autorun", dest="autorun", action="store_false",
                         help="disable the legacy CSV simulator (default)")
    ap.set_defaults(autorun=False)
    a = ap.parse_args()
    serve(a.host, a.port, a.csv, a.balance, a.risk, autorun=a.autorun)


if __name__ == "__main__":
    main()
