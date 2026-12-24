"""Persistence for the tracked position state (JSON, gitignored).

The dashboard is read-only and never places orders. This store only remembers
which ``LONG``/``SHORT`` position the guide is tracking so a restart does not
silently drop it. It is off by default (``GOLD_PERSIST_POSITION=0``); enabling
it marks the stored position as tracked, and :func:`gold_bot.signals.evaluate`
then keeps it even when it is older than ``GOLD_MAX_POSITION_AGE_BARS``.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .signals import LONG, SHORT, TRIM_LEVELS, Plan, Position

VERSION = 1


class PositionStoreError(RuntimeError):
    """The stored position is missing, unreadable, or invalid."""


def _plan_to_dict(plan: Plan) -> dict[str, object]:
    return {
        "side": plan.side,
        "e1": plan.e1,
        "e2": plan.e2,
        "e3": plan.e3,
        "stop": plan.stop,
        "tps": list(plan.tps),
        "atr": plan.atr,
        "shares": list(plan.shares),
    }


def _plan_from_dict(data: dict[str, object]) -> Plan:
    return Plan(
        side=str(data["side"]),
        e1=float(data["e1"]),  # type: ignore[arg-type]
        e2=float(data["e2"]),  # type: ignore[arg-type]
        e3=float(data["e3"]),  # type: ignore[arg-type]
        stop=float(data["stop"]),  # type: ignore[arg-type]
        tps=tuple(float(x) for x in data["tps"]),  # type: ignore[union-attr]
        atr=float(data["atr"]),  # type: ignore[arg-type]
        shares=tuple(float(x) for x in data["shares"]),  # type: ignore[union-attr]
    )


def _parse_time(value: object) -> datetime:
    when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)


def _position_to_dict(position: Position) -> dict[str, object]:
    if position.plan is None:
        raise PositionStoreError("cannot persist an open position without a plan")
    return {
        "version": VERSION,
        "side": position.side,
        "entry": position.entry,
        "plan": _plan_to_dict(position.plan),
        "tp_stage": position.tp_stage,
        "hold_pct": position.hold_pct,
        "opened_at": None if position.opened_at is None else position.opened_at.isoformat(),
        "tracked": True,
    }


def _position_from_dict(data: dict[str, object]) -> Position:
    try:
        side = str(data["side"])
        if side not in (LONG, SHORT):
            raise ValueError("side must be LONG or SHORT")
        tp_stage = int(data["tp_stage"])  # type: ignore[arg-type]
        if not 0 <= tp_stage <= TRIM_LEVELS:
            raise ValueError(f"tp_stage must be between 0 and {TRIM_LEVELS}")
        hold_pct = float(data["hold_pct"])  # type: ignore[arg-type]
        if hold_pct <= 0:
            raise ValueError("hold_pct must be positive")
        return Position(
            side=side,
            entry=float(data["entry"]),  # type: ignore[arg-type]
            plan=_plan_from_dict(data["plan"]),  # type: ignore[arg-type]
            tp_stage=tp_stage,
            hold_pct=hold_pct,
            opened_at=_parse_time(data["opened_at"]),
            tracked=True,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise PositionStoreError(f"invalid position state: {exc}") from exc


class PositionStore:
    """Atomic read/write of the tracked position for one state file."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def load(self) -> Position | None:
        """Return the tracked position, or ``None`` when no valid state exists."""
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PositionStoreError(f"cannot read {self.path}: {exc}") from exc
        if not isinstance(data, dict):
            raise PositionStoreError(f"invalid position state in {self.path}")
        return _position_from_dict(data)

    def save(self, position: Position) -> None:
        """Persist an open position; a FLAT position clears the state file."""
        if not position.is_open:
            self.clear()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(
            json.dumps(_position_to_dict(position), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def clear(self) -> None:
        """Remove the state file. Safe when it does not exist."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
