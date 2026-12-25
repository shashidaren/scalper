"""Asian Shadow Audit: read-only shadow logging and forward outcome audit.

A *shadow call* is an observed directional idea noted mid-Asia (for example
the 13:30 MYT read), recorded with its side and reference entry so it can be
audited afterwards against what price actually did. This module is audit
only: it imports no order function, sends nothing to MT5, and never feeds
the H1/D1 signal. The Pre-London / Asian range module is untouched.

Forward maths (all from **closed** bars, ``start_pos=1``, plus the live mid
while the lock has not passed):

* ``mfe_pre_lock`` / ``mae_pre_lock`` — maximum favourable / adverse
  excursion from ``entry_ref`` over closed bars with open time in
  ``[call, lock)``, plus the live mid when ``now < lock``.
* ``hit_tp1_r`` — MFE reached ``GOLD_ASIA_SHADOW_TP1_R`` x ``range_size``.
* ``london_break_dir`` — first closed bar in ``[lock, lock+2h)`` closing
  outside the Asian box: ``UP`` / ``DOWN``; ``PENDING`` while the window is
  still open; ``NONE`` once it closes with no break.
* ``survived_lock`` — the lock moment passed with MAE within one range size
  and no opposing first London break.

Outcome rule (objective, first match wins):

1. ``SUCCESS`` — ``hit_tp1_r`` before lock **and** ``survived_lock``.
2. ``SCRATCH_FLIP`` — the first London break opposed the shadow ``side``
   (a BUY scratched by a DOWN break, or a SELL scratched by an UP break).
3. ``FAILED`` — ``mae_pre_lock`` exceeded ``range_size`` before lock.
4. ``PENDING`` — not yet evaluated to a conclusion.

SCRATCH_FLIP is the specific form of the "break opposed side" failure: it
carries its own tag so flips can be counted separately from plain MAE
failures. Persistence is SQLite in WAL journal mode (the repo's first
SQLite store; trade state elsewhere remains JSON). Rows are deduplicated
by the deterministic key ``(session_date_utc, call_epoch, side)`` so
repeated 2-5 s polls / repeated posts of the same observed call collapse
to one row.
"""

from __future__ import annotations

import csv
import io
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from .config import Settings, parse_hhmm

MYT = timezone(timedelta(hours=8))

SHADOW_BUY = "BUY"
SHADOW_SELL = "SELL"
SHADOW_SIDES = (SHADOW_BUY, SHADOW_SELL)

BREAK_UP = "UP"
BREAK_DOWN = "DOWN"
BREAK_NONE = "NONE"
BREAK_PENDING = "PENDING"

OUTCOME_PENDING = "PENDING"
OUTCOME_SUCCESS = "SUCCESS"
OUTCOME_FAILED = "FAILED"
OUTCOME_SCRATCH_FLIP = "SCRATCH_FLIP"

# First London break window: two hours from the shadow lock.
LONDON_BREAK_WINDOW = timedelta(hours=2)

COLUMNS = (
    "id", "session_date_utc", "call_epoch", "logged_utc", "logged_myt", "side",
    "entry_ref", "asia_high", "asia_low", "range_size", "spread_at_entry",
    "d1_alignment", "mfe_pre_lock", "mae_pre_lock", "hit_tp1_r", "survived_lock",
    "london_break_dir", "outcome_tag", "notes",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS asia_shadow_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date_utc TEXT NOT NULL,
    call_epoch INTEGER NOT NULL,
    logged_utc TEXT,
    logged_myt TEXT,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    entry_ref REAL,
    asia_high REAL,
    asia_low REAL,
    range_size REAL,
    spread_at_entry REAL,
    d1_alignment TEXT,
    mfe_pre_lock REAL,
    mae_pre_lock REAL,
    hit_tp1_r INTEGER NOT NULL DEFAULT 0,
    survived_lock INTEGER NOT NULL DEFAULT 0,
    london_break_dir TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (london_break_dir IN ('UP', 'DOWN', 'NONE', 'PENDING')),
    outcome_tag TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (outcome_tag IN ('PENDING', 'SUCCESS', 'FAILED', 'SCRATCH_FLIP')),
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE (session_date_utc, call_epoch, side)
)
"""

_EVAL_COLUMNS = ("mfe_pre_lock", "mae_pre_lock", "hit_tp1_r", "survived_lock",
                 "london_break_dir", "outcome_tag")


def dedupe_key(session_date_utc: str, call_epoch: int, side: str) -> str:
    """The deterministic identity of one shadow call across polls and posts."""
    return f"{session_date_utc}:{int(call_epoch)}:{side}"


def lock_moment(session_date_utc: str, lock_hhmm: str) -> datetime:
    """The lock instant (UTC) for one session date and an ``HH:MM`` lock."""
    hour, minute = parse_hhmm(lock_hhmm)
    year, month, day = (int(part) for part in session_date_utc.split("-"))
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def _frame(bars: pd.DataFrame | None) -> pd.DataFrame | None:
    if bars is None or len(bars) == 0:
        return None
    frame = bars.copy()
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return frame


def asia_box(bars: pd.DataFrame | None, session_date_utc: str,
             lock_hhmm: str) -> tuple[float | None, float | None]:
    """(high, low) of closed bars in ``[00:00, lock)`` of the session date."""
    frame = _frame(bars)
    if frame is None:
        return None, None
    lock = lock_moment(session_date_utc, lock_hhmm)
    start = lock.replace(hour=0, minute=0)
    box = frame[(frame["time"] >= pd.Timestamp(start))
                & (frame["time"] < pd.Timestamp(lock))]
    if box.empty:
        return None, None
    return round(float(box["high"].max()), 5), round(float(box["low"].min()), 5)


def forward_excursion(bars: pd.DataFrame | None, side: str, entry_ref: float,
                      call_dt: datetime, lock_dt: datetime, *,
                      live_mid: float | None = None,
                      now: datetime | None = None) -> tuple[float | None, float | None]:
    """(MFE, MAE) in price units from ``entry_ref`` over ``[call, lock)``.

    Closed bars only (open time inside the window), plus the live mid when
    it is observed inside the window (``call <= now < lock``). Both values
    are floored at 0.0; ``(None, None)`` when nothing was observed yet.
    """
    if side not in SHADOW_SIDES or entry_ref is None:
        return None, None
    favourable: list[float] = []
    adverse: list[float] = []
    frame = _frame(bars)
    if frame is not None:
        window = frame[(frame["time"] >= pd.Timestamp(call_dt))
                       & (frame["time"] < pd.Timestamp(lock_dt))]
        if not window.empty:
            if side == SHADOW_BUY:
                favourable.append(float(window["high"].max()))
                adverse.append(float(window["low"].min()))
            else:
                favourable.append(float(window["low"].min()))
                adverse.append(float(window["high"].max()))
    if (live_mid is not None and now is not None
            and call_dt <= now < lock_dt):
        if side == SHADOW_BUY:
            favourable.append(float(live_mid))
            adverse.append(float(live_mid))
        else:
            favourable.append(float(live_mid))
            adverse.append(float(live_mid))
    if not favourable:
        return None, None
    if side == SHADOW_BUY:
        mfe = max(favourable) - float(entry_ref)
        mae = float(entry_ref) - min(adverse)
    else:
        mfe = float(entry_ref) - min(favourable)
        mae = max(adverse) - float(entry_ref)
    return round(max(0.0, mfe), 5), round(max(0.0, mae), 5)


def first_london_break(bars: pd.DataFrame | None, asia_high: float | None,
                       asia_low: float | None, lock_dt: datetime,
                       now: datetime) -> str:
    """First closed-bar break direction in ``[lock, lock+2h)``.

    ``PENDING`` while the window is still open (or before the lock);
    ``NONE`` once the window has closed with no break, or the box is
    unknown and nothing can be detected.
    """
    window_end = lock_dt + LONDON_BREAK_WINDOW
    if now < window_end:
        verdict = BREAK_PENDING
    else:
        verdict = BREAK_NONE
    if asia_high is None or asia_low is None or now < lock_dt:
        return verdict
    frame = _frame(bars)
    if frame is None:
        return verdict
    window = frame[(frame["time"] >= pd.Timestamp(lock_dt))
                   & (frame["time"] < pd.Timestamp(window_end))]
    for close in window["close"]:
        value = float(close)
        if value > float(asia_high):
            return BREAK_UP
        if value < float(asia_low):
            return BREAK_DOWN
    return verdict


def break_opposes(side: str, break_dir: str) -> bool:
    """True when the first London break went against the shadow side."""
    return ((side == SHADOW_BUY and break_dir == BREAK_DOWN)
            or (side == SHADOW_SELL and break_dir == BREAK_UP))


def evaluate_entry(bars: pd.DataFrame | None, row: dict[str, Any], cfg: Settings,
                   *, live_mid: float | None = None,
                   now: datetime | None = None) -> dict[str, Any]:
    """Compute the forward audit fields for one stored shadow row.

    Pure: reads the row and closed bars, returns the evaluation fields
    (``mfe_pre_lock``, ``mae_pre_lock``, ``hit_tp1_r``, ``survived_lock``,
    ``london_break_dir``, ``outcome_tag``). Never writes anything.
    """
    moment = now or datetime.now(timezone.utc)
    call_dt = datetime.fromtimestamp(int(row["call_epoch"]), tz=timezone.utc)
    lock_dt = lock_moment(str(row["session_date_utc"]), cfg.asia_shadow_lock_utc)
    if call_dt >= lock_dt:
        # Logged at/after the lock (legacy rows; new posts are rejected in
        # record_shadow_call): the forward window [call, lock) is empty and
        # any "first London break" in [lock, lock+2h) may predate the call,
        # so no objective conclusion exists. Stay PENDING rather than fail
        # or flip a call on price action that happened before it was made.
        return {
            "mfe_pre_lock": None,
            "mae_pre_lock": None,
            "hit_tp1_r": 0,
            "survived_lock": 0,
            "london_break_dir": (BREAK_PENDING if moment < lock_dt + LONDON_BREAK_WINDOW
                                 else BREAK_NONE),
            "outcome_tag": OUTCOME_PENDING,
        }
    entry = row.get("entry_ref")
    range_size = row.get("range_size")
    mfe, mae = forward_excursion(
        bars, str(row["side"]), float(entry) if entry is not None else 0.0,
        call_dt, lock_dt, live_mid=live_mid, now=moment) \
        if entry is not None else (None, None)
    hit_tp1 = bool(mfe is not None and range_size
                   and mfe >= float(cfg.asia_shadow_tp1_r) * float(range_size))
    break_dir = first_london_break(bars, row.get("asia_high"), row.get("asia_low"),
                                   lock_dt, moment)
    mae_failed = bool(mae is not None and range_size and mae > float(range_size))
    survived = bool(
        moment >= lock_dt
        and mae is not None
        and not mae_failed
        and break_dir != BREAK_PENDING
        and not break_opposes(str(row["side"]), break_dir)
    )
    if hit_tp1 and survived:
        outcome = OUTCOME_SUCCESS
    elif break_opposes(str(row["side"]), break_dir):
        outcome = OUTCOME_SCRATCH_FLIP
    elif mae_failed:
        outcome = OUTCOME_FAILED
    else:
        outcome = OUTCOME_PENDING
    return {
        "mfe_pre_lock": mfe,
        "mae_pre_lock": mae,
        "hit_tp1_r": 1 if hit_tp1 else 0,
        "survived_lock": 1 if survived else 0,
        "london_break_dir": break_dir,
        "outcome_tag": outcome,
    }


class AsiaShadowStore:
    """SQLite (WAL) store for shadow-call audit rows. Thread-safe.

    One connection guarded by a lock: the web server is threaded and polls
    arrive every 2-5 s, so reads/writes serialise briefly instead of
    opening a connection per request.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            # WAL is the journal mode for this store: readers during polls
            # never block the single writer, and a crash mid-write cannot
            # corrupt the log.
            mode = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            self.journal_mode = str(mode).lower()
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(_SCHEMA)
            self._conn.commit()

    # -- writes ---------------------------------------------------------
    def log_call(self, *, session_date_utc: str, call_epoch: int, side: str,
                 entry_ref: float | None = None, asia_high: float | None = None,
                 asia_low: float | None = None, range_size: float | None = None,
                 spread_at_entry: float | None = None,
                 d1_alignment: str | None = None,
                 logged_at: datetime | None = None,
                 notes: str = "") -> tuple[dict[str, Any], bool]:
        """Record one shadow call; returns ``(row, created)``.

        The ``(session_date_utc, call_epoch, side)`` UNIQUE key makes
        re-posting the same observed call (double click, poll retry) a
        no-op: the existing row comes back with ``created=False``.
        """
        if side not in SHADOW_SIDES:
            raise ValueError(f"side must be BUY or SELL, got {side!r}")
        when = logged_at or datetime.fromtimestamp(int(call_epoch), tz=timezone.utc)
        values = (
            str(session_date_utc), int(call_epoch),
            when.astimezone(timezone.utc).isoformat(),
            when.astimezone(MYT).strftime("%Y-%m-%d %H:%M:%S MYT"),
            side, entry_ref, asia_high, asia_low, range_size,
            spread_at_entry, d1_alignment, notes or "",
        )
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO asia_shadow_logs (session_date_utc, call_epoch,"
                    " logged_utc, logged_myt, side, entry_ref, asia_high,"
                    " asia_low, range_size, spread_at_entry, d1_alignment,"
                    " notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    values,
                )
                self._conn.commit()
                created = True
            except sqlite3.IntegrityError:
                self._conn.rollback()
                created = False
        row = self.get(str(session_date_utc), int(call_epoch), side)
        assert row is not None  # inserted above, or found by the unique key
        return row, created

    def update_eval(self, row_id: int, fields: dict[str, Any]) -> None:
        """Persist evaluation fields for one row (column allow-list only)."""
        updates = {k: fields[k] for k in _EVAL_COLUMNS if k in fields}
        if not updates:
            return
        assignment = ", ".join(f"{column} = ?" for column in updates)
        with self._lock:
            self._conn.execute(
                f"UPDATE asia_shadow_logs SET {assignment} WHERE id = ?",
                (*updates.values(), int(row_id)),
            )
            self._conn.commit()

    # -- reads ----------------------------------------------------------
    def get(self, session_date_utc: str, call_epoch: int,
            side: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM asia_shadow_logs WHERE session_date_utc = ?"
                " AND call_epoch = ? AND side = ?",
                (str(session_date_utc), int(call_epoch), side),
            ).fetchone()
        return dict(row) if row is not None else None

    def recent(self, limit: int = 5,
               session_date_utc: str | None = None) -> list[dict[str, Any]]:
        """Newest rows first, optionally restricted to one session date."""
        safe_limit = max(1, min(200, int(limit)))
        with self._lock:
            if session_date_utc is None:
                rows = self._conn.execute(
                    "SELECT * FROM asia_shadow_logs ORDER BY call_epoch DESC,"
                    " id DESC LIMIT ?", (safe_limit,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM asia_shadow_logs WHERE session_date_utc = ?"
                    " ORDER BY call_epoch DESC, id DESC LIMIT ?",
                    (str(session_date_utc), safe_limit),
                ).fetchall()
        return [dict(row) for row in rows]

    def pending(self, session_date_utc: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if session_date_utc is None:
                rows = self._conn.execute(
                    "SELECT * FROM asia_shadow_logs WHERE outcome_tag = 'PENDING'"
                    " ORDER BY call_epoch, id",
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM asia_shadow_logs WHERE outcome_tag = 'PENDING'"
                    " AND session_date_utc = ? ORDER BY call_epoch, id",
                    (str(session_date_utc),),
                ).fetchall()
        return [dict(row) for row in rows]

    def export_csv(self, session_date_utc: str | None = None) -> str:
        """All rows (oldest first) as CSV text, for spreadsheet audit."""
        with self._lock:
            if session_date_utc is None:
                rows = self._conn.execute(
                    "SELECT * FROM asia_shadow_logs ORDER BY call_epoch, id",
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM asia_shadow_logs WHERE session_date_utc = ?"
                    " ORDER BY call_epoch, id", (str(session_date_utc),),
                ).fetchall()
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(COLUMNS)
        for row in rows:
            record = dict(row)
            writer.writerow([record.get(column, "") for column in COLUMNS])
        return buffer.getvalue()

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute(
                "SELECT COUNT(*) FROM asia_shadow_logs").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def refresh_evaluations(store: AsiaShadowStore, bars: pd.DataFrame | None,
                        cfg: Settings, *, live_mid: float | None = None,
                        now: datetime | None = None,
                        session_date_utc: str | None = None) -> list[dict[str, Any]]:
    """Re-evaluate every PENDING row (one session by default) and persist.

    Returns the session's rows newest-first after refresh. Idempotent:
    calling it on every poll recomputes the same fields until a row reaches
    a concluded outcome, after which it is left untouched.
    """
    moment = now or datetime.now(timezone.utc)
    date_key = session_date_utc or moment.date().isoformat()
    for row in store.pending(date_key):
        fields = evaluate_entry(bars, row, cfg, live_mid=live_mid, now=moment)
        if fields["outcome_tag"] != OUTCOME_PENDING or fields != {
                key: row.get(key) for key in _EVAL_COLUMNS}:
            store.update_eval(int(row["id"]), fields)
    return store.recent(50, date_key)
