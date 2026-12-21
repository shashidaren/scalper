from datetime import datetime, timedelta, timezone

from gold_bot import alerts, consensus_alerts, live_alerts, notify
from tests.test_guide import _three_days


class FakeTG(notify.Telegram):
    def __init__(self):
        super().__init__(token="t", chat_id="c", tz="Asia/Kuala_Lumpur")
        self.msgs = []

    def send(self, text, silent=False):
        self.msgs.append((text, silent))
        self.sent += 1
        return True


def _result(side="BUY", buys=5, sells=0, price=3660.0, t="2026-12-16T15:00:00",
            stop=3655.0, targets=None, t15="bullish", t1h="bullish", vwap=3658.0,
            atr=4.0, bid=3659.7, ask=3660.1):
    indication = "HOLD" if max(buys, sells) < 4 else ("BUY" if buys > sells else "SELL")
    if side == "HOLD":
        indication = "HOLD"
    neutral = max(0, 7 - buys - sells)
    lv_side = "long" if indication == "BUY" else "short" if indication == "SELL" else None
    entry = ask if lv_side == "long" else bid
    if targets is None:
        targets = ([3665.0, 3668.0, 3671.0] if lv_side == "long"
                   else [3655.0, 3652.0, 3649.0])
    levels = None
    if lv_side:
        levels = {
            "side": lv_side,
            "entry": entry,
            "stop": stop,
            "risk": abs(entry - stop),
            "targets": targets,
            "sl_source": "structure swing low" if lv_side == "long" else "structure swing high",
            "tp_sources": ["structure", "1.5R", "2.0R"],
        }
    votes = (
        [{"name": f"V{i}", "vote": "BUY", "detail": ""} for i in range(buys)]
        + [{"name": f"S{i}", "vote": "SELL", "detail": ""} for i in range(sells)]
        + [{"name": f"N{i}", "vote": "NEUTRAL", "detail": ""} for i in range(neutral)]
    )
    return {
        "ready": True,
        "price": price,
        "time": t,
        "votes": votes,
        "buy_votes": buys,
        "sell_votes": sells,
        "neutral_votes": neutral,
        "total_votes": 7,
        "indication": indication,
        "atr": atr,
        "levels": levels,
        "facts": {
            "trend_15m": {"direction": t15, "bars": 60},
            "trend_1h": {"direction": t1h, "bars": 60},
            "vwap": vwap,
        },
        "quote": {"bid": bid, "ask": ask, "point_size": 0.01, "time_utc": t},
    }


def _timing(status="WAIT — RISK NOT VERIFIED", side="BUY", passed=True, reason="ok"):
    return {"status": status, "side": side, "technical_checks_passed": passed, "reason": reason}


def _bar(close=3660.0, offset_min=0):
    t = datetime(2026, 12, 16, 15, 0) + timedelta(minutes=offset_min)
    return {"time": t, "open": close - 0.5, "high": close + 0.5,
            "low": close - 0.5, "close": close, "volume": 100}


def test_parsers_and_quote_validation():
    assert consensus_alerts.parse_bool("1", False) is True
    assert consensus_alerts.parse_bool("off", True) is False
    assert consensus_alerts.parse_bool("bogus", True) is True
    assert consensus_alerts.parse_int("99", 5, 4, 7) == 7
    assert consensus_alerts.parse_int("1", 5, 4, 7) == 4
    assert consensus_alerts.parse_int("bad", 5, 4, 7) == 5

    assert consensus_alerts.quote_from_status(
        {"bid": 3650.0, "ask": 3650.5, "point_size": 0.01, "quote_time_utc": "t"}
    )["ask"] == 3650.5
    assert consensus_alerts.quote_from_status({"bid": 3651.0, "ask": 3650.0}) is None
    assert consensus_alerts.quote_from_status({"bid": float("nan"), "ask": 3650.0}) is None
    assert consensus_alerts.quote_from_status({}) is None

    assert alerts.parse_telegram_events(None) == alerts.DEFAULT_LIVE_TELEGRAM_EVENTS
    assert alerts.parse_telegram_events("ALL") == alerts.ALL_ZONE_EVENTS
    assert alerts.parse_telegram_events("NONE") == frozenset()
    assert alerts.parse_telegram_events("trigger, fake, target") == frozenset({"TRIGGER", "TARGET"})


def test_zone_default_filter_mutes_clutter_and_orphan_invalid(tmp_path):
    bars = _three_days([4000, 4010, 4000], [4000, 4010, 4000], [4005, 4005])
    base = len(bars) - 78
    tg = FakeTG()
    a = alerts.Alerter(
        tg, state_file=tmp_path / "s.json",
        telegram_events=alerts.DEFAULT_LIVE_TELEGRAM_EVENTS,
    )
    out = a.observe(bars, base + 2)
    assert any(r["event"] == "STALK" for r in out)
    # STALK stays in the dashboard feed, never sent to Telegram.
    assert tg.msgs == []
    assert any(r["event"] == "STALK" and not r["sent"] for r in a.feed)

    # An unannounced stalked zone closing through its stop must NOT send an orphan INVALID.
    zone = next(v["zone"] for v in a.zones.values() if v["zone"]["side"] == "short")
    t = bars[base + 3]["time"]
    stop_bar = {"time": t, "open": zone["stop"], "high": zone["stop"] + 2.0,
                "low": zone["stop"], "close": zone["stop"] + 1.0, "volume": 100, "spread": 0.3}
    inv = a.observe(bars[:base + 3] + [stop_bar], base + 3)
    assert any(r["event"] == "INVALID" and not r["sent"] for r in inv)
    assert tg.msgs == []

    # TRIGGER -> TARGET -> STOP still buzz on Telegram.
    tg2 = FakeTG()
    a2 = alerts.Alerter(
        tg2, state_file=tmp_path / "s2.json",
        telegram_events=alerts.DEFAULT_LIVE_TELEGRAM_EVENTS,
    )
    a2.observe(bars, base + 2)
    z2 = next(v["zone"] for v in a2.zones.values() if v["zone"]["side"] == "short")
    rip = {"time": t, "open": z2["hi"] - 0.3, "high": z2["hi"] + 0.4,
           "low": z2["lo"] - 0.5, "close": z2["lo"], "volume": 100, "spread": 0.3}
    a2.observe(bars[:base + 3] + [rip], base + 3)
    assert len(tg2.msgs) == 1 and tg2.msgs[0][1] is False and "REJECTION OBSERVED" in tg2.msgs[0][0]


def test_consensus_option_a_lifecycle_and_cooldown():
    tg = FakeTG()
    ca = consensus_alerts.ConsensusAlerter(
        telegram=tg, enabled=True, send=True, min_votes=5, send_wait=True, cooldown_bars=3
    )

    # 4/7 stays quiet (below min_votes=5).
    out = ca.observe([_bar()], {}, result=_result(buys=4, sells=0), timing=_timing())
    assert out == [] and tg.msgs == []

    # Idle H1_CONFLICT / SPREAD stay suppressed even at 6/7.
    assert ca.observe(
        [_bar()], {}, result=_result(buys=6),
        timing=_timing("WAIT — 1H CONFLICT", passed=False),
    ) == []
    assert ca.observe(
        [_bar()], {}, result=_result(buys=6),
        timing=_timing("WAIT — SPREAD", passed=False),
    ) == []

    # 5/7 extended -> silent WAIT FOR PULLBACK (no strength hype, no chasing Entry ref).
    out = ca.observe(
        [_bar(offset_min=5)], {}, result=_result(buys=5, sells=0, vwap=3650.0),
        timing=_timing("WAIT — EXTENDED", passed=False, reason="Extended above VWAP; wait for pullback."),
    )
    assert [r["event"] for r in out] == ["CONSENSUS_WAIT"]
    pullback_msg, pullback_silent = tg.msgs[-1]
    assert pullback_silent is True
    assert "Sent " in pullback_msg
    assert "M5 bar opened 16 Dec 23:05 Asia/Kuala_Lumpur" in pullback_msg
    assert "WAIT FOR PULLBACK" in pullback_msg and "BUY bias (5/7 · extended +2.52×ATR)" in pullback_msg
    assert "VERY STRONG" not in pullback_msg and "STRONG" not in pullback_msg
    assert "Entry ref" not in pullback_msg
    assert "Pullback zone: $3,650.00–$3,656.00 (VWAP to +1.5×ATR)" in pullback_msg

    # Repeated PULLBACK stays silent.
    assert ca.observe(
        [_bar(offset_min=10)], {}, result=_result(buys=5),
        timing=_timing("WAIT — EXTENDED", passed=False),
    ) == []

    # Transition PULLBACK -> CONFIRMATION emits 1 silent update with levels + discipline cap.
    out = ca.observe(
        [_bar(offset_min=15)], {}, result=_result(buys=5),
        timing=_timing("WAIT — BUY CONFIRMATION", passed=False, reason="Wait for bullish close."),
    )
    assert [r["event"] for r in out] == ["CONSENSUS_WAIT"]
    conf_msg, conf_silent = tg.msgs[-1]
    assert conf_silent is True and "WAIT FOR CONFIRMATION" in conf_msg
    assert "STRONG" not in conf_msg and "Entry ref" in conf_msg
    assert "Entry discipline (BUY): aim ≤ $3,659.00 (1.5R to TP1) · hard cap $3,660.00 (1.0R)" in conf_msg

    # Upgrade to 6/7 READY -> BUZZ with VERY STRONG + confluence + far edge + vote names.
    guide_res = {
        "ok": True,
        "zones": [{"side": "long", "kind": "prev <VAL>", "lo": 3657.0, "hi": 3659.0,
                   "status": "armed", "tradeable": True, "ready": True}],
    }
    out = ca.observe(
        [_bar(offset_min=20)], {}, guide_result=guide_res,
        result=_result(buys=6, sells=1, stop=3655.0),
        timing=_timing("WAIT — RISK NOT VERIFIED", passed=True),
    )
    assert [r["event"] for r in out] == ["CONSENSUS_READY"]
    msg, silent = tg.msgs[-1]
    assert silent is False
    assert "VERY STRONG" in msg and "(6/7)" in msg
    assert "Agree:" in msg and "Dissent:" in msg
    assert "A+ confluence" in msg and "&lt;VAL&gt;" in msg and "far edge $3,657.00" in msg
    assert "Entry discipline (BUY): aim ≤ $3,659.00 (1.5R to TP1) · hard cap $3,660.00 (1.0R)" in msg
    assert "current ref above 1.0R cap" in msg
    assert "1.0R" in msg or "0.9R" in msg  # computed from list[float] targets

    # Holding READY (even 6/7 -> 7/7) does not re-buzz.
    assert ca.observe(
        [_bar(offset_min=25)], {}, result=_result(buys=7, sells=0, stop=3655.0),
        timing=_timing("WAIT — RISK NOT VERIFIED", passed=True),
    ) == []

    # Closed M5 breaks reference stop -> buzz INVALID + Prior ref SL + cooldown=3 bars.
    out = ca.observe(
        [_bar(close=3654.5, offset_min=30)], {}, result=_result(buys=5, sells=0, price=3654.5),
        timing=_timing("WAIT — RISK NOT VERIFIED", passed=True),
    )
    assert [r["event"] for r in out] == ["CONSENSUS_INVALID"]
    assert tg.msgs[-1][1] is False and "SETUP INVALID" in tg.msgs[-1][0]
    assert "Prior ref SL $3,655.00" in tg.msgs[-1][0]
    assert "broke reference stop" in tg.msgs[-1][0]

    # Next 2 bars (cooldown 2, 1) stay suppressed; 3rd bar can re-arm.
    assert ca.observe([_bar(offset_min=35)], {}, result=_result(buys=6), timing=_timing()) == []
    assert ca.observe([_bar(offset_min=40)], {}, result=_result(buys=6), timing=_timing()) == []
    out = ca.observe([_bar(offset_min=45)], {}, result=_result(buys=6), timing=_timing())
    assert [r["event"] for r in out] == ["CONSENSUS_READY"]


def test_ready_sell_stop_breach_is_reported_before_majority_loss():
    tg = FakeTG()
    ca = consensus_alerts.ConsensusAlerter(telegram=tg, min_votes=5)

    # Arm a READY SELL with a protective stop above its entry reference.
    out = ca.observe(
        [_bar(close=3674.0)], {},
        result=_result(side="SELL", buys=0, sells=5, price=3674.0,
                       t="2026-12-17T08:35:00", stop=3676.54),
        timing=_timing("WAIT — RISK NOT VERIFIED", side="SELL", passed=True),
    )
    assert [r["event"] for r in out] == ["CONSENSUS_READY"]

    # Reproduce the reported invalidation: no majority and close above the
    # stored SELL stop. The stop breach must not be hidden by the HOLD branch.
    out = ca.observe(
        [_bar(close=3677.19, offset_min=5)], {},
        result=_result(side="SELL", buys=1, sells=3, price=3677.19,
                       t="2026-12-17T08:40:00", stop=3676.54),
        timing=_timing("WAIT FOR ALIGNMENT", side="SELL", passed=False),
    )
    assert [r["event"] for r in out] == ["CONSENSUS_INVALID"]
    text = tg.msgs[-1][0]
    assert "Closed M5 ($3,677.19) broke reference stop ($3,676.54)" in text
    assert "also lost 4-of-7 majority (1 BUY / 3 SELL / 3 NEUTRAL)" in text


def test_consensus_wait_invalidation_is_silent_and_send_wait_false_skips_wait():
    tg = FakeTG()
    ca = consensus_alerts.ConsensusAlerter(telegram=tg, min_votes=5, send_wait=True)
    ca.observe(
        [_bar()], {}, result=_result(buys=5),
        timing=_timing("WAIT — EXTENDED", passed=False),
    )
    out = ca.observe(
        [_bar(offset_min=5)], {}, result=_result(buys=3, sells=2),
        timing=_timing("WAIT FOR ALIGNMENT", passed=False),
    )
    assert out == []  # one transient soft failure is retained
    out = ca.observe(
        [_bar(offset_min=10)], {}, result=_result(buys=3, sells=2),
        timing=_timing("WAIT FOR ALIGNMENT", passed=False),
    )
    assert [r["event"] for r in out] == ["CONSENSUS_INVALID"]
    inv_msg, inv_silent = tg.msgs[-1]
    assert inv_silent is True  # silent because it was only WAIT
    assert "WAIT CANCELLED" in inv_msg and "Never turned READY" in inv_msg
    assert "price may still reach the prior zone" in inv_msg
    assert "not an active entry signal" in inv_msg
    assert "does not place or cancel broker orders" in inv_msg
    assert "Prior ref SL" not in inv_msg
    assert "3 BUY / 2 SELL / 2 NEUTRAL" in inv_msg

    # SELL-side pullback zone, wide-zone flag, and 1.5R/1.0R entry discipline.
    sell_res = _result(
        side="SELL", buys=0, sells=6, price=3670.0, stop=3685.0,
        targets=[3675.0, 3670.0, 3665.0], vwap=3680.0, atr=4.0,
        bid=3679.5, ask=3680.0,
    )
    pb_line = consensus_alerts._pullback_zone_line(sell_res, "SELL")
    assert pb_line == "Pullback zone: $3,674.00–$3,680.00 (-1.5×ATR to VWAP); SL/TP recalculate once price resets."
    disc_line = consensus_alerts._entry_discipline_line(sell_res, "SELL")
    assert disc_line == "Entry discipline (SELL): aim ≥ $3,681.00 (1.5R to TP1) · hard cap $3,680.00 (1.0R) — skip below (current ref below 1.0R cap — consider skipping)."
    conf = consensus_alerts._zone_confluence(
        "SELL",
        {"ok": True, "zones": [{"side": "short", "kind": "LVN rip-sell", "lo": 3677.0,
                                "hi": 3683.0, "status": "armed", "tradeable": True, "ready": False}]},
        atr=4.0,
    )
    assert "far edge $3,683.00" in conf and "wide zone (>1×ATR)" in conf

    tg2 = FakeTG()
    ca2 = consensus_alerts.ConsensusAlerter(telegram=tg2, min_votes=5, send_wait=False)
    out = ca2.observe(
        [_bar()], {}, result=_result(buys=6),
        timing=_timing("WAIT — EXTENDED", passed=False),
    )
    assert [r["event"] for r in out] == ["CONSENSUS_WAIT"]
    assert tg2.msgs == []  # dashboard-only unless explicitly enabled
    out = ca2.observe([_bar(offset_min=5)], {}, result=_result(buys=6), timing=_timing())
    assert [r["event"] for r in out] == ["CONSENSUS_READY"]
    assert len(tg2.msgs) == 1 and tg2.msgs[0][1] is False


def test_live_alerts_runs_consensus_even_when_zone_guide_unavailable(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("GOLD_LIVE_ALERTS=1\nTELEGRAM_BOT_TOKEN=t\nTELEGRAM_CHAT_ID=c\n")
    monkeypatch.setattr(live_alerts.notify, "ENV_FILE", env)
    monkeypatch.delenv("GOLD_LIVE_ALERTS", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("GOLD_ZONE_TELEGRAM_EVENTS", raising=False)
    monkeypatch.delenv("GOLD_CONSENSUS_ALERTS", raising=False)
    monkeypatch.delenv("GOLD_CONSENSUS_MIN_VOTES", raising=False)
    monkeypatch.delenv("GOLD_CONSENSUS_SEND_WAIT", raising=False)
    monkeypatch.delenv("GOLD_CONSENSUS_COOLDOWN_BARS", raising=False)

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    t = (now - timedelta(minutes=10)).replace(tzinfo=None)
    bar = lambda ts: {"time": ts, "open": 100, "high": 101, "low": 99,
                      "close": 100, "volume": 10, "spread": 0.1}
    status = {"active": True, "connected": True, "market_data_stale": False,
              "quote_fresh": True, "quote_time_utc": now.replace(tzinfo=None).isoformat(),
              "bid": 100.0, "ask": 100.2, "point_size": 0.01}

    monitor = live_alerts.LiveAlerts(200, 1)
    assert monitor.status()["zone_telegram_events"] == ["INVALID", "STOP", "TARGET", "TRIGGER"]
    assert monitor.status()["consensus"]["enabled"] is True
    assert monitor.status()["consensus"]["min_votes"] == 5

    calls = []
    monkeypatch.setattr(
        live_alerts.live_guide, "compute",
        lambda *args: {"ok": False, "reason": "Prior RTH history is incomplete"},
    )
    monkeypatch.setattr(
        monitor.consensus_alerter, "observe",
        lambda bars, st, guide_result=None: calls.append((bars[-1]["time"], guide_result["ok"])),
    )

    first = bar(t)
    second = bar(t + timedelta(minutes=5))
    monitor.submit([first], status)
    monitor.submit([first, second], status)
    monitor.jobs.join()
    assert calls == [(second["time"], False)]
    st = monitor.status()
    assert "consensus alerts active" in st["warning"]
    st["zone_telegram_events"].append("MUTATED")
    assert "MUTATED" not in monitor.status()["zone_telegram_events"]
    monitor.stop()
