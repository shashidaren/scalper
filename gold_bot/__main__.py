"""Entry point: ``python3 -m gold_bot`` starts the read-only GOLD guide.

Modes:
  (default)    live terminal screen
  --once       print one terminal screen and exit
  --web        serve the guide page on GOLD_WEB_HOST:GOLD_WEB_PORT
  --telegram-test     send the Telegram connection-test message and exit
  --telegram-current  send the current BUY/SELL ranges to Telegram and exit

Options: ``--host``/``--port`` override the web bind address, ``--env FILE``
reads settings from FILE instead of ./.env.

Exit codes: 0 normal, 2 configuration error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import ConfigError, load_settings
from .dashboard import run
from .web import serve


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, load settings, and start the chosen mode."""
    parser = argparse.ArgumentParser(prog="python3 -m gold_bot",
                                     description="Read-only live MT5 GOLD trade guide.")
    parser.add_argument("--web", action="store_true", help="serve the browser page")
    parser.add_argument("--once", action="store_true", help="print one terminal screen and exit")
    parser.add_argument("--host", default=None, help="web bind address (overrides GOLD_WEB_HOST)")
    parser.add_argument("--port", type=int, default=None, help="web port (overrides GOLD_WEB_PORT)")
    parser.add_argument("--telegram-test", action="store_true",
                        help="send the Telegram connection-test message and exit")
    parser.add_argument("--telegram-current", action="store_true",
                        help="send the current BUY/SELL ranges to Telegram and exit")
    parser.add_argument("--telegram-dry-run", action="store_true",
                        help="with --telegram-test/--telegram-current: print only")
    parser.add_argument("--env", type=Path, default=None, help="path to a .env file")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(dotenv_path=args.env)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.telegram_test or args.telegram_current:
        # Delegate to the telegram CLI so there is exactly one send path.
        from .telegram_notify import main as telegram_main

        argv = ["--test" if args.telegram_test else "--current"]
        if args.telegram_dry_run:
            argv.append("--dry-run")
        if args.env is not None:
            argv += ["--env", str(args.env)]
        return telegram_main(argv)
    if args.web:
        return serve(settings, host=args.host, port=args.port)
    return run(settings, once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
