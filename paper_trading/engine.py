"""Dummy-trading engine: replay gold M5 bars through a simulated broker.

Deliberately separate from `scalp_dash` (which stays read-only): nothing
here touches a real venue. Fills are pessimistic on purpose --

  market buys fill at close + spread/2, sells at close - spread/2,
  plus 0.05 slippage; stop exits pay another 0.10 adverse slippage;
  if a bar opens through your stop you are filled at the open (gap).

Position management is the professional default: 50% off at 1.5R with the
stop moved to breakeven, the rest at 2.5R. Every trade is scored in R.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

from scalp_dash import entries

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CSV = ROOT / "data" / "GOLD_M5.csv"

MKT_SLIP = 0.05
STOP_SLIP = 0.10
MIN_QTY = 0.1          # ounces
PARTIAL_AT = 0.50      # take half at t1
AUTO_COOLDOWN = 2      # bars between automatic entries


def load_bars(path: str | Path = DEFAULT_CSV) -> list[dict]:
    """Same CSV as the dashboard, but spread is kept (points -> USD)."""
    bars = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            spread_pts = float(r.get("spread") or 0)
            bars.append({
                "time": datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S"),
                "open": float(r["open"]), "high": float(r["high"]),
                "low": float(r["low"]), "close": float(r["close"]),
                "volume": float(r["tick_volume"]),
                "spread": spread_pts / 100.0 or 0.30,   # XAUUSD point = 0.01
            })
    bars.sort(key=lambda b: b["time"])
    return bars


def size_ounces(balance: float, risk_pct: float, stop_distance: float) -> float:
    return entries.position_size(balance, risk_pct, stop_distance)


@dataclass
class Trade:
    side: str              # "long" | "short"
    qty: float
    entry: float
    exit: float
    pnl: float
    r: float
    opened_at: str
    closed_at: str
    how: str               # stop | t1 | t2 | manual
    kind: str              # signal kind or "manual"
    stop0: float


@dataclass
class Position:
    side: str
    qty: float
    entry: float
    stop: float
    stop0: float           # original stop (R is measured from this)
    t1: float
    t2: float
    opened_at: str
    kind: str
    note: str
    took_t1: bool = False
    events: list = field(default_factory=list)


class Broker:
    def __init__(self, bars: list[dict], balance: float = 10_000.0,
                 risk_pct: float = 1.0, auto: bool = False,
                 threshold: int = 70):
        self.bars = bars
        self.balance0 = balance
        self.balance = balance
        self.risk_pct = risk_pct
        self.auto = auto
        self.threshold = threshold
        self.i = -1                       # last processed bar index
        self.position: Position | None = None
        self.trades: list[Trade] = []
        self.equity_curve: list[tuple[str, float]] = []
        self.log: list[dict] = []
        self.signals: dict[int, list[dict]] = {}   # bar idx -> signals
        self._last_auto = -10

    # ------------------------------------------------------------ price

    @property
    def bar(self) -> dict | None:
        return self.bars[self.i] if self.i >= 0 else None

    @property
    def price(self) -> float | None:
        return self.bar["close"] if self.bar else None

    def _spread(self) -> float:
        return self.bar["spread"] if self.bar else 0.30

    def unrealized(self) -> float:
        p, px = self.position, self.price
        if not p or px is None:
            return 0.0
        bid = px - self._spread() / 2
        return (bid - p.entry) * p.qty if p.side == "long" \
            else (p.entry - bid) * p.qty

    @property
    def equity(self) -> float:
        return self.balance + self.unrealized()

    # ------------------------------------------------------------ replay

    def step(self, n: int = 1) -> list[dict]:
        """Advance `n` bars; returns new events (fills, auto-entries)."""
        out: list[dict] = []
        for _ in range(n):
            if self.i + 1 >= len(self.bars):
                break
            self.i += 1
            out.extend(self._on_bar())
            self.equity_curve.append(
                (self.bars[self.i]["time"].isoformat(), round(self.equity, 2)))
        return out

    def _on_bar(self) -> list[dict]:
        ev: list[dict] = []
        b, p = self.bars[self.i], self.position
        if p:
            ev.extend(self._manage(b, p))
        # signals for this bar (cached)
        if self.i not in self.signals:
            self.signals[self.i] = entries.signals_at(self.bars, self.i)
        if self.auto and not self.position and self.i - self._last_auto >= AUTO_COOLDOWN:
            best = max(self.signals[self.i], key=lambda s: s["confidence"],
                       default=None)
            if best and best["confidence"] >= self.threshold:
                ev.extend(self.open(best["direction"],
                                    stop=best["stop"], targets=best["targets"],
                                    kind=best["kind"],
                                    note=f"{best['confidence']}% · {best['reasons'][0]}"))
                self._last_auto = self.i
        return ev

    def _manage(self, b: dict, p: Position) -> list[dict]:
        """Check SL / T1 / T2 against the bar. Stop is checked first."""
        long = p.side == "long"
        ev: list[dict] = []
        stop_hit = (b["low"] <= p.stop) if long else (b["high"] >= p.stop)
        if stop_hit:
            fill = p.stop if (b["open"] >= p.stop if long else b["open"] <= p.stop) \
                else b["open"]
            fill = fill - STOP_SLIP if long else fill + STOP_SLIP
            ev += self._close(fill, "stop")
            return ev
        t1_hit = (b["high"] >= p.t1) if long else (b["low"] <= p.t1)
        if t1_hit and not p.took_t1:
            fill = p.t1 if (b["open"] <= p.t1 if long else b["open"] >= p.t1) \
                else b["open"]
            half = round(p.qty * PARTIAL_AT, 1)
            if half >= MIN_QTY and p.qty - half >= MIN_QTY:
                ev += self._realize(p, fill, half, "t1")
                p.qty = round(p.qty - half, 1)
                p.took_t1 = True
                p.stop = p.entry            # breakeven on the runner
                p.events.append("t1")
                self._say(f"T1 {fill:.2f} · half off, stop to breakeven")
            else:
                ev += self._close(fill, "t1")
                return ev
        t2_hit = (b["high"] >= p.t2) if long else (b["low"] <= p.t2)
        if t2_hit:
            fill = p.t2 if (b["open"] <= p.t2 if long else b["open"] >= p.t2) \
                else b["open"]
            ev += self._close(fill, "t2")
        return ev

    # ------------------------------------------------------------ orders

    def open(self, side: str, stop: float, targets: list[float] | None = None,
             qty: float | None = None, kind: str = "manual",
             note: str = "") -> list[dict]:
        if self.position:
            return [{"kind": "error", "text": "already in a position"}]
        if self.price is None:
            return [{"kind": "error", "text": "no bar processed yet — step first"}]
        long = side in ("long", "buy", "buy_limit")
        sgn = 1.0 if long else -1.0
        sp = self._spread() / 2
        entry = self.price + sp if long else self.price - sp
        if sgn * (entry - stop) <= 0:
            return [{"kind": "error",
                     "text": "stop must be on the loss side of the entry"}]
        dist = sgn * (entry - stop)        # always > 0 after the check
        qty = qty or size_ounces(self.balance, self.risk_pct, dist)
        if qty < MIN_QTY:
            return [{"kind": "error", "text": "size below minimum 0.1 oz"}]
        if targets and sgn * (targets[0] - entry) > 0 \
                and sgn * (targets[1] - targets[0]) > 0:
            t1, t2 = targets[0], targets[1]
        else:
            t1 = entry + sgn * entries.T1_R * dist
            t2 = entry + sgn * entries.T2_R * dist
        p = Position(side="long" if long else "short", qty=qty,
                     entry=round(entry, 2), stop=round(stop, 2),
                     stop0=round(stop, 2), t1=round(t1, 2), t2=round(t2, 2),
                     opened_at=self.bars[self.i]["time"].isoformat(),
                     kind=kind, note=note)
        self.position = p
        self._say(f"OPEN {p.side.upper()} {qty} oz @ {entry:.2f} · "
                  f"SL {stop:.2f} ({dist:.2f} risk) · {kind}")
        return [{"kind": "open", "text": f"{p.side} {qty} oz @ {entry:.2f}"}]

    def close(self) -> list[dict]:
        if not self.position or self.price is None:
            return [{"kind": "error", "text": "flat"}]
        sp = self._spread() / 2
        px = self.price - sp if self.position.side == "long" \
            else self.price + sp
        return self._close(px, "manual")

    def _close(self, fill: float, how: str) -> list[dict]:
        p = self.position
        if not p:
            return []
        ev = self._realize(p, fill, p.qty, how)
        self.position = None
        return ev

    def _realize(self, p: Position, fill: float, qty: float, how: str) -> list[dict]:
        fill = round(fill, 2)
        gross = (fill - p.entry) * qty if p.side == "long" \
            else (p.entry - fill) * qty
        risk = abs(p.entry - p.stop0) * qty
        r = gross / risk if risk > 0 else 0.0
        self.balance += gross
        t = Trade(side=p.side, qty=qty, entry=p.entry, exit=fill,
                  pnl=round(gross, 2), r=round(r, 2),
                  opened_at=p.opened_at,
                  closed_at=self.bars[self.i]["time"].isoformat(),
                  how=how, kind=p.kind, stop0=p.stop0)
        self.trades.append(t)
        sign = "+" if gross >= 0 else ""
        self._say(f"CLOSE {how.upper()} {qty} oz @ {fill:.2f} · "
                  f"{sign}{gross:.2f} USD · {sign}{r:.2f}R")
        return [{"kind": how, "text": f"{how} {fill:.2f} {sign}{gross:.2f}",
                 "trade": asdict(t)}]

    def _say(self, text: str) -> None:
        self.log.append({"time": self.bars[self.i]["time"].isoformat(),
                         "text": text})

    # ------------------------------------------------------------ stats

    def stats(self) -> dict:
        ts = self.trades
        closed = [t for t in ts]           # every trade is closed by construction
        wins = [t for t in closed if t.pnl > 0]
        losses = [t for t in closed if t.pnl <= 0]
        gross_w = sum(t.pnl for t in wins)
        gross_l = -sum(t.pnl for t in losses)
        peak, max_dd = self.balance0, 0.0
        for _, eq in self.equity_curve:
            peak = max(peak, eq)
            if peak > 0:
                max_dd = max(max_dd, (peak - eq) / peak * 100)
        eq_r = sum(t.r for t in closed)
        return {
            "balance": round(self.balance, 2),
            "equity": round(self.equity, 2),
            "open_pnl": round(self.unrealized(), 2),
            "trades": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(100 * len(wins) / len(closed), 1) if closed else None,
            "profit_factor": round(gross_w / gross_l, 2) if gross_l > 0
                             else (999.0 if gross_w > 0 else None),
            "expectancy_r": round(eq_r / len(closed), 2) if closed else None,
            "total_pnl": round(self.balance - self.balance0, 2),
            "return_pct": round((self.balance / self.balance0 - 1) * 100, 2),
            "max_dd_pct": round(max_dd, 2),
            "best": round(max((t.pnl for t in closed), default=0.0), 2),
            "worst": round(min((t.pnl for t in closed), default=0.0), 2),
        }

    def reset(self) -> None:
        self.__init__(self.bars, self.balance0, self.risk_pct,
                      self.auto, self.threshold)
