"""python -m paper_trading [--host 0.0.0.0] [--port 8080] [--csv data/GOLD_M5.csv]"""
import argparse

from . import engine
from .server import serve


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="python -m paper_trading",
        description="Dummy trading desk: replay gold bars, add entries, no risk.")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--csv", default=str(engine.DEFAULT_CSV))
    ap.add_argument("--balance", type=float, default=10_000.0,
                    help="starting dummy balance (USD)")
    ap.add_argument("--risk", type=float, default=1.0,
                    help="risk per trade in %% of balance")
    a = ap.parse_args()
    serve(a.host, a.port, a.csv, a.balance, a.risk)


if __name__ == "__main__":
    main()
