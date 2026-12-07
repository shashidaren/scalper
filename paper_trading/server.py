"""HTTP server for the paper desk (standard library only).

  GET  /                 the desk page
  GET  /api/state        full replay state (bars window, signals, equity…)
  POST /api/control      {action: step|play|pause|speed|reset|auto, value}
  POST /api/order        {side: buy|sell, stop, targets?, note?} or {action: close}

The server never advances bars on its own: the browser drives `step` at
whichever speed is selected, so replay and rendering stay in lock-step.
"""
from __future__ import annotations

import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from scalp_dash import entries, levels

from . import engine

STATIC = Path(__file__).resolve().parent / "static"
WINDOW = 320          # bars sent to the browser
EQUITY_MAX = 600      # downsampled equity points


class Desk:
    """Shared replay state behind one lock."""

    def __init__(self, csv_path: str, balance: float, risk_pct: float):
        self.csv_path = csv_path
        self.bars = engine.load_bars(csv_path)
        self.lock = threading.Lock()
        self.speed = 4
        self.playing = False
        self.build(balance, risk_pct)

    def build(self, balance: float, risk_pct: float) -> None:
        self.broker = engine.Broker(self.bars, balance=balance,
                                    risk_pct=risk_pct)
        # seed signal markers for the visible window once
        lo = max(entries.WARMUP, 0)
        for i in range(lo, min(WINDOW, len(self.bars))):
            self.broker.signals.setdefault(
                i, entries.signals_at(self.bars, i))
        self.broker.step(1)          # show the first bar immediately

    # ---------------------------------------------------------- payload

    def state(self) -> dict:
        b = self.broker
        i = b.i
        lo = max(0, i - WINDOW + 1)
        bars = []
        for j in range(lo, i + 1):
            x = self.bars[j]
            d = {"t": x["time"].strftime("%m-%d %H:%M"), "o": x["open"],
                 "h": x["high"], "l": x["low"], "c": x["close"],
                 "v": x["volume"]}
            sigs = b.signals.get(j)
            if sigs:
                d["s"] = [{"k": s["kind"], "d": s["direction"],
                           "c": s["confidence"]} for s in sigs]
            bars.append(d)

        # signal cards: latest few in the window
        cards = []
        for j in range(i, max(lo - 1, entries.WARMUP), -1):
            for s in b.signals.get(j, []):
                cards.append({k: s[k] for k in
                              ("kind", "direction", "entry", "stop", "targets",
                               "rr", "confidence", "reasons", "time")})
            if len(cards) >= 4:
                break

        curve = b.equity_curve[-EQUITY_MAX:]
        pos = None
        if b.position:
            p = b.position
            risk = abs(p.entry - p.stop0)
            pos = {"side": p.side, "qty": p.qty, "entry": p.entry,
                   "stop": p.stop, "stop0": p.stop0, "t1": p.t1, "t2": p.t2,
                   "opened_at": p.opened_at, "kind": p.kind, "note": p.note,
                   "took_t1": p.took_t1,
                   "pnl": round(b.unrealized(), 2),
                   "r": round((b.unrealized() / (risk * p.qty)) if risk else 0, 2)}

        prof = None
        if i >= 0:
            p = levels.profile(
                self.bars[max(0, i - entries.PROFILE_N + 1): i + 1])
            if p:
                vwap, _ = entries.session_vwap(self.bars, i)
                prof = {"poc": p["poc"], "vah": p["vah"], "val": p["val"],
                        "vwap": round(vwap, 2) if vwap else None}

        # suggested SL/TP for the manual buy/sell buttons (1.5 x ATR)
        suggest = None
        if i >= entries.ATR_N:
            atr = entries._atr(self.bars[max(0, i - entries.ATR_N): i + 1])
            if atr and b.price:
                d = 1.5 * atr
                suggest = {
                    "long": {"stop": round(b.price - d, 2),
                             "targets": [round(b.price + 1.5 * d, 2),
                                         round(b.price + 2.5 * d, 2)]},
                    "short": {"stop": round(b.price + d, 2),
                              "targets": [round(b.price - 1.5 * d, 2),
                                          round(b.price - 2.5 * d, 2)]},
                    "atr": round(atr, 2),
                }

        return {
            "bars": bars,
            "suggest": suggest,
            "idx": i,
            "total": len(self.bars),
            "clock": self.bars[i]["time"].isoformat() if i >= 0 else None,
            "price": b.price,
            "spread": round(self.bars[i]["spread"], 2) if i >= 0 else None,
            "signals": cards,
            "position": pos,
            "equity_curve": [[t, e] for t, e in curve],
            "stats": b.stats(),
            "trades": [{k: getattr(t, k) for k in
                        ("side", "qty", "entry", "exit", "pnl", "r",
                         "closed_at", "how", "kind")}
                       for t in b.trades[-40:]][::-1],
            "log": b.log[-30:][::-1],
            "profile": prof,
            "cfg": {"auto": b.auto, "threshold": b.threshold,
                    "risk_pct": b.risk_pct, "balance0": b.balance0,
                    "speed": self.speed, "playing": self.playing,
                    "csv": self.csv_path},
        }

    # ---------------------------------------------------------- actions

    def control(self, body: dict) -> dict:
        with self.lock:
            action = body.get("action", "")
            value = body.get("value")
            if action == "step":
                self.broker.step(int(value or 1))
            elif action == "play":
                self.playing = True
            elif action == "pause":
                self.playing = False
            elif action == "speed":
                self.speed = max(1, min(60, int(value or 4)))
            elif action == "auto":
                self.broker.auto = bool(value)
            elif action == "risk":
                self.broker.risk_pct = max(0.1, min(5.0, float(value or 1.0)))
            elif action == "threshold":
                self.broker.threshold = max(40, min(92, int(value or 70)))
            elif action == "reset":
                bal = self.broker.balance0
                risk = self.broker.risk_pct
                auto = self.broker.auto
                thr = self.broker.threshold
                self.build(bal, risk)
                self.broker.auto = auto
                self.broker.threshold = thr
                self.playing = False
            return self.state()

    def order(self, body: dict) -> dict:
        with self.lock:
            if body.get("action") == "close":
                ev = self.broker.close()
            else:
                side = "long" if body.get("side") in ("buy", "long") else "short"
                stop = float(body["stop"])
                targets = body.get("targets")
                targets = [float(targets[0]), float(targets[1])] if targets else None
                ev = self.broker.open(side, stop, targets,
                                      kind=body.get("kind", "manual"),
                                      note=body.get("note", ""))
            errs = [e for e in ev if e.get("kind") == "error"]
            if errs:
                return {"error": errs[0]["text"]}
            return self.state()


class Handler(SimpleHTTPRequestHandler):
    desk: Desk = None  # type: ignore[assignment]

    def _json(self, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/state":
            self._json(self.desk.state())
            return
        if path == "/":
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            body = {}
        try:
            if path == "/api/control":
                self._json(self.desk.control(body))
            elif path == "/api/order":
                self._json(self.desk.order(body))
            else:
                self.send_error(404)
        except (KeyError, ValueError, TypeError) as e:
            self._json({"error": str(e)})

    def log_message(self, fmt, *args):
        pass


def serve(host: str, port: int, csv_path: str, balance: float,
          risk_pct: float) -> None:
    Handler.desk = Desk(csv_path, balance, risk_pct)
    handler = partial(Handler, directory=str(STATIC))
    httpd = ThreadingHTTPServer((host, port), handler)
    print(f"Paper desk on http://{host}:{port}  "
          f"(replaying {csv_path}, {len(Handler.desk.bars)} bars)", flush=True)
    httpd.serve_forever()
