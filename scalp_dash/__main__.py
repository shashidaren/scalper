"""python -m scalp_dash [--host 0.0.0.0] [--port 8080] [--csv data/GOLD_M5.csv]"""
import argparse

from . import feed
from .server import serve


def main() -> None:
    ap = argparse.ArgumentParser(prog="scalp_dash")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--csv", default=str(feed.DEFAULT_CSV))
    a = ap.parse_args()
    serve(a.host, a.port, a.csv)


if __name__ == "__main__":
    main()
