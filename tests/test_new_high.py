"""Tests for the new five-day-high live-signal logic.

Covers the frozen 2026-12-23 rule (state, trigger, guards), the live record
shape the journal and paper bot accept (NEW_HIGH, 48-hour hold, one trigger per
state, weekend-flat, H1 ATR geometry), and the disabled-by-default behavior.

No test here asserts an edge — several assert the opposite: thin history is
left alone and the signal is never presented as proven.
"""
from datetime import datetime, timedelta

import pytest

from gold_bot import new_high
from gold_bot.journal import Journal

START = datetime(2026, 1, 15, 0, 0)     # Thursday, UTC
N = 2210
CFG = new_high.NewHighConfig(enabled=True)


def _bars(high_by_index, n=N, spread=0.3):
    bars = []
    for i in range(n):
        bars.append({"time": START + timedelta(minutes=5 * i), "open": 5000,
                     "high": float(high_by_index.get(i, 5000)),
                     "low": 4999, "close": 5000,
                     "volume": 100.0, "spread": float(spread)})
    return bars


def _high_bars(*indices):
    return {i: 5050.0 for i in indices}


def _config(monkeypatch=None, **kw):
    if monkeypatch is not None:
        monkeypatch.setenv("GOLD_NEW_HIGH", "1")
    cfg = new_high.config_from_env()
    if kw:
        import dataclasses
        cfg = dataclasses.replace(cfg, **kw)
    return cfg


# ------------------------------------------------------------------ config

def test_new_high_disabled_by_default(monkeypatch):
    monkeypatch.delenv("GOLD_NEW_HIGH", raising=False)
    cfg = new_high.config_from_env()
    assert cfg.enabled is False
    assert cfg.day_bars == 276
    assert cfg.max_hold_bars == 48 * 12


def test_new_high_enabled_by_env(monkeypatch):
    monkeypatch.setenv("GOLD_NEW_HIGH", "1")
    assert new_high.config_from_env().enabled is True


# ------------------------------------------------------------------- state

def test_state_true_when_last_day_beats_prior_days():
    bars = _bars(_high_bars(N - 1))
    assert new_high.state_at(bars, N - 1, CFG) is True


def test_state_false_when_prior_day_is_higher():
    # the prior day (the 276 bars immediately before the last day) prints a
    # higher high than the last day -> the state is false
    bars = _bars(_high_bars(1800, N - 1))
    assert new_high.state_at(bars, N - 1, CFG) is False


def test_state_false_when_last_day_is_flat():
    bars = _bars({})
    assert new_high.state_at(bars, N - 1, CFG) is False


def test_state_none_when_history_is_short():
    bars = _bars({10: 5050.0}, 100)
    assert new_high.state_at(bars, 99, CFG) is None


# ----------------------------------------------------------------- trigger

def test_first_close_triggers_after_a_day_without_state():
    bars = _bars(_high_bars(N - 1))
    ready, reason = new_high.ready_for_trigger(bars, N - 1, CFG)
    assert ready and reason is None


def test_same_region_does_not_trigger_replay():
    # 5050 set at bar N-1 AND within the last day (same state region):
    # the state is still active -> no trigger on the later bar.
    bars = _bars(_high_bars(N - 31, N - 1))
    ready, reason = new_high.ready_for_trigger(bars, N - 1, CFG)
    assert not ready and "already active" in reason


def test_trigger_blocked_when_state_was_true_in_prior_day():
    # the state region began within the preceding full day, so the preceding
    # day was not state-free (bars N-271, N-270 are inside the last day;
    # use a bar pair in the state day)
    bars = _bars(_high_bars(N - 271, N - 1))
    ready, reason = new_high.ready_for_trigger(bars, N - 1, CFG)
    assert not ready and "already active" in reason


def test_trigger_blocked_by_gap_before_trigger():
    bars = _bars(_high_bars(N - 1))
    # push the trigger bar 45 minutes past its predecessor
    bars[N - 1] = {**bars[N - 1], "time": bars[N - 1]["time"] + timedelta(minutes=45)}
    ready, reason = new_high.ready_for_trigger(bars, N - 1, CFG)
    assert not ready and "gap" in reason


def test_trigger_blocked_on_weekend_bars():
    # bare bars re-timed so the trigger bar is Friday 21:00 UTC
    bars = _bars(_high_bars(N - 1))
    fri = datetime(2026, 1, 16, 21, 0)                              # Friday
    for i in range(N):
        bars[i] = {**bars[i], "time": fri - timedelta(minutes=5 * (N - 1 - i))}
    ready, reason = new_high.ready_for_trigger(bars, N - 1, CFG)
    assert not ready and "Weekend" in reason


def test_history_warmup_gate():
    bars = _bars(_high_bars(N - 1), 500)
    ready, reason = new_high.ready_for_trigger(bars, 499, CFG)
    assert not ready and "Warming up" in reason


# --------------------------------------------------------------- evaluate

def test_evaluate_returns_frozen_geometry():
    bars = _bars(_high_bars(N - 1))
    out = new_high.evaluate(bars, N - 1, CFG)
    assert out["ready"] and out["trigger"] and out["state"] is True
    assert out["side"] == "long"
    entry = out["entry"]
    assert out["close"] == entry
    assert out["atr_1h"] > 0
    assert out["stop"] == pytest.approx(entry - 1.5 * out["atr_1h"])
    assert out["target"] == pytest.approx(entry + 3.0 * out["atr_1h"])
    # 48h limit: 576 M5 bars
    assert CFG.max_hold_bars == 48 * 12
    assert out["time"] == bars[N - 1]["time"].isoformat()


def test_disabled_config_never_ready(monkeypatch):
    monkeypatch.delenv("GOLD_NEW_HIGH", raising=False)
    bars = _bars(_high_bars(N - 1))
    out = new_high.evaluate(bars, N - 1, new_high.config_from_env())
    assert out["ready"] is False
    assert "switched off" in out["reason"]


def test_status_block_never_raises_on_malformed_bars():
    out = new_high.status([{"time": datetime.now(), "close": None}])
    assert out["ready"] is False
    assert out["enabled"] is False or isinstance(out["reason"], str)


# -------------------------------------------------------- journal plumbing

class _FakeTelegram:
    enabled = False

    def stamp(self, value=None):
        return str(value or "now")

    def send(self, text, silent=False):
        raise AssertionError("disabled fake telegram should not send")


def test_journal_records_new_high_with_per_signal_hold_bars(tmp_path):
    j = Journal(_FakeTelegram(), enabled=True, send_telegram=False,
                path=tmp_path / "j.jsonl")
    rec = {"event": "NEW_HIGH", "time": "2026-01-15T00:00:00", "price": 5000.0,
           "side": "long", "entry": 5000.0, "stop": 4985.0, "t1": 5030.0,
           "max_hold_bars": 3, "fill": 5002.0}
    opened = j.open_from_record(rec, "NEW_HIGH")
    assert opened is not None
    assert opened["source"] == "NEW_HIGH"
    assert opened["entry"] == 5002.0
    assert opened["max_hold_bars"] == 3
    bars = [
        {"time": "2026-01-15T00:05:00", "high": 5005, "low": 4998, "close": 5002},
        {"time": "2026-01-15T00:10:00", "high": 5004, "low": 4999, "close": 5001},
        {"time": "2026-01-15T00:15:00", "high": 5003, "low": 4997, "close": 5000},
    ]
    closes = j.check_outcomes(bars, 2)
    assert closes and closes[0]["outcome"] == "timeout"
    assert closes[0]["bars_held"] == 3


def test_journal_rejects_unknown_sources(tmp_path):
    j = Journal(_FakeTelegram(), enabled=True, send_telegram=False,
                path=tmp_path / "j.jsonl")
    rec = {"event": "NEW_HIGH", "time": "2026-01-15T00:00:00", "price": 5000.0,
           "side": "long", "entry": 5000.0, "stop": 4985.0, "t1": 5030.0}
    # a source not matched to the record event is fine (journal books by event)
    assert j.open_from_record({**rec, "event": "NOPE"}, "NOPE") is None


def test_paper_accepts_new_high_source(tmp_path):
    from gold_bot import paper
    from datetime import timezone

    p = paper.PaperSimulator(enabled=True, path=tmp_path / "p.jsonl")
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    p.quote({"quote_time_utc": t.isoformat(), "bid": 5000.0, "ask": 5000.2})
    rec = {"event": "NEW_HIGH", "time": (t - timedelta(minutes=6)).isoformat(),
           "side": "long", "stop": 4985.0, "t1": 5030.0}
    p.open_signal(rec, "NEW_HIGH", {"quote_time_utc": t.isoformat(), "bid": 5000.0, "ask": 5000.2})
    assert p.position is not None
    assert p.position["source"] == "NEW_HIGH"
    assert p.position["stop"] == 4985.0


def test_paper_ignores_unknown_events(tmp_path):
    from gold_bot import paper
    from datetime import timezone

    p = paper.PaperSimulator(enabled=True, path=tmp_path / "p.jsonl")
    t = datetime.now(timezone.utc).replace(tzinfo=None)
    p.quote({"quote_time_utc": t.isoformat(), "bid": 5000.0, "ask": 5000.2})
    p.open_signal({"event": "NOPE", "time": (t - timedelta(minutes=6)).isoformat(),
                   "side": "long", "stop": 4985.0, "t1": 5030.0},
                  "NOPE", {"quote_time_utc": t.isoformat(), "bid": 5000.0, "ask": 5000.2})
    assert p.position is None


# --------------------------------------------- live-alerts plumbing (real)

def test_live_alerts_journals_new_high_once(tmp_path, monkeypatch):
    from gold_bot import live_alerts
    from gold_bot.journal import Journal

    class FakeTelegram:
        enabled = False

        def stamp(self, value=None):
            return str(value or "now")

        def send(self, text, silent=False):
            raise AssertionError("disabled fake telegram should not send")

    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    monkeypatch.setenv("GOLD_NEW_HIGH", "1")
    monkeypatch.setenv("GOLD_JOURNAL", "1")
    monitor = live_alerts.LiveAlerts(200, 1)
    monitor.journal = Journal(FakeTelegram(), enabled=True, send_telegram=False,
                              path=tmp_path / "j.jsonl")
    bars = _bars({N - 1: 5050.0})
    last_time = bars[N - 1]["time"]
    status = {"active": True, "connected": True, "quote_fresh": True,
              "market_data_stale": False, "bid": 5000.0, "ask": 5000.3,
              "quote_time_utc": (last_time + timedelta(minutes=5)).isoformat()}

    first = monitor._journal_new_high(bars, status, {"ok": True})
    assert first is not None
    assert first["source"] == "NEW_HIGH"
    assert first["side"] == "long"
    assert first["max_hold_bars"] == CFG.max_hold_bars
    assert first["max_hold_bars"] == 576          # 48h on M5
    # one trigger per bar: the second call must be a no-op
    assert monitor._journal_new_high(bars, status, {"ok": True}) is None
    # the record survives the journal and is listed as open
    assert monitor.status()["new_high_journal"]["recorded_candidates"] == 1
    assert monitor.status()["new_high_journal"]["open"] == 1
    j_meta = monitor.journal.open_trades[first["journal_id"]]
    assert j_meta["source"] == "NEW_HIGH" and j_meta["side"] == "long"


def test_live_alerts_new_high_gated_by_env(tmp_path, monkeypatch):
    from gold_bot import live_alerts
    from gold_bot.journal import Journal

    class FakeTelegram:
        enabled = False

        def stamp(self, value=None):
            return str(value or "now")

        def send(self, text, silent=False):
            raise AssertionError("disabled fake telegram should not send")

    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    monkeypatch.delenv("GOLD_NEW_HIGH", raising=False)
    monkeypatch.setenv("GOLD_JOURNAL", "1")
    monitor = live_alerts.LiveAlerts(200, 1)
    monitor.journal = Journal(FakeTelegram(), enabled=True, send_telegram=False,
                              path=tmp_path / "j.jsonl")
    bars = _bars({N - 1: 5050.0})
    status = {"active": True, "connected": True, "quote_fresh": True,
              "market_data_stale": False, "bid": 5000.0, "ask": 5000.3,
              "quote_time_utc": bars[N - 1]["time"].isoformat()}
    assert monitor._journal_new_high(bars, status, {"ok": True}) is None
    assert monitor.status()["new_high_journal"]["recorded_candidates"] == 0


def test_live_alerts_new_high_rejects_stale_feed(tmp_path, monkeypatch):
    from gold_bot import live_alerts
    from gold_bot.journal import Journal

    class FakeTelegram:
        enabled = False

        def stamp(self, value=None):
            return str(value or "now")

        def send(self, text, silent=False):
            raise AssertionError("disabled fake telegram should not send")

    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    monkeypatch.setenv("GOLD_NEW_HIGH", "1")
    monkeypatch.setenv("GOLD_JOURNAL", "1")
    monitor = live_alerts.LiveAlerts(200, 1)
    monitor.journal = Journal(FakeTelegram(), enabled=True, send_telegram=False,
                              path=tmp_path / "j.jsonl")
    bars = _bars({N - 1: 5050.0})
    status = {"active": False, "connected": False, "quote_fresh": False,
              "market_data_stale": True, "bid": 5000.0, "ask": 5000.3,
              "quote_time_utc": bars[N - 1]["time"].isoformat()}
    assert monitor._journal_new_high(bars, status, {"ok": True}) is None
