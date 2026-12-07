"""Tiny dashboard server (standard library only).

  GET /            the dashboard page
  GET /api/bars    last N bars + session levels + bias (JSON)
"""
from __future__ import annotations

import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from . import feed, levels

STATIC = Path(__file__).resolve().parent / "static"


def api_payload(csv_path: str, n: int) -> dict:
    all_bars = feed.load_bars(csv_path)
    recent = all_bars[-n:]
    return {
        "source": str(csv_path),
        "bars": [{"time": b["time"].isoformat(), "open": b["open"], "high": b["high"],
                  "low": b["low"], "close": b["close"], "volume": b["volume"]}
                 for b in recent],
        **levels.summary(all_bars),
    }


class Handler(SimpleHTTPRequestHandler):
    csv_path: str = str(feed.DEFAULT_CSV)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/bars":
            q = parse_qs(url.query)
            n = int(q.get("n", ["200"])[0])
            n = max(20, min(n, 2000))
            body = json.dumps(api_payload(self.csv_path, n)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()

    def log_message(self, fmt, *args):  # keep the console quiet
        pass


def serve(host: str, port: int, csv_path: str) -> None:
    Handler.csv_path = csv_path
    handler = partial(Handler, directory=str(STATIC))
    httpd = ThreadingHTTPServer((host, port), handler)
    print(f"Scalping dashboard on http://{host}:{port}  (data: {csv_path})", flush=True)
    httpd.serve_forever()
