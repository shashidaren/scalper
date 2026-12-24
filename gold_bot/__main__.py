"""Entry point: ``python3 -m gold_bot`` starts the read-only GOLD dashboard.

Options:
  --once       print one screen and exit (useful for logs and checks)
  --env FILE   read settings from FILE instead of ./.env

Exit codes: 0 normal, 2 configuration error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import ConfigError, load_settings
from .dashboard import run


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, load settings, and run the dashboard."""
    parser = argparse.ArgumentParser(prog="python3 -m gold_bot",
                                     description="Read-only live MT5 GOLD trade guide.")
    parser.add_argument("--once", action="store_true", help="print one screen and exit")
    parser.add_argument("--env", type=Path, default=None, help="path to a .env file")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(dotenv_path=args.env)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    return run(settings, once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
