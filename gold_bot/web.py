"""Browser view of the same guide, served with the standard library only.

Runs in the same process as the MT5 reader (for example under Wine with a
Windows Python). One background thread reads MT5; request threads only read the
latest snapshot, so MT5 is never called from two threads at once.

Routes: ``/`` the guide page (auto-refresh), ``/health`` JSON status.
The server binds to ``GOLD_WEB_HOST`` (default 127.0.0.1). Put a reverse proxy
with authentication in front of it before exposing it to a network.
"""

from __future__ import annotations

import html
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .config import Settings
from .dashboard import Monitor, error_snapshot, render

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{refresh}">
<title>GOLD trade guide</title>
<style>
body {{ background:#0f1115; color:#e6e6e6; margin:0; padding:16px; }}
pre {{ font: 14px/1.45 ui-monospace, Menlo, Consolas, monospace; white-space: pre-wrap; }}
</style></head>
<body><pre>{body}</pre></body></html>
"""


def make_handler(monitor: Monitor, cfg: Settings) -> type[BaseHTTPRequestHandler]:
    """Build a request handler class bound to one monitor and settings."""
    refresh_seconds = max(2, int(round(cfg.poll_seconds)))

    class GuideHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                snapshot = monitor.latest or error_snapshot(
                    cfg, "waiting for the first MT5 read")
                body = html.escape(render(snapshot, cfg))
                self._send(200, "text/html; charset=utf-8",
                           PAGE.format(refresh=refresh_seconds, body=body))
            elif path == "/health":
                snapshot = monitor.latest
                payload: dict[str, Any] = {
                    "ok": True,
                    "mt5_connected": bool(snapshot and snapshot.error is None),
                    "last_error": snapshot.error if snapshot else "no read yet",
                    "updated_utc": snapshot.now_utc.isoformat() if snapshot else None,
                }
                self._send(200, "application/json", json.dumps(payload))
            else:
                self._send(404, "text/plain; charset=utf-8", "not found")

        def _send(self, status: int, content_type: str, text: str) -> None:
            data = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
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
    print(f"GOLD guide: http://{bind_host}:{bind_port}/  (Ctrl+C to stop)", file=sys.stderr)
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
