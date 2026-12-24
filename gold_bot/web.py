"""Read-only browser dashboard for the GOLD guide (standard library only).

Serves one small HTML page and a JSON snapshot of the same guide the terminal
shows. Runs in the same process as the MT5 reader (for example under Wine with
a Windows Python). One background thread reads MT5; request threads only read
the latest immutable snapshot, so MT5 is never called from two threads at once.

Routes
------
``/``             the dashboard (``templates/index.html``, no server-side templating)
``/static/...``   the vendored, same-origin Lightweight Charts browser asset
``/api/state``    the JSON payload the page polls every 2-5 seconds
``/health``       small JSON status for scripts and uptime checks
``/favicon.ico``  204, so browsers stop asking

Read-only by construction: this module imports no order function and has no
route that can change anything. The page renders values; it cannot trade.
The server binds to ``GOLD_WEB_HOST`` (default ``127.0.0.1``). Put a reverse
proxy with authentication in front of it before exposing it to a network.
"""

from __future__ import annotations

import json
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import Settings
from .dashboard import Monitor, error_snapshot
from .news_windows import load_from_settings
from .web_state import build_state

TEMPLATE_PATH = Path(__file__).with_name("templates") / "index.html"
STATIC_DIR = Path(__file__).with_name("static")
CHART_ASSET = STATIC_DIR / "lightweight-charts.standalone.production.js"
CHART_ROUTE = "/static/lightweight-charts.standalone.production.js"

# Keep the asset allow-list explicit: this is a read-only server and must not
# turn an arbitrary URL path into a file read below the package directory.
STATIC_ROUTES = {
    CHART_ROUTE: (CHART_ASSET, "application/javascript; charset=utf-8"),
}

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'"
)

_TEMPLATE_CACHE: dict[str, Any] = {"stamp": None, "text": ""}


def read_template(path: Path = TEMPLATE_PATH) -> str:
    """Return the dashboard HTML, re-reading it when the file changes."""
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return ("<!doctype html><title>GOLD TRADE GUIDE</title>"
                "<p>templates/index.html is missing from the install.</p>")
    if _TEMPLATE_CACHE["stamp"] != stamp:
        _TEMPLATE_CACHE["text"] = path.read_text(encoding="utf-8")
        _TEMPLATE_CACHE["stamp"] = stamp
    return _TEMPLATE_CACHE["text"]


def make_handler(monitor: Monitor, cfg: Settings) -> type[BaseHTTPRequestHandler]:
    """Build a request handler class bound to one monitor and settings."""

    class GuideHandler(BaseHTTPRequestHandler):
        server_version = "GoldReadOnlyGuide"
        sys_version = ""

        def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send(200, "text/html; charset=utf-8", read_template(),
                           extra={"Content-Security-Policy": CONTENT_SECURITY_POLICY})
            elif path in STATIC_ROUTES:
                asset, content_type = STATIC_ROUTES[path]
                try:
                    body = asset.read_bytes()
                except OSError:
                    self._send(404, "text/plain; charset=utf-8", "static asset not found")
                else:
                    self._send(200, content_type, body)
            elif path == "/api/state":
                self._send(200, "application/json; charset=utf-8",
                           json.dumps(self._state(), allow_nan=False))
            elif path == "/health":
                self._send(200, "application/json; charset=utf-8",
                           json.dumps(self._health(), allow_nan=False))
            elif path == "/favicon.ico":
                self._send(204, "image/x-icon", b"")
            else:
                self._send(404, "text/plain; charset=utf-8", "not found")

        # -- payloads --------------------------------------------------
        def _snapshot(self):
            snapshot = monitor.latest
            if snapshot is None:
                return error_snapshot(cfg, "waiting for the first MT5 read")
            return snapshot

        def _state(self) -> dict[str, Any]:
            try:
                return build_state(self._snapshot(), cfg, load_from_settings(cfg))
            except Exception as exc:  # keep the page alive and show the reason
                print(f"GOLD guide: cannot build /api/state: {exc}", file=sys.stderr)
                traceback.print_exc()
                return {
                    "ok": False,
                    "error": f"cannot build the dashboard state: {exc}",
                    "symbol": cfg.symbol,
                    "poll_seconds": max(2.0, min(5.0, float(cfg.poll_seconds))),
                }

        def _health(self) -> dict[str, Any]:
            snapshot = monitor.latest
            return {
                "ok": True,
                "read_only": True,
                "mt5_connected": bool(snapshot and snapshot.error is None),
                "last_error": snapshot.error if snapshot else "no read yet",
                "updated_utc": snapshot.now_utc.isoformat() if snapshot else None,
            }

        # -- plumbing ---------------------------------------------------
        def _send(self, status: int, content_type: str, body: str | bytes,
                  extra: dict[str, str] | None = None) -> None:
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # keep the console for the guide; errors surface on the page

    return GuideHandler


def serve(cfg: Settings, host: str | None = None, port: int | None = None,
          monitor: Monitor | None = None) -> int:
    """Start the background MT5 reader and the HTTP server. Blocks until Ctrl+C."""
    bind_host = host or cfg.web_host
    bind_port = port or cfg.web_port
    mon = monitor or Monitor(cfg)
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            mon.poll_once()
            stop.wait(cfg.poll_seconds)

    thread = threading.Thread(target=reader, name="mt5-reader", daemon=True)
    thread.start()
    server = ThreadingHTTPServer((bind_host, bind_port), make_handler(mon, cfg))
    print(f"GOLD guide: http://{bind_host}:{bind_port}/  (read-only, Ctrl+C to stop)",
          file=sys.stderr)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        thread.join(timeout=cfg.poll_seconds + 2)
        mon.close()
    return 0
