"""Regression tests for bugs and hardening fixes across the codebase."""
from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from gold_bot import (
    alerts,
    consensus,
    engine,
    guide,
    levels,
    live_alerts,
    notify,
    server,
    structure,
    validate as V,
)


def _bar(ts: datetime, o: float, h: float, l: float, c: float, v: float = 100.0, s: float = 0.2) -> dict:
    return {"time": ts, "open": o, "high": h, "low": l, "close": c, "volume": v, "spread": s}


def _serve(tmp_path: Path, monkeypatch):
    csv_path = tmp_path / "GOLD_M5.csv"
    csv_path.write_text(
        "time,open,high,low,close,tick_volume,spread\n"
        "2026-12-01 00:00:00,2650,2651,2649,2650,100,20\n"
    )
    monkeypatch.setattr(server, "Handler", type("TestHandler", (server.Handler,), {}))
    desk = server.Desk(str(csv_path), 200.0, 1.0, autorun=False)
    server.Handler.desk = desk
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.Handler, directory=str(server.STATIC)))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, desk, f"http://127.0.0.1:{httpd.server_address[1]}"


def _req(url: str, data: bytes | None = None, headers: dict | None = None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def test_http_400_on_malformed_json_content_length_and_unknown_post(tmp_path, monkeypatch):
    token = "a" * 40
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", token)
    httpd, desk, base = _serve(tmp_path, monkeypatch)
    try:
        # Unknown POST returns 404 before body validation.
        code, _ = _req(base + "/api/does-not-exist", data=b"{not-json", headers={"Content-Type": "application/json"})
        assert code == 404

        # Malformed JSON returns 400.
        code, body = _req(
            base + "/api/mt5/ingest",
            data=b"{bad json",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        assert code == 400 and "Malformed JSON" in body

        # Non-object JSON returns 400.
        code, body = _req(
            base + "/api/mt5/ingest",
            data=b"[1, 2, 3]",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        assert code == 400 and "JSON object" in body

        # Non-ASCII bearer token returns 401 cleanly (no TypeError/500).
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conn.putrequest("POST", "/api/mt5/ingest")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Authorization", "Bearer " + "\u00e9" * 40)
        conn.putheader("Content-Length", "2")
        conn.endheaders(b"{}")
        resp = conn.getresponse()
        assert resp.status == 401
        conn.close()

        # Invalid Content-Length returns 400.
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conn.putrequest("POST", "/api/mt5/ingest")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Authorization", f"Bearer {token}")
        conn.putheader("Content-Length", "notanumber")
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 400
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        desk.close()


def test_lvn_zones_clamps_floating_point_edge():
    t0 = datetime(2026, 12, 7, 14, 30)
    # Reproduce the exact float rounding edge where (hi - lo) // w == nbins.
    bars = [
        _bar(t0 + timedelta(minutes=5 * i), 4000.0, 4010.02 if i == 3 else 4005.0, 4000.0, 4003.0, 100.0)
        for i in range(10)
    ]
    out = guide.lvn_zones(bars, nbins=25)
    assert isinstance(out, list)


def test_levels_profile_caps_bin_span():
    t0 = datetime(2026, 12, 7, 14, 30)
    bars = [_bar(t0, 2600.0, 2600.0, 2600.0, 2600.0, 10.0), _bar(t0 + timedelta(minutes=5), 50_000.0, 50_000.0, 50_000.0, 50_000.0, 10.0)]
    assert levels.profile(bars) is None
    assert levels.profile([_bar(t0, 2600.0, float("nan"), 2600.0, 2600.0, 10.0)]) is None


def test_trial_ledger_save_is_idempotent(tmp_path):
    path = tmp_path / "trials.json"
    for run in range(3):
        led = V.TrialLedger(path)
        led.add({"ema": 10 + run, "nested": {"a": 1}}, 0.1 * run, "full")
        led.save()
        led.save()  # duplicate save must not append again
    rows = json.loads(path.read_text())
    assert len(rows) == 3
    assert V.TrialLedger(path).n_trials == 3


def test_broker_does_not_persist_trades_by_default(tmp_path, monkeypatch):
    t0 = datetime(2026, 12, 7, 14, 30)
    bars = [_bar(t0 + timedelta(minutes=5 * i), 2650, 2651, 2649, 2650) for i in range(5)]
    fake_default = tmp_path / "trades.json"
    monkeypatch.setattr(engine, "TRADES_JSON", fake_default)
    b = engine.Broker(bars)
    b.step(1)
    b.open("long", stop=2640.0, targets=(2660.0, 2670.0), kind="test")
    b.close(how="manual")
    assert not fake_default.exists()

    # Opt-in trades_path persists closed trades.
    opt_in = tmp_path / "opt_in_trades.json"
    b2 = engine.Broker(bars, trades_path=opt_in)
    b2.step(1)
    b2.open("long", stop=2640.0, targets=(2660.0, 2670.0), kind="test")
    b2.close(how="manual")
    assert opt_in.exists() and len(json.loads(opt_in.read_text())) == 1


def test_structure_flat_bars_return_no_pivots_and_breaks_do_not_repaint():
    t0 = datetime(2026, 12, 7, 9, 30)
    flat = [_bar(t0 + timedelta(minutes=5 * i), 4000, 4001, 3999, 4000) for i in range(15)]
    assert structure.swings(flat, strength=2) == []

    # Build a 4+ swing path with a gentle breakout followed by extreme volatility:
    # displacement on the earlier break must not flip when later bars spike ATR.
    closes = [
        4000, 4003, 4006, 4009, 4005, 4001, 3997, 3994,
        3998, 4002, 4006, 4010, 4006, 4002, 3999, 4003,
        4007, 4012, 4015, 4011, 4008, 4014, 4018, 4015,
    ]
    bars = []
    prev = 4000.0
    for i, c in enumerate(closes):
        bars.append(_bar(t0 + timedelta(minutes=5 * i), prev, max(prev, c) + 0.3, min(prev, c) - 0.3, c))
        prev = c
    first = structure.read(bars, len(bars) - 1)
    assert first["ready"] is True and first["events"]
    first_events = first["events"]
    # Append extreme volatility bars after the break.
    extended = list(bars)
    for k in range(1, 16):
        ts = t0 + timedelta(minutes=5 * (len(bars) - 1 + k))
        extended.append(_bar(ts, 4013, 4113, 3913, 4013 + (k % 2)))
    later_events = [e for e in structure.read(extended, len(extended) - 1)["events"] if e["index"] < len(bars)]
    assert [(e["index"], e["displacement"]) for e in first_events] == [
        (e["index"], e["displacement"]) for e in later_events
    ]


def test_server_rejects_bool_numbers_in_risk_snapshot_and_m1():
    with pytest.raises(ValueError):
        server.Desk._parse_risk_snapshot({
            "currency": "USD", "balance": True, "equity": 100.0, "credit": 0.0,
            "volume_min": 0.01, "volume_max": 10.0, "volume_step": 0.01,
            "tick_size": 0.01, "buy_loss_per_tick_min_lot": 0.01,
            "sell_loss_per_tick_min_lot": 0.01,
        })
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    ts = int((now - timedelta(minutes=5)).timestamp())
    with pytest.raises(ValueError):
        server.Desk._parse_m1([{"time_server_epoch": ts, "open": True, "high": 2.0, "low": 0.5, "close": 1.0, "tick_volume": 10}], 0, 0.01, now)
    with pytest.raises(ValueError):
        server.Desk._parse_m1([{"time_server_epoch": ts + 0.5, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "tick_volume": 10}], 0, 0.01, now)


def test_audit_bars_weekday_span_counts_mon_to_fri_only():
    # Full week Mon 2026-12-07 through Sun 2026-12-13 (7 days, 5 weekdays).
    # Only include the 5 weekday sessions -> missing_sessions must be 0.
    bars = [
        _bar(datetime(2026, 12, 7 + d, 12, 0), 2650, 2651, 2649, 2650)
        for d in range(5)
    ]
    audit = V.audit_bars(bars, provenance="test")
    assert audit.missing_sessions == 0


def test_edge_report_p_value_matches_student_t_ci_at_small_n():
    # Constructed sample where z-based p < 0.05 while t-based 95% CI includes 0.
    rs = [0.15 + (0.312 if i % 2 == 0 else -0.312) for i in range(18)]
    rep = V.edge_report(rs)
    assert rep.ci95_r[0] <= 0.0 <= rep.ci95_r[1]
    assert rep.p_value >= 0.05
    assert math.isclose(V._two_sided_t_p(0.0, 10), 1.0, abs_tol=1e-9)


def test_notify_load_env_tz_fallback_ok_false_and_token_redaction(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('FOO="abc #def"\nBAR=baz # comment\nQUOTED=\'x # y\' # tail\n')
    for k in ("FOO", "BAR", "QUOTED"):
        monkeypatch.delenv(k, raising=False)
    out = notify.load_env(env)
    assert out["FOO"] == "abc #def"
    assert out["BAR"] == "baz"
    assert out["QUOTED"] == "x # y"

    tg = notify.Telegram(token="SECRET_TOKEN_1234567890", chat_id="1", tz="Not/A_Zone")
    assert tg.tzname == "UTC"

    class _FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return json.dumps({"ok": False, "description": "Bad token SECRET_TOKEN_1234567890"}).encode()

    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda req, timeout=10: _FakeResp())
    assert tg.send("hi") is False
    assert "Bad token" in (tg.last_error or "")
    assert "SECRET_TOKEN_1234567890" not in (tg.last_error or "")
    assert "<redacted>" in (tg.last_error or "")


def test_alerts_escapes_html_and_normalizes_order_block_side(tmp_path, monkeypatch):
    sent = []

    class FakeTG(notify.Telegram):
        def __init__(self):
            super().__init__(token="t", chat_id="c", tz="UTC")
        def send(self, text, silent=False):
            sent.append(text)
            return True

    t = datetime(2026, 12, 7, 15, 0)
    block = {
        "side": "bullish", "low": 4000.0, "high": 4002.0,
        "formed_index": 0, "time": t.isoformat(), "formed_at": t.isoformat(),
        "break_kind": "<bos>", "status": "active", "displacement_atr": 1.2,
    }
    monkeypatch.setattr(alerts.structure, "read", lambda bars, i: {"order_blocks": [block]})
    a = alerts.Alerter(FakeTG(), state_file=tmp_path / "state.json")
    g = {
        "ok": True, "session": {"kind": "RTH", "date": "2026-12-07"},
        "zones": [], "price": 4002.0, "atr": 2.0, "reasons": [],
        "time": t.isoformat(), "mode": "mean-reversion",
    }
    recs = a.observe([_bar(t, 4001, 4003, 3999, 4002)], 0, g=g)
    assert recs[0]["side"] == "long"
    assert "&lt;BOS&gt;" in recs[0]["text"]
    assert "<bos>" not in recs[0]["text"].lower()


def test_consensus_entry_timing_missing_quote_message():
    res = consensus.entry_timing(
        {"ready": True, "indication": "BUY", "atr": 2.0, "quote": {}, "facts": {}},
        [],
        {"active": True, "connected": True, "quote_fresh": True, "market_data_stale": False},
    )
    assert "spread $0.00" not in res["reason"].lower()
    assert "unavailable" in res["reason"].lower()


def test_engine_load_bars_explicit_now_none_keeps_recent_bar(tmp_path):
    csv_path = tmp_path / "bars.csv"
    recent = datetime.now(timezone.utc).replace(tzinfo=None, second=0, microsecond=0)
    prev = recent - timedelta(minutes=5)
    prev2 = recent - timedelta(minutes=10)
    csv_path.write_text(
        "time,open,high,low,close,tick_volume,spread\n"
        f"{prev2:%Y-%m-%d %H:%M:%S},2650,2651,2649,2650,100,20\n"
        f"{prev:%Y-%m-%d %H:%M:%S},2650,2651,2649,2650,100,20\n"
        f"{recent:%Y-%m-%d %H:%M:%S},2650,2651,2649,2650,100,20\n"
    )
    assert len(engine.load_bars(csv_path, now=None)) == 3
    assert len(engine.load_bars(csv_path)) == 2


def test_live_alerts_status_does_not_block_during_telegram_send(monkeypatch):
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    t = (now - timedelta(minutes=10)).replace(tzinfo=None)
    status = {"active": True, "connected": True, "market_data_stale": False,
              "quote_fresh": True, "quote_time_utc": now.replace(tzinfo=None).isoformat()}
    monitor = live_alerts.LiveAlerts(200, 1)
    entered = threading.Event()
    release = threading.Event()

    def slow_observe(*args, **kwargs):
        entered.set()
        release.wait(timeout=5)

    monkeypatch.setattr(live_alerts.live_guide, "compute", lambda *args: {"ok": True})
    monkeypatch.setattr(monitor.alerter, "observe", slow_observe)
    monitor.submit([_bar(t, 100, 101, 99, 100)], status)
    monitor.submit([_bar(t, 100, 101, 99, 100), _bar(t + timedelta(minutes=5), 100, 101, 99, 100)], status)
    assert entered.wait(timeout=2)
    t0 = time.monotonic()
    snap = monitor.status()
    assert (time.monotonic() - t0) < 0.25
    assert isinstance(snap, dict)
    release.set()
    monitor.jobs.join()
    monitor.stop()


def test_guide_checklist_uses_weekend_blocked():
    # Saturday 12:00 UTC is inside the weekend flat window.
    t_sat = datetime(2026, 12, 12, 12, 0)
    assert engine.weekend_blocked(t_sat) is True
    # Build minimal two prior RTH days + current bar on Saturday.
    bars = []
    for day in (9, 10):
        base = datetime(2026, 12, day, 14, 30)
        for k in range(30):
            bars.append(_bar(base + timedelta(minutes=5 * k), 4000 + k * 0.1, 4001 + k * 0.1, 3999 + k * 0.1, 4000.2 + k * 0.1))
    bars.append(_bar(t_sat, 4005, 4006, 4004, 4005))
    g = guide.compute(bars, len(bars) - 1)
    assert g["ok"] is True
    wk = [c for c in g["checklist"] if "weekend" in c["text"].lower()]
    assert wk and wk[0]["ok"] is False


def test_desk_handles_missing_csv_gracefully(tmp_path):
    desk = server.Desk(str(tmp_path / "missing.csv"), 200.0, 1.0, autorun=False)
    try:
        assert desk.bars == []
        assert desk.data["warning"] and "Could not load" in desk.data["warning"]
    finally:
        desk.close()


def test_desk_record_ingest_throttles_reject_disk_writes(tmp_path, monkeypatch):
    csv_path = tmp_path / "GOLD_M5.csv"
    csv_path.write_text("time,open,high,low,close,tick_volume,spread\n")
    desk = server.Desk(str(csv_path), 200.0, 1.0, autorun=False)
    writes = []
    orig_save = desk._save_ingest_state
    monkeypatch.setattr(desk, "_save_ingest_state", lambda: (writes.append(1), orig_save()))
    try:
        desk.record_ingest("rejected", "bad 1")
        desk.record_ingest("rejected", "bad 2")
        desk.record_ingest("rejected", "bad 3")
        assert desk.ingest_rejects == 3
        assert len(writes) == 1
    finally:
        desk.close()
