"""Tests for the optional tracked-position persistence store."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from gold_bot.config import Settings
from gold_bot.position_store import PositionStore, PositionStoreError
from gold_bot.signals import FLAT, LONG, Position, make_plan

OPENED = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)


def tracked_position() -> Position:
    cfg = Settings(symbol="XAUUSD")
    plan = make_plan(LONG, close=100.0, atr_value=2.0, cfg=cfg)
    return Position(side=LONG, entry=plan.e1, plan=plan, tp_stage=1,
                    hold_pct=75.0, opened_at=OPENED, tracked=True)


def test_round_trip_preserves_state_and_marks_tracked(tmp_path):
    path = tmp_path / "position_state.json"
    store = PositionStore(path)
    store.save(tracked_position())
    loaded = store.load()
    assert loaded == tracked_position()
    assert loaded is not None and loaded.tracked is True


def test_load_missing_file_returns_none(tmp_path):
    assert PositionStore(tmp_path / "missing.json").load() is None


def test_save_flat_position_clears_the_file(tmp_path):
    path = tmp_path / "position_state.json"
    store = PositionStore(path)
    store.save(tracked_position())
    assert path.is_file()
    store.save(Position(side=FLAT))
    assert not path.exists()


def test_clear_is_idempotent(tmp_path):
    store = PositionStore(tmp_path / "missing.json")
    store.clear()
    store.save(tracked_position())
    store.clear()
    store.clear()
    assert not store.path.exists()


def test_corrupt_json_raises(tmp_path):
    path = tmp_path / "position_state.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(PositionStoreError):
        PositionStore(path).load()


def test_incomplete_payload_raises(tmp_path):
    path = tmp_path / "position_state.json"
    path.write_text(json.dumps({"side": LONG}), encoding="utf-8")
    with pytest.raises(PositionStoreError):
        PositionStore(path).load()


def test_bad_side_raises(tmp_path):
    path = tmp_path / "position_state.json"
    payload = {
        "version": 1, "side": "SIDEWAYS", "entry": 100.0,
        "plan": {"side": LONG, "e1": 100.0, "e2": 99.0, "e3": 98.0,
                 "stop": 96.0, "tps": [103.0, 106.0, 109.0], "atr": 2.0,
                 "shares": [0.5, 0.25, 0.25]},
        "tp_stage": 0, "hold_pct": 100.0, "opened_at": OPENED.isoformat(),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PositionStoreError):
        PositionStore(path).load()
