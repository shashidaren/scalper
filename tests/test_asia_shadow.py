"""Tests for the read-only Asian Shadow Audit module.

Synthetic closed-bar fixtures only: no MT5, no network, and nothing here can
place an order. Covers config defaults/env parsing, SQLite WAL storage,
deterministic-key deduplication across repeated posts/polls, forward
MFE/MAE maths (closed bars + live mid, ``start_pos=1`` semantics), the
SUCCESS / FAILED / SCRATCH_FLIP / PENDING outcome rule, the muted shadow
alarms (never London ACTION chimes), the ``/api/asia-shadow`` HTTP routes,
and a no-order-function source grep over the whole package.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from gold_bot.asia_shadow import (
    AsiaShadowStore,
    asia_box,
    dedupe_key,
    evaluate_entry,
    first_london_break,
    forward_excursion,
    refresh_evaluations,
)
from gold_bot.config import ConfigError, Settings, load_settings
from gold_bot.dashboard import Snapshot, error_snapshot
from gold_bot.web import TEMPLATE_PATH, make_handler
from gold_bot.web_state import build_asia_shadow, build_state, record_shadow_call

UTC = timezone.utc
DAY0 = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
CALL = datetime(2026, 12, 24, 5, 30, tzinfo=UTC)       # 13:30 MYT
LOCK = datetime(2026, 12, 24, 7, 0, tzinfo=UTC)        # 15:00 MYT
DATE = "2026-12-24"
BOX_HIGH, BOX_LOW, BOX_SIZE = 2650.0, 2640.0, 10.0
ENTRY = 2645.0


def rows_to_frame(rows) -> pd.DataFrame:
    """Closed bars from ``(time, high, low, close)`` rows."""
    records = []
    previous = None
    for when, high, low, close in rows:
        records.append({
            "time": pd.Timestamp(when),
            "open": float(previous if previous is not None else close),
            "high": float(high), "low": float(low), "close": float(close),
            "tick_volume": 1,
        })
        previous = close
    frame = pd.DataFrame(records, columns=["time", "open", "high", "low",
                                           "close", "tick_volume"])
    if not frame.empty:
        frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return frame


def box_rows() -> list:
    """Closed bars 00:00-05:30: first bar sets the low, one sets the high."""
    rows = []
    for index in range(12):
        when = DAY0 + timedelta(minutes=30 * index)
        high = BOX_HIGH if index == 10 else ENTRY + 2.0
        low = BOX_LOW if index == 0 else ENTRY - 2.0
        rows.append((when, high, low, ENTRY))
    return rows


def quiet_forward() -> list:
    return [
        (CALL, ENTRY + 3.0, ENTRY - 2.0, ENTRY + 1.0),
        (CALL + timedelta(minutes=30), ENTRY + 2.0, ENTRY - 1.0, ENTRY),
    ]


def settings(**overrides) -> Settings:
    base = dict(symbol="XAUUSD")
    base.update(overrides)
    return Settings(**base)


def shadow_settings(tmp_path, **overrides) -> Settings:
    base = dict(asia_shadow_enabled=True,
                asia_shadow_db_path=str(tmp_path / "asia_shadow.db"))
    base.update(overrides)
    return settings(**base)


def stored_row(store: AsiaShadowStore, side: str = "BUY",
               entry: float = ENTRY) -> dict:
    row, created = store.log_call(
        session_date_utc=DATE, call_epoch=int(CALL.timestamp()), side=side,
        entry_ref=entry, asia_high=BOX_HIGH, asia_low=BOX_LOW,
        range_size=BOX_SIZE, logged_at=CALL)
    assert created
    return row


def evaluate(store_row: dict, bars, now: datetime, cfg=None) -> dict:
    return evaluate_entry(bars, store_row, cfg or settings(),
                          live_mid=None, now=now)


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def test_config_defaults_off_with_documented_values():
    cfg = settings()
    assert cfg.asia_shadow_enabled is False
    assert cfg.asia_shadow_lock_utc == "07:00"
    assert cfg.asia_shadow_tp1_r == 1.0
    assert cfg.asia_shadow_db_path == "data/asia_shadow.db"


def test_config_env_parsing(tmp_path):
    cfg = load_settings(
        env={"GOLD_MT5_SYMBOL": "XAUUSD", "GOLD_ASIA_SHADOW_ENABLED": "1",
             "GOLD_ASIA_SHADOW_LOCK_UTC": "06:30", "GOLD_ASIA_SHADOW_TP1_R": "1.5",
             "GOLD_ASIA_SHADOW_DB_PATH": str(tmp_path / "s.db")},
        dotenv_path=tmp_path / "missing.env")
    assert cfg.asia_shadow_enabled is True
    assert cfg.asia_shadow_lock_utc == "06:30"
    assert cfg.asia_shadow_tp1_r == 1.5


@pytest.mark.parametrize("overrides", [
    {"asia_shadow_lock_utc": "25:00"},
    {"asia_shadow_lock_utc": "7am"},
    {"asia_shadow_tp1_r": 0.0},
    {"asia_shadow_tp1_r": -1.0},
    {"asia_shadow_enabled": True, "asia_shadow_db_path": ""},
])
def test_config_invalid_values_rejected(overrides):
    with pytest.raises(ConfigError):
        settings(**overrides).validate()


# ---------------------------------------------------------------------------
# storage: WAL, schema, dedupe, CSV
# ---------------------------------------------------------------------------
def test_store_uses_wal_and_roundtrips(tmp_path):
    store = AsiaShadowStore(tmp_path / "asia_shadow.db")
    assert store.journal_mode == "wal"
    row = stored_row(store)
    assert row["outcome_tag"] == "PENDING"
    assert row["london_break_dir"] == "PENDING"
    assert row["logged_myt"].endswith("MYT")
    fetched = store.get(DATE, int(CALL.timestamp()), "BUY")
    assert fetched["id"] == row["id"]
    store.close()


def test_store_dedupes_same_deterministic_key(tmp_path):
    store = AsiaShadowStore(tmp_path / "asia_shadow.db")
    first = stored_row(store)
    # Same (session_date_utc, call_epoch, side): a poll retry / double post.
    again, created = store.log_call(
        session_date_utc=DATE, call_epoch=int(CALL.timestamp()), side="BUY",
        entry_ref=9999.0, logged_at=CALL)
    assert created is False
    assert again["id"] == first["id"]
    assert again["entry_ref"] == ENTRY  # original row wins, untouched
    assert store.count() == 1
    # Opposite side in the same second is a distinct key.
    _, created_other = store.log_call(
        session_date_utc=DATE, call_epoch=int(CALL.timestamp()), side="SELL",
        entry_ref=ENTRY, logged_at=CALL)
    assert created_other is True
    assert store.count() == 2
    assert dedupe_key(DATE, int(CALL.timestamp()), "BUY") == \
        f"{DATE}:{int(CALL.timestamp())}:BUY"
    store.close()


def test_store_rejects_bad_side_and_exports_csv(tmp_path):
    store = AsiaShadowStore(tmp_path / "asia_shadow.db")
    with pytest.raises(ValueError):
        store.log_call(session_date_utc=DATE, call_epoch=1, side="HOLD")
    stored_row(store)
    text = store.export_csv()
    header, *data = text.strip().splitlines()
    assert header.startswith("id,session_date_utc,call_epoch")
    assert len(data) == 1 and "BUY" in data[0]
    store.close()


# ---------------------------------------------------------------------------
# forward MFE/MAE maths
# ---------------------------------------------------------------------------
def test_asia_box_from_closed_bars():
    assert asia_box(rows_to_frame(box_rows()), DATE, "07:00") == (BOX_HIGH, BOX_LOW)


def test_forward_excursion_buy_and_sell():
    bars = rows_to_frame(box_rows() + [
        (CALL, 2653.0, 2644.0, 2652.0),
        (CALL + timedelta(minutes=30), 2648.0, 2642.0, 2645.0),
    ])
    mfe, mae = forward_excursion(bars, "BUY", ENTRY, CALL, LOCK)
    assert (mfe, mae) == (8.0, 3.0)
    mfe, mae = forward_excursion(bars, "SELL", ENTRY, CALL, LOCK)
    assert (mfe, mae) == (3.0, 8.0)


def test_forward_excursion_live_mid_only_inside_window():
    bars = rows_to_frame(box_rows() + quiet_forward())
    # Live mid before lock extends the excursion.
    mfe, mae = forward_excursion(bars, "BUY", ENTRY, CALL, LOCK,
                                 live_mid=2657.0, now=CALL + timedelta(hours=1))
    assert mfe == 12.0
    # Live mid at/after lock is post-lock information: ignored pre-lock.
    mfe, mae = forward_excursion(bars, "BUY", ENTRY, CALL, LOCK,
                                 live_mid=2657.0, now=LOCK)
    assert mfe == 3.0
    # No bars yet and no live mid: nothing observed.
    assert forward_excursion(None, "BUY", ENTRY, CALL, LOCK) == (None, None)
    # Excursions never go negative.
    mfe, mae = forward_excursion(bars, "BUY", ENTRY, CALL, LOCK,
                                 live_mid=ENTRY, now=CALL)
    assert mfe >= 0.0 and mae >= 0.0


def test_first_london_break_windows():
    bars = rows_to_frame(box_rows() + [
        (LOCK, 2649.0, 2644.0, 2648.0),
        (LOCK + timedelta(minutes=15), 2651.0, 2647.0, 2650.5),
    ])
    assert first_london_break(bars, BOX_HIGH, BOX_LOW, LOCK, CALL) == "PENDING"
    assert first_london_break(bars, BOX_HIGH, BOX_LOW, LOCK,
                              LOCK + timedelta(hours=1)) == "UP"
    inside = rows_to_frame(box_rows() + [(LOCK, 2649.0, 2644.0, 2648.0)])
    assert first_london_break(inside, BOX_HIGH, BOX_LOW, LOCK,
                              LOCK + timedelta(hours=3)) == "NONE"


# ---------------------------------------------------------------------------
# outcome rule
# ---------------------------------------------------------------------------
def test_outcome_pending_before_lock():
    bars = rows_to_frame(box_rows() + quiet_forward())
    row = {"session_date_utc": DATE, "call_epoch": int(CALL.timestamp()),
           "side": "BUY", "entry_ref": ENTRY, "asia_high": BOX_HIGH,
           "asia_low": BOX_LOW, "range_size": BOX_SIZE}
    result = evaluate(row, bars, CALL + timedelta(minutes=30))
    assert result["outcome_tag"] == "PENDING"
    assert result["london_break_dir"] == "PENDING"
    assert result["hit_tp1_r"] == 0


def test_outcome_success_hit_tp1_and_survived_lock():
    bars = rows_to_frame(box_rows() + [
        (CALL, 2653.0, 2644.0, 2652.0),
        (CALL + timedelta(minutes=30), 2656.0, 2650.0, 2655.0),  # MFE 11 >= 1x10
        (LOCK, 2649.0, 2644.0, 2648.0),                          # inside box
        (LOCK + timedelta(hours=1), 2648.0, 2643.0, 2646.0),    # inside box
    ])
    store = AsiaShadowStore(":memory:")
    result = evaluate(stored_row(store), bars, LOCK + timedelta(hours=2, minutes=30))
    assert result["mfe_pre_lock"] == 11.0
    assert result["hit_tp1_r"] == 1
    assert result["survived_lock"] == 1
    assert result["london_break_dir"] == "NONE"
    assert result["outcome_tag"] == "SUCCESS"
    store.close()


def test_outcome_scratch_flip_buy_scratched_by_down_break():
    bars = rows_to_frame(box_rows() + quiet_forward() + [
        (LOCK, 2649.0, 2642.0, 2645.0),
        (LOCK + timedelta(minutes=15), 2644.0, 2638.0, 2639.5),  # closes < low
    ])
    store = AsiaShadowStore(":memory:")
    result = evaluate(stored_row(store, "BUY"), bars, LOCK + timedelta(hours=1))
    assert result["london_break_dir"] == "DOWN"
    assert result["outcome_tag"] == "SCRATCH_FLIP"
    store.close()


def test_outcome_scratch_flip_sell_scratched_by_up_break():
    bars = rows_to_frame(box_rows() + quiet_forward() + [
        (LOCK + timedelta(minutes=15), 2651.0, 2647.0, 2650.5),  # closes > high
    ])
    store = AsiaShadowStore(":memory:")
    result = evaluate(stored_row(store, "SELL"), bars, LOCK + timedelta(hours=1))
    assert result["london_break_dir"] == "UP"
    assert result["outcome_tag"] == "SCRATCH_FLIP"
    store.close()


def test_outcome_failed_when_mae_exceeds_range_before_lock():
    bars = rows_to_frame(box_rows() + [
        (CALL, ENTRY + 2.0, ENTRY - 12.0, ENTRY - 5.0),  # MAE 12 > range 10
        (LOCK, 2649.0, 2644.0, 2648.0),
    ])
    store = AsiaShadowStore(":memory:")
    result = evaluate(stored_row(store), bars, LOCK + timedelta(minutes=30))
    assert result["mae_pre_lock"] == 12.0
    assert result["survived_lock"] == 0
    assert result["outcome_tag"] == "FAILED"
    store.close()


def test_refresh_evaluations_persists_and_is_idempotent(tmp_path):
    store = AsiaShadowStore(tmp_path / "asia_shadow.db")
    stored_row(store)
    bars = rows_to_frame(box_rows() + [
        (CALL, 2656.0, 2644.0, 2655.0),
        (LOCK, 2649.0, 2644.0, 2648.0),
    ])
    now = LOCK + timedelta(hours=2, minutes=30)
    rows = refresh_evaluations(store, bars, settings(), now=now,
                               session_date_utc=DATE)
    assert rows[0]["outcome_tag"] == "SUCCESS"
    again = refresh_evaluations(store, bars, settings(), now=now,
                                session_date_utc=DATE)
    assert again[0]["outcome_tag"] == "SUCCESS"
    assert store.count() == 1
    store.close()


# ---------------------------------------------------------------------------
# web_state block + muted alarms
# ---------------------------------------------------------------------------
def shadow_snapshot(bars, now: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        now_utc=now, shadow_bars=bars, tick=SimpleNamespace(mid=ENTRY),
        error=None, guide=None, spread_value=0.1)


def test_shadow_block_alerts_are_muted_and_separate(tmp_path):
    cfg = shadow_settings(tmp_path)
    store = AsiaShadowStore(cfg.asia_shadow_db_path)
    stored_row(store)
    bars = rows_to_frame(box_rows() + quiet_forward())
    now = CALL + timedelta(minutes=45)
    block = build_asia_shadow(shadow_snapshot(bars, now), cfg, store, now)
    assert block["enabled"] is True
    assert block["status"] == "TRACKING"
    assert block["active"]["side"] == "BUY"
    alerts = block["alerts"]
    assert [a["kind"] for a in alerts] == ["asia_shadow_log"]
    assert alerts[0]["sound"] is False
    assert alerts[0]["level"] == "INFO"
    assert alerts[0]["event_key"] == \
        f"asia_shadow_log:{DATE}:{int(CALL.timestamp())}:BUY"
    # Poll again: byte-identical keys (browser dedupe relies on this).
    block2 = build_asia_shadow(shadow_snapshot(bars, now), cfg, store, now)
    assert [a["event_key"] for a in block2["alerts"]] == \
           [a["event_key"] for a in alerts]
    store.close()


def test_shadow_audit_ignores_a_stale_live_mid(tmp_path):
    """Yesterday's last quote must not extend today's forward excursion."""
    cfg = shadow_settings(tmp_path)
    store = AsiaShadowStore(cfg.asia_shadow_db_path)
    stored_row(store, side="BUY")
    bars = rows_to_frame(box_rows() + quiet_forward())
    now = CALL + timedelta(minutes=45)
    snapshot = shadow_snapshot(bars, now)
    snapshot.tick = SimpleNamespace(mid=ENTRY + 100.0)  # would inflate MFE if used
    snapshot.last_tick_age_sec = 3600.0  # stale: over the 60s limit
    block = build_asia_shadow(snapshot, cfg, store, now)
    # MFE comes from the closed bars only (quiet_forward peaks at ENTRY + 3).
    assert block["active"]["mfe_pre_lock"] == 3.0
    store.close()


def test_shadow_alerts_never_enter_main_alert_stream(tmp_path):
    cfg = shadow_settings(tmp_path)
    store = AsiaShadowStore(cfg.asia_shadow_db_path)
    stored_row(store)
    state = build_state(error_snapshot(cfg, "no feed", now_utc=CALL), cfg,
                        shadow_store=store)
    main_keys = [item["event_key"] for item in state["alerts"]["items"]]
    assert not any(key.startswith("asia_shadow") for key in main_keys)
    shadow = state["asia_shadow"]
    assert shadow["history"] and shadow["history"][0]["side"] == "BUY"
    assert all(a["sound"] is False for a in shadow["alerts"])
    store.close()


def test_shadow_block_disabled_and_no_store(tmp_path):
    cfg = settings()  # disabled by default
    block = build_asia_shadow(shadow_snapshot(None, CALL), cfg, None, CALL)
    assert block["status"] == "DISABLED" and block["history"] == []
    cfg_on = shadow_settings(tmp_path)
    block = build_asia_shadow(shadow_snapshot(None, CALL), cfg_on, None, CALL)
    assert block["status"] == "NO_CALL"


def test_evaluate_entry_after_the_lock_stays_pending(tmp_path):
    """A call logged after the lock cannot be failed by a pre-call break.

    The first London break window opens at the lock; a call made hours later
    was never exposed to it, so the audit must conclude nothing (PENDING)
    rather than SCRATCH_FLIP on price action before the call existed.
    """
    bars = rows_to_frame([(LOCK + timedelta(minutes=15), ENTRY, ENTRY, BOX_HIGH + 5.0)])
    row = {"call_epoch": int((LOCK + timedelta(hours=3)).timestamp()),
           "session_date_utc": DATE, "side": "SELL", "entry_ref": ENTRY,
           "asia_high": BOX_HIGH, "asia_low": BOX_LOW, "range_size": BOX_SIZE}
    result = evaluate_entry(bars, row, settings(), live_mid=None,
                            now=LOCK + timedelta(hours=4))
    assert result["outcome_tag"] == "PENDING"
    assert result["london_break_dir"] == "NONE"
    assert result["mfe_pre_lock"] is None and result["mae_pre_lock"] is None


def test_record_shadow_call_rejects_after_lock_and_stale_tick(tmp_path):
    from dataclasses import replace

    cfg = shadow_settings(tmp_path)
    store = AsiaShadowStore(cfg.asia_shadow_db_path)
    bars = rows_to_frame(box_rows())
    # At the lock the forward window [call, lock) is already empty.
    locked = live_snapshot(bars, now=LOCK)
    with pytest.raises(ValueError, match="lock"):
        record_shadow_call(locked, cfg, store, "BUY")
    # A stale tick cannot supply the entry reference...
    stale = replace(live_snapshot(bars), last_tick_age_sec=3600.0)
    with pytest.raises(ValueError, match="live feed"):
        record_shadow_call(stale, cfg, store, "BUY")
    # ...but an explicitly observed entry reference still can be logged.
    row, created, _block = record_shadow_call(
        stale, cfg, store, "SELL", entry_ref=ENTRY)
    assert created and row["entry_ref"] == ENTRY
    store.close()


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------
class StubMonitor:
    def __init__(self, snapshot):
        self._snapshot = snapshot

    @property
    def latest(self):
        return self._snapshot


def live_snapshot(bars, now: datetime = CALL) -> Snapshot:
    tick = SimpleNamespace(mid=ENTRY, bid=ENTRY - 0.1, ask=ENTRY + 0.1,
                           time_utc=now)
    return Snapshot(now_utc=now, symbol="XAUUSD", tick=tick,
                    spread_points=10.0, guide=None, m1=None, m5=None,
                    next_h1_close_utc=now + timedelta(hours=1),
                    point=0.01, digits=2, spread_value=0.1,
                    last_tick_age_sec=0.0, shadow_bars=bars)


def serve(monitor, cfg):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(monitor, cfg))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def request(server, path: str, method: str = "GET", payload=None):
    url = f"http://127.0.0.1:{server.server_address[1]}{path}"
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.headers.get_content_type(), \
                response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get_content_type(), exc.read().decode("utf-8")


def test_http_post_get_dedupe_and_csv(tmp_path):
    cfg = shadow_settings(tmp_path)
    bars = rows_to_frame(box_rows())
    server = serve(StubMonitor(live_snapshot(bars)), cfg)
    try:
        status, _, body = request(server, "/api/asia-shadow", "POST",
                                  {"side": "BUY"})
        assert status == 201
        created = json.loads(body)
        assert created["created"] is True and created["deduped"] is False
        assert created["entry"]["entry_ref"] == ENTRY
        assert created["entry"]["range_size"] == BOX_SIZE

        # Same second, same side: deterministic-key dedupe across polls.
        status, _, body = request(server, "/api/asia-shadow", "POST",
                                  {"side": "BUY", "entry_ref": 9999.0})
        assert status == 200
        assert json.loads(body)["deduped"] is True

        status, _, body = request(server, "/api/asia-shadow")
        assert status == 200
        block = json.loads(body)
        assert block["status"] == "TRACKING"
        assert len(block["history"]) == 1

        status, ctype, body = request(server, "/api/asia-shadow?format=csv")
        assert status == 200 and ctype == "text/csv"
        assert body.splitlines()[0].startswith("id,session_date_utc")
        assert "BUY" in body
    finally:
        server.shutdown()
        server.server_close()


def test_http_post_validation_and_disabled(tmp_path):
    cfg = shadow_settings(tmp_path)
    server = serve(StubMonitor(live_snapshot(rows_to_frame(box_rows()))), cfg)
    try:
        status, _, _ = request(server, "/api/asia-shadow", "POST", {"side": "HOLD"})
        assert status == 400
        status, _, _ = request(server, "/api/asia-shadow", "POST",
                               {"side": "BUY", "entry_ref": -5})
        assert status == 400
        status, _, _ = request(server, "/api/elsewhere", "POST", {"side": "BUY"})
        assert status == 404
    finally:
        server.shutdown()
        server.server_close()

    off = settings(asia_shadow_db_path=str(tmp_path / "off.db"))  # disabled
    server = serve(StubMonitor(live_snapshot(rows_to_frame(box_rows()))), off)
    try:
        status, _, body = request(server, "/api/asia-shadow", "POST", {"side": "SELL"})
        assert status == 403
        status, _, body = request(server, "/api/asia-shadow")
        assert status == 200
        assert json.loads(body)["status"] == "DISABLED"
        assert not Path(off.asia_shadow_db_path).exists()  # no file when disabled
    finally:
        server.shutdown()
        server.server_close()


def test_http_post_after_lock_is_a_400(tmp_path):
    cfg = shadow_settings(tmp_path)
    server = serve(StubMonitor(live_snapshot(rows_to_frame(box_rows()), now=LOCK)), cfg)
    try:
        status, _, body = request(server, "/api/asia-shadow", "POST", {"side": "BUY"})
        assert status == 400
        assert "lock" in json.loads(body)["error"]
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# template + hard-boundary greps
# ---------------------------------------------------------------------------
def test_template_has_shadow_card_and_no_order_controls():
    html = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "Asian Shadow Audit" in html
    assert 'id="shadow-card"' in html
    assert "/api/asia-shadow" in html
    assert "Log observed call" in html
    # The only submit control in the page is the shadow audit-log form.
    assert html.count('type="submit"') == 1
    assert 'id="shadow-form"' in html


def test_no_order_sending_code_anywhere_in_package():
    package = Path(__file__).resolve().parent.parent / "gold_bot"
    dangerous = re.compile(
        r"order_send|send_order|place_order|TRADE_ACTION|mt5\.order\s*\(")
    offenders = []
    for path in sorted(package.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if dangerous.search(text):
            offenders.append(str(path.relative_to(package)))
    assert offenders == []
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert not dangerous.search(template)
