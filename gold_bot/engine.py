"""Gold (XAUUSD) scalping bot — dummy-money engine.

One bot, one account: starts with $200 of dummy money and scalps M5 bars
through a simulated broker. Nothing here touches a real venue.

Expert rules baked in
---------------------
* Risk 1% of balance per trade ($2 on $200), sized in ounces from the stop:
  ``oz = balance * risk% / stop$``.
* Only A-grade setups: the volume-confirmed entry engine must rate a signal
  >= 70% confidence before the bot takes it.
* One position at a time, 2-bar cooldown after a close (no revenge trades).
* Professional exits: half off at 1.5R, stop to breakeven, runner at 2.5R.
* Weekend flat: no entries from Friday 20:00 UTC and any open position is
  closed at market — gold gaps over the weekend and a scalper never pays
  for that gap.
* Daily loss limit: after -3% on the day the bot stops taking new entries.
* Max 10 trades per day (overtrading guard).
* Pessimistic fills: spread/2 + 0.05 slippage on entries, 0.10 on stops,
  gaps filled at the open.
* Reopen guard: no entries for the first bars after a session gap (daily
  break, weekend) — a reopen bar's "breakout" is gap noise, not acceptance.
* Only closed bars count: a trailing partial bar (odd seconds, or arriving
  sooner than the bar interval) is dropped on load, so the bot never decides
  on an unfinished candle.

Every *position* is recorded as one trade (partial fills are legs of the
same trade), so the win/lose ratio is honest: a position that banks T1 and
then stops at breakeven is one win, not one win plus one scratch.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import entries

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CSV = ROOT / "data" / "GOLD_M5.csv"
TRADES_JSON = ROOT / "data" / "trades.json"

DEFAULT_BALANCE = 200.0     # dummy starting money (USD)
DEFAULT_RISK = 1.0          # % of balance risked per trade
DEFAULT_THRESHOLD = 70      # min signal confidence the bot will take

MKT_SLIP = 0.05             # extra adverse slippage on any market/stop fill
STOP_SLIP = 0.10            # stop fills slip further than a plain market order
MIN_QTY = 0.1               # ounces
MAX_QTY = 2.0               # ounces — small-account leverage cap
PARTIAL_AT = 0.50           # take half at t1
AUTO_COOLDOWN = 2           # bars between a close and the next auto entry
DAILY_LOSS_PCT = 3.0        # stop for the day after -3%
MAX_TRADES_PER_DAY = 10
WEEKEND_FLAT_HOUR = 20      # UTC Friday — flat from here to Sunday 22:00 UTC
GAP_MINUTES = 30            # a hole longer than this is a session gap
GAP_COOLDOWN = 3            # bars to wait after a gap before entering
GAP_MIN_BARS = 3            # a hole must also be >= this many bars wide
TRADING_DAY_ROLL_HOUR = 22  # UTC: gold's session rolls at the 17:00 ET close


def trading_day(t: datetime) -> str:
    """The *trading day* a timestamp belongs to, as an ISO date string.

    CORRECTED 2026-12-08: the daily loss limit and the 10-trade cap used the
    UTC calendar day, so the 22:00-24:00 UTC window counted to the previous
    day — the bot could double its intended daily budget by trading across
    the roll. Gold's session rolls at the 22:00 UTC / 17:00 ET break, so a
    bar at 23:30 belongs to the *next* trading day (the one that starts at
    23:00 in this feed). Everything before 22:00 UTC keeps its own date.
    """
    return (t.date() + timedelta(days=1) if t.hour >= TRADING_DAY_ROLL_HOUR
            else t.date()).isoformat()


def is_closed_bar(t: datetime, interval: float | None = None,
                  now: datetime | None = None) -> bool:
    """A finished candle has a whole-minute timestamp; a live snapshot
    (e.g. 20:21:11) does not.

    A whole-minute timestamp is *not enough*: a feed that is polled every
    15 min returns the candle that is still forming, timestamped at its open
    time on the grid (e.g. 06:40:00 fetched at 06:43). With `interval` given
    (seconds) and `now` known, a bar whose close time (bar + interval) is
    still in the future is rejected — it is the candle in progress, with a
    truncated range and partial volume.
    """
    if t.second != 0 or t.microsecond != 0:
        return False
    if interval and now is not None:
        close_time = t + timedelta(seconds=interval)
        if close_time > now:
            return False
    return True


def dominant_interval(bars: list[dict]) -> float:
    """Modal bar spacing in seconds (0.0 when it cannot be inferred)."""
    if len(bars) < 3:
        return 0.0
    gaps = [(bars[k]["time"] - bars[k - 1]["time"]).total_seconds()
            for k in range(1, len(bars))]
    gaps = [g for g in gaps if g > 0]
    if not gaps:
        return 0.0
    return float(max(set(gaps), key=gaps.count))


def drop_partial_tail(bars: list[dict], now: datetime | None = None) -> list[dict]:
    """Drop a trailing bar that arrived sooner than the dataset's dominant
    bar spacing — that is the candle still forming when the CSV was written.
    Works for any interval (m1/m5/m15/h1): the spacing is inferred.

    With `now` the same rule is applied against the wall clock as well: a
    whole-minute trailing bar that is still the current candle (bar + step
    is in the future) is the in-progress candle even though its timestamp is
    on the grid. `now` is UTC-naive like the CSV clocks.
    """
    if len(bars) < 3:
        return bars
    step = dominant_interval(bars)
    gaps_last = (bars[-1]["time"] - bars[-2]["time"]).total_seconds()
    if step > 0 and 0 < gaps_last < step:
        return bars[:-1]
    if step > 0 and now is not None \
            and bars[-1]["time"] + timedelta(seconds=step) > now:
        return bars[:-1]
    return bars


_UNSET = object()


def load_bars(path: str | Path = DEFAULT_CSV,
              now: datetime | None | object = _UNSET) -> list[dict]:
    """Canonical CSV (time,open,high,low,close,tick_volume,spread).

    In-progress candles are dropped: odd-second rows always, and (unless
    `now=None` is passed explicitly) a trailing whole-minute bar that is still
    forming. The CSV keeps them; the bot never decides on one. Omitting `now`
    uses the current UTC clock, so a file written by an old refresh_data
    (which used to keep the forming candle) is still safe to load.
    """
    bars = []
    bad = 0
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            try:
                t = datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S")
                if not is_closed_bar(t):
                    continue          # partial / in-progress candle: not a bar
                spread_pts = float(r.get("spread") or 0)
                bars.append({
                    "time": t,
                    "open": float(r["open"]), "high": float(r["high"]),
                    "low": float(r["low"]), "close": float(r["close"]),
                    "volume": float(r["tick_volume"]),
                    "spread": spread_pts / 100.0 or 0.30,   # point = 0.01
                })
            except (KeyError, ValueError, TypeError):
                bad += 1              # a malformed row must not kill the bot
    if bad:
        print(f"load_bars: skipped {bad} malformed row(s) in {path}", flush=True)
    bars.sort(key=lambda b: b["time"])
    cutoff = (datetime.now(timezone.utc).replace(tzinfo=None)
              if now is _UNSET else now)
    return drop_partial_tail(bars, cutoff)  # type: ignore[arg-type]


def size_ounces(balance: float, risk_pct: float, stop_distance: float) -> float:
    """Ounces for the planned risk, floored to 0.1 oz so real risk never
    exceeds the plan when the plan is reachable (0.67 -> 0.6, not 0.7).

    The 0.1 oz minimum is a venue floor, not a licence to over-risk: if even
    the minimum size would risk more than `risk_pct` of the balance, the
    correct size is 0.0 and the caller must stand aside ("no trade" is a
    position). Callers that need a number anyway can use MIN_QTY and say so.
    """
    return min(MAX_QTY, entries.position_size(balance, risk_pct, stop_distance))


def weekend_blocked(t: datetime) -> bool:
    """True while the weekend-flat rule is in force (Fri 20:00 -> Sun 22:00 UTC)."""
    wd = t.weekday()          # Mon=0 ... Sun=6
    if wd == 4 and t.hour >= WEEKEND_FLAT_HOUR:
        return True
    if wd == 5:
        return True
    if wd == 6 and t.hour < 22:
        return True
    return False


def bars_since_gap(bars: list[dict], i: int,
                   lookback: int | None = None) -> int | None:
    """How many bars ago the last session gap closed (0 = this bar opened
    after a gap). None when no gap sits inside `lookback` bars.

    CORRECTED 2026-12-08: this compared every spacing against a hardcoded
    ``GAP_MINUTES = 30``, which is an *M5* notion of "a hole". On daily bars
    the ordinary spacing is 1440 minutes, so **every bar looked like a
    post-weekend reopen** and the bot refused to enter anywhere in a three
    year daily backtest — 74 signals, zero trades, with no error to explain
    it. The threshold is now derived from the median spacing of the data
    itself (``dominant_interval``), so "a gap" means "much wider than this
    feed's normal cadence" at any timeframe.
    """
    if lookback is None:
        lookback = GAP_COOLDOWN
    nominal_s = dominant_interval(bars)          # SECONDS, not minutes
    nominal_min = nominal_s / 60.0 if nominal_s else 0.0
    # A hole must clear BOTH tests:
    #   * longer than GAP_MINUTES of wall clock, and
    #   * at least GAP_MIN_BARS bar-widths wide.
    # On an M5 feed a 30-minute break is 6 bars wide, so the first test binds
    # and behaviour is byte-identical to before. On a daily feed no hole is
    # 3 bars (= 3 days) wide short of a real holiday closure, so ordinary
    # 24-hour spacing stops registering as a reopening. A single
    # multiplicative factor could not do both: any factor large enough for
    # daily (>=289) swallowed the real 65-minute intraday break.
    def is_gap(minutes: float) -> bool:
        if minutes <= GAP_MINUTES:
            return False
        if nominal_min and minutes < nominal_min * GAP_MIN_BARS:
            return False
        return True

    for k in range(0, lookback + 1):
        j = i - k
        if j < 1:
            return None
        hole = (bars[j]["time"] - bars[j - 1]["time"]).total_seconds() / 60
        if is_gap(hole):
            return k
    return None


@dataclass
class Trade:
    """One closed position (legs = partial fills that made it up)."""
    side: str
    qty: float                # initial size, oz
    entry: float
    exit: float               # final exit price
    pnl: float
    r: float                  # total pnl / initial planned risk
    opened_at: str
    closed_at: str
    how: str                  # stop | breakeven | t1 | t2 | manual | weekend
    kind: str                 # signal kind or "manual"
    stop0: float
    legs: int = 1
    took_t1: bool = False


@dataclass
class Position:
    side: str
    qty: float                # remaining oz
    entry: float
    stop: float
    stop0: float              # original stop (R is measured from this)
    t1: float
    t2: float
    opened_at: str
    kind: str
    note: str
    qty0: float = 0.0         # initial oz
    risk_dollars: float = 0.0 # actual risk of this position at entry ($)
    risk_planned: float = 0.0 # nominal risk% of balance ($) — the cap
    realized_pnl: float = 0.0
    legs: int = 0
    took_t1: bool = False
    events: list = field(default_factory=list)


class Broker:
    def __init__(self, bars: list[dict], balance: float = DEFAULT_BALANCE,
                 risk_pct: float = DEFAULT_RISK, auto: bool = True,
                 threshold: int = DEFAULT_THRESHOLD,
                 trades_path: str | Path | None = None):
        self.bars = bars
        self.balance0 = balance
        self.balance = balance
        self.risk_pct = risk_pct
        self.auto = auto
        self.threshold = threshold
        self.trades_path = Path(trades_path) if trades_path is not None else None
        self.i = -1                       # last processed bar index
        self.position: Position | None = None
        self.trades: list[Trade] = []     # one per closed position
        self.equity_curve: list[tuple[str, float]] = []
        self.log: list[dict] = []
        self.signals: dict[int, list[dict]] = {}   # bar idx -> signals
        self._last_close = -10
        self._day_pnl: dict[str, float] = {}
        self._day_trades: dict[str, int] = {}
        self._blocked_day: str | None = None

    # ------------------------------------------------------------ price

    @property
    def bar(self) -> dict | None:
        return self.bars[self.i] if self.i >= 0 else None

    @property
    def price(self) -> float | None:
        return self.bar["close"] if self.bar else None

    def _spread(self) -> float:
        return self.bar["spread"] if self.bar else 0.30

    # The quote is the bar's close/mid. Buying lifts the ask (+spread/2),
    # selling hits the bid (-spread/2). CORRECTED 2026-12-08: entries paid
    # the half-spread but exits did not, so every round trip was credited
    # half a spread it never paid.
    def _ask(self, px: float | None = None) -> float:
        return (self.price if px is None else px) + self._spread() / 2

    def _bid(self, px: float | None = None) -> float:
        return (self.price if px is None else px) - self._spread() / 2

    def unrealized(self) -> float:
        p = self.position
        if not p or self.price is None:
            return 0.0
        # mark to the side we could actually exit on
        mark = self._bid() if p.side == "long" else self._ask()
        return (mark - p.entry) * p.qty if p.side == "long" \
            else (p.entry - mark) * p.qty

    @property
    def equity(self) -> float:
        return self.balance + self.unrealized()

    def day_pnl(self) -> float:
        """P&L of the current *trading* day (22:00 UTC roll), not the
        calendar day — see `trading_day`."""
        if not self.bar:
            return 0.0
        return self._day_pnl.get(trading_day(self.bar["time"]), 0.0)

    def trades_today(self) -> int:
        if not self.bar:
            return 0
        return self._day_trades.get(trading_day(self.bar["time"]), 0)

    def blocked_reason(self) -> str | None:
        """Why the bot is refusing new entries right now (None = clear)."""
        if not self.bar:
            return "no bars yet"
        t = self.bar["time"]
        if weekend_blocked(t):
            return "weekend flat (Fri 20:00 - Sun 22:00 UTC)"
        since = bars_since_gap(self.bars, self.i)
        if since is not None and since < GAP_COOLDOWN:
            return f"market just reopened ({GAP_COOLDOWN - since} bar(s) to wait)"
        if self.day_pnl() <= -DAILY_LOSS_PCT / 100.0 * self.balance0:
            return f"daily loss limit hit ({self.day_pnl():+.2f})"
        if self.trades_today() >= MAX_TRADES_PER_DAY:
            return f"max {MAX_TRADES_PER_DAY} trades today reached"
        return None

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
        # weekend flat: never carry a scalp over the weekend gap
        if p and weekend_blocked(b["time"]):
            ev.extend(self.close(how="weekend"))
            p = None
        if p:
            ev.extend(self._manage(b, p))
        if self.i not in self.signals:
            self.signals[self.i] = entries.signals_at(self.bars, self.i)
        if self.auto and not self.position \
                and self.i - self._last_close >= AUTO_COOLDOWN:
            reason = self.blocked_reason()
            if reason is None:
                best = max(self.signals[self.i], key=lambda s: s["confidence"],
                           default=None)
                if best and best["confidence"] >= self.threshold:
                    ev.extend(self.open(best["direction"],
                                        stop=best["stop"],
                                        targets=best["targets"],
                                        kind=best["kind"],
                                        note=f"{best['confidence']}% · "
                                             f"{best['reasons'][0]}"))
        return ev

    def _exit_fill(self, raw: float, long: bool, slip: float) -> float:
        """Exit a long by selling into the bid; exit a short by buying the ask.
        Then apply adverse slippage. CORRECTED 2026-12-08: exits used to fill
        at the raw price, so the half-spread was only ever paid on the way in
        — every round trip was under-charged."""
        px = self._bid(raw) if long else self._ask(raw)
        return px - slip if long else px + slip

    def _manage(self, b: dict, p: Position) -> list[dict]:
        """Check SL / T1 / T2 against the bar. Stop is checked first."""
        long = p.side == "long"
        ev: list[dict] = []
        stop_hit = (b["low"] <= p.stop) if long else (b["high"] >= p.stop)
        if stop_hit:
            # gapped through the stop -> the open, otherwise the stop itself
            raw = p.stop if (b["open"] >= p.stop if long else b["open"] <= p.stop) \
                else b["open"]
            fill = self._exit_fill(raw, long, STOP_SLIP)
            ev += self._close(fill, "breakeven" if p.took_t1 else "stop")
            return ev
        t1_hit = (b["high"] >= p.t1) if long else (b["low"] <= p.t1)
        if t1_hit and not p.took_t1:
            raw = p.t1 if (b["open"] <= p.t1 if long else b["open"] >= p.t1) \
                else b["open"]
            fill = self._exit_fill(raw, long, MKT_SLIP)
            half = round(p.qty * PARTIAL_AT, 1)
            if half >= MIN_QTY and p.qty - half >= MIN_QTY:
                self._realize(p, fill, half, "t1")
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
            raw = p.t2 if (b["open"] <= p.t2 if long else b["open"] >= p.t2) \
                else b["open"]
            fill = self._exit_fill(raw, long, MKT_SLIP)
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
        # buy the ask / sell the bid, then pay the market-order slippage the
        # docs always promised (MKT_SLIP was declared and never applied)
        entry = self._ask() + MKT_SLIP if long else self._bid() - MKT_SLIP
        if sgn * (entry - stop) <= 0:
            return [{"kind": "error",
                     "text": "stop must be on the loss side of the entry"}]
        dist = sgn * (entry - stop)        # always > 0 after the check
        planned = entries.position_size(self.balance, self.risk_pct, dist)
        cap = self.balance * self.risk_pct / 100.0
        if qty is None and planned <= 0.0:
            # honest small-account answer: no trade instead of over-risking.
            # (The 0.1 oz venue floor would risk more than the plan allows.)
            return [{"kind": "error",
                     "text": f"stop too wide for a {self.risk_pct:.1f}% risk on "
                             f"${self.balance:.0f}: 0.1 oz would risk "
                             f"${0.1 * dist:.2f} vs the ${cap:.2f} cap — no trade"}]
        qty = qty if qty is not None else min(MAX_QTY, planned)
        if qty < MIN_QTY:
            return [{"kind": "error", "text": "size below minimum 0.1 oz"}]
        risk_usd = qty * dist
        if risk_usd > cap + 1e-9:
            return [{"kind": "error",
                     "text": f"requested size {qty} oz risks ${risk_usd:.2f} "
                             f"vs the ${cap:.2f} cap — no trade"}]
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
                     kind=kind, note=note, qty0=qty,
                     risk_dollars=round(dist * qty, 2))
        # R is measured against what this size actually risks (the size floor
        # can push it above the nominal risk%): keep both numbers honest.
        p.risk_planned = round(cap, 2)
        self.position = p
        day = trading_day(self.bars[self.i]["time"])
        self._day_trades[day] = self._day_trades.get(day, 0) + 1
        self._say(f"OPEN {p.side.upper()} {qty} oz @ {entry:.2f} · "
                  f"SL {stop:.2f} ({dist:.2f} risk) · {kind}")
        return [{"kind": "open", "text": f"{p.side} {qty} oz @ {entry:.2f}"}]

    def close(self, how: str = "manual") -> list[dict]:
        if not self.position or self.price is None:
            return [{"kind": "error", "text": "flat"}]
        # a market close sells the bid / buys the ask, plus slippage —
        # identical to every other exit path (CORRECTED 2026-12-08)
        long = self.position.side == "long"
        return self._close(self._exit_fill(self.price, long, MKT_SLIP), how)

    def _close(self, fill: float, how: str) -> list[dict]:
        p = self.position
        if not p:
            return []
        self._realize(p, fill, p.qty, how)
        total = round(p.realized_pnl, 2)
        r = total / p.risk_dollars if p.risk_dollars > 0 else 0.0
        t = Trade(side=p.side, qty=p.qty0, entry=p.entry,
                  exit=round(fill, 2), pnl=total, r=round(r, 2),
                  opened_at=p.opened_at,
                  closed_at=self.bars[self.i]["time"].isoformat(),
                  how=how, kind=p.kind, stop0=p.stop0,
                  legs=p.legs, took_t1=p.took_t1)
        self.trades.append(t)
        day = trading_day(self.bars[self.i]["time"])
        self._day_pnl[day] = self._day_pnl.get(day, 0.0) + total
        self._last_close = self.i
        self.position = None
        sign = "+" if total >= 0 else ""
        result = "WIN" if total > 0 else "LOSS" if total < 0 else "SCRATCH"
        self._say(f"CLOSE {result} {how.upper()} {p.qty0} oz · "
                  f"{sign}{total:.2f} USD · {sign}{r:.2f}R "
                  f"({p.legs} leg{'s' if p.legs != 1 else ''})")
        if self.trades_path is not None:
            self.save_trades(self.trades_path)
        return [{"kind": how, "text": f"{how} {fill:.2f} {sign}{total:.2f}",
                 "trade": asdict(t)}]

    def _realize(self, p: Position, fill: float, qty: float, how: str) -> None:
        fill = round(fill, 2)
        gross = (fill - p.entry) * qty if p.side == "long" \
            else (p.entry - fill) * qty
        p.realized_pnl += gross
        p.legs += 1
        self.balance += gross

    def _say(self, text: str) -> None:
        self.log.append({"time": self.bars[self.i]["time"].isoformat(),
                         "text": text})

    # ------------------------------------------------------------ record

    def save_trades(self, path: str | Path = TRADES_JSON) -> None:
        """Persist every closed trade so the win/lose record survives restarts."""
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(json.dumps(
                [asdict(t) for t in self.trades], indent=1))
        except OSError:
            pass

    # ------------------------------------------------------------ stats

    def stats(self) -> dict:
        ts = self.trades
        wins = [t for t in ts if t.pnl > 0]
        losses = [t for t in ts if t.pnl < 0]
        scratches = [t for t in ts if t.pnl == 0]
        gross_w = sum(t.pnl for t in wins)
        gross_l = -sum(t.pnl for t in losses)
        peak, max_dd = self.balance0, 0.0
        for _, eq in self.equity_curve:
            peak = max(peak, eq)
            if peak > 0:
                max_dd = max(max_dd, (peak - eq) / peak * 100)
        by_kind: dict[str, dict] = {}
        for t in ts:
            k = by_kind.setdefault(t.kind, {"trades": 0, "wins": 0,
                                            "losses": 0, "pnl": 0.0})
            k["trades"] += 1
            k["pnl"] = round(k["pnl"] + t.pnl, 2)
            if t.pnl > 0:
                k["wins"] += 1
            elif t.pnl < 0:
                k["losses"] += 1
        return {
            "balance": round(self.balance, 2),
            "equity": round(self.equity, 2),
            "open_pnl": round(self.unrealized(), 2),
            "trades": len(ts),
            "wins": len(wins),
            "losses": len(losses),
            "scratches": len(scratches),
            "win_loss": f"{len(wins)}W / {len(losses)}L",
            "win_rate": round(100 * len(wins) / len(ts), 1) if ts else None,
            "profit_factor": round(gross_w / gross_l, 2) if gross_l > 0
                             else (999.0 if gross_w > 0 else None),
            "expectancy_r": round(sum(t.r for t in ts) / len(ts), 2)
                            if ts else None,
            "total_pnl": round(self.balance - self.balance0, 2),
            "return_pct": round((self.balance / self.balance0 - 1) * 100, 2),
            "max_dd_pct": round(max_dd, 2),
            "best": round(max((t.pnl for t in ts), default=0.0), 2),
            "worst": round(min((t.pnl for t in ts), default=0.0), 2),
            "by_kind": by_kind,
        }

    def reset(self) -> None:
        self.__init__(self.bars, self.balance0, self.risk_pct,
                      self.auto, self.threshold, self.trades_path)
