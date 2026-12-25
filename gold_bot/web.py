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
``/api/asia-shadow`` GET today's Asian Shadow Audit (``?format=csv`` exports
                     the full log); POST records one observed shadow call
                     (``side`` BUY/SELL, optional ``entry_ref``) — audit
                     logging only, never a trade
``/health``       small JSON status for scripts and uptime checks
``/favicon.ico``  204, so browsers stop asking

Read-only by construction: this module imports no order function and has no
route that can trade. The single POST (``/api/asia-shadow``) only appends an
audit row to the local shadow log; the page renders values and cannot trade.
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
from urllib.parse import parse_qs, urlparse

from .asia_shadow import AsiaShadowStore
from .config import Settings
from .dashboard import Monitor, error_snapshot
from .news_windows import load_from_settings
from .telegram_notify import TelegramRangeWatcher
from .web_state import build_asia_shadow, build_state, record_shadow_call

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
    # The shadow store opens lazily on first shadow use, so a default
    # (disabled) install creates no database file at all.
    _store_box: dict[str, Any] = {"store": None}

    def shadow_store() -> AsiaShadowStore | None:
        if not cfg.asia_shadow_enabled:
            return None
        if _store_box["store"] is None:
            _store_box["store"] = AsiaShadowStore(cfg.asia_shadow_db_path)
        return _store_box["store"]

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
            elif path == "/api/asia-shadow":
                self._asia_shadow_get()
            elif path == "/health":
                self._send(200, "application/json; charset=utf-8",
                           json.dumps(self._health(), allow_nan=False))
            elif path == "/favicon.ico":
                self._send(204, "image/x-icon", b"")
            else:
                self._send(404, "text/plain; charset=utf-8", "not found")

        def do_POST(self) -> None:  # noqa: N802 (stdlib naming)
            path = self.path.split("?", 1)[0]
            if path != "/api/asia-shadow":
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            self._asia_shadow_post()

        # -- Asian Shadow Audit (audit logging only; never a trade) -----
        def _asia_shadow_get(self) -> None:
            query = parse_qs(urlparse(self.path).query)
            store = shadow_store()
            if query.get("format") == ["csv"]:
                if store is None:
                    self._send_json(403, {"ok": False,
                                          "error": "Asian Shadow Audit is disabled"})
                    return
                self._send(200, "text/csv; charset=utf-8", store.export_csv(),
                           extra={"Content-Disposition":
                                  'attachment; filename="asia_shadow_logs.csv"'})
                return
            self._send_json(200, self._shadow_payload())

        def _asia_shadow_post(self) -> None:
            store = shadow_store()
            if store is None:
                self._send_json(403, {"ok": False,
                                      "error": "Asian Shadow Audit is disabled "
                                               "(GOLD_ASIA_SHADOW_ENABLED=0)"})
                return
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 65536)
            except ValueError:
                length = 0
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else {}
            except (ValueError, UnicodeDecodeError):
                self._send_json(400, {"ok": False, "error": "body must be JSON"})
                return
            if not isinstance(payload, dict):
                self._send_json(400, {"ok": False, "error": "body must be a JSON object"})
                return
            side = str(payload.get("side") or "").strip().upper()
            if side not in ("BUY", "SELL"):
                self._send_json(400, {"ok": False,
                                      "error": "side must be BUY or SELL"})
                return
            entry_ref = payload.get("entry_ref")
            if entry_ref is not None:
                try:
                    entry_ref = float(entry_ref)
                except (TypeError, ValueError):
                    self._send_json(400, {"ok": False,
                                          "error": "entry_ref must be a number"})
                    return
                if not entry_ref > 0:
                    self._send_json(400, {"ok": False,
                                          "error": "entry_ref must be positive"})
                    return
            notes = payload.get("notes")
            notes = notes if isinstance(notes, str) else ""
            try:
                row, created, block = record_shadow_call(
                    self._snapshot(), cfg, store, side,
                    entry_ref=entry_ref, notes=notes)
            except ValueError as exc:  # caller error (after lock, stale tick, ...)
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:  # keep the page alive and show the reason
                print(f"GOLD guide: cannot record shadow call: {exc}", file=sys.stderr)
                traceback.print_exc()
                self._send_json(500, {"ok": False,
                                      "error": f"cannot record shadow call: {exc}"})
                return
            self._send_json(201 if created else 200, {
                "ok": True,
                "created": created,
                "deduped": not created,
                "entry": row,
                "asia_shadow": block,
            })

        def _shadow_payload(self) -> dict[str, Any]:
            try:
                return build_asia_shadow(self._snapshot(), cfg, shadow_store())
            except Exception as exc:
                print(f"GOLD guide: cannot build /api/asia-shadow: {exc}", file=sys.stderr)
                traceback.print_exc()
                return {"ok": False, "error": str(exc),
                        "enabled": bool(cfg.asia_shadow_enabled), "history": []}

        # -- payloads --------------------------------------------------
        def _snapshot(self):
            snapshot = monitor.latest
            if snapshot is None:
                return error_snapshot(cfg, "waiting for the first MT5 read")
            return snapshot

        def _state(self) -> dict[str, Any]:
            try:
                return build_state(self._snapshot(), cfg, load_from_settings(cfg),
                                   shadow_store=shadow_store())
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
                "telegram_alerts_enabled": bool(cfg.telegram_alerts_enabled),
                "telegram_configured": bool(cfg.telegram_bot_token
                                            and cfg.telegram_chat_id),
                "last_error": snapshot.error if snapshot else "no read yet",
                "updated_utc": snapshot.now_utc.isoformat() if snapshot else None,
            }

        # -- plumbing ---------------------------------------------------
        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            self._send(status, "application/json; charset=utf-8",
                       json.dumps(payload, allow_nan=False))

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
    # Optional Telegram range watcher: the reader thread offers each fresh
    # snapshot to the watcher, which messages the chat only when the
    # confirmed BUY/SELL ranges actually change (deduplicated). This is a
    # server-to-Telegram notification, not a web route, and it can never
    # place an order — the routes above stay read-only.
    watcher = TelegramRangeWatcher(cfg) if cfg.telegram_alerts_enabled else None
    if watcher is not None and not watcher.enabled:
        watcher = None

    def reader() -> None:
        while not stop.is_set():
            snapshot = mon.poll_once()
            if watcher is not None:
                try:
                    watcher.observe_snapshot(snapshot, cfg)
                except Exception as exc:  # noqa: BLE001 — alerts must never kill the reader
                    print(f"GOLD guide: Telegram watch skipped: {exc}", file=sys.stderr)
            stop.wait(cfg.poll_seconds)

    thread = threading.Thread(target=reader, name="mt5-reader", daemon=True)
    thread.start()
    server = ThreadingHTTPServer((bind_host, bind_port), make_handler(mon, cfg))
    print(f"GOLD guide: http://{bind_host}:{bind_port}/  (read-only, Ctrl+C to stop)",
          file=sys.stderr)
    if watcher is not None:
        print("GOLD guide: Telegram BUY/SELL range alerts ON "
              "(read-only notifications, no orders)", file=sys.stderr)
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
