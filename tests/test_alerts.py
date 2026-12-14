import json
from datetime import datetime, timedelta
from pathlib import Path

from gold_bot import alerts, engine, notify
from tests.test_guide import _three_days, RTH_OPEN


class FakeTG(notify.Telegram):
    def __init__(self):
        super().__init__(token="t", chat_id="c", tz="Asia/Kuala_Lumpur")
        self.msgs = []

    def send(self, text, silent=False):
        self.msgs.append((text, silent))
        self.sent += 1
        return True


def _alerter(tmp_path, tg=None):
    return alerts.Alerter(tg or FakeTG(), state_file=tmp_path / "state.json")


def test_env_file_loads_without_overriding(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('TELEGRAM_BOT_TOKEN="abc"\nTELEGRAM_CHAT_ID=42 # me\n'
                   "TELEGRAM_TIMEZONE=Asia/Kuala_Lumpur\n# comment\n")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "7")
    d = notify.load_env(env)
    assert d["TELEGRAM_BOT_TOKEN"] == "abc" and d["TELEGRAM_CHAT_ID"] == "42"
    import os
    assert os.environ["TELEGRAM_BOT_TOKEN"] == "abc"
    assert os.environ["TELEGRAM_CHAT_ID"] == "7"          # existing env wins


def test_stamp_uses_configured_timezone():
    tg = FakeTG()
    assert tg.stamp(datetime(2026, 12, 7, 22, 0)).startswith("08 Dec 06:00")
    assert "Kuala_Lumpur" in tg.stamp(datetime(2026, 12, 7, 22, 0))


def test_unconfigured_telegram_is_silent_noop():
    tg = notify.Telegram(token="", chat_id="")
    assert tg.enabled is False and tg.send("x") is False


def test_stalk_then_trigger_then_target_then_burned(tmp_path):
    # two days of value ~4001..4008.5, day 3 opens inside -> fade zones.
    # (In this fixture the POC sits on VAL, so the long side is no-fly —
    # which is correct — so the walk-through uses the SHORT zone at VAH.)
    bars = _three_days([4000, 4010, 4000], [4000, 4010, 4000], [4005, 4005])
    base = len(bars) - 78                      # first bar of day 3
    tg = FakeTG()
    a = _alerter(tmp_path, tg)
    out = a.observe(bars, base + 2)
    stalk = [r for r in out if r["event"] == "STALK"]
    assert stalk and all("Entry zone $" in r["text"] and "Missing:" in r["text"]
                         and "Kuala_Lumpur" in r["text"] for r in stalk)
    zone = next(v["zone"] for v in a.zones.values() if v["zone"]["side"] == "short")
    # 2) a rally into the short zone that closes back down = trigger
    t = bars[base + 3]["time"]
    rip = {"time": t, "open": zone["hi"] - 0.3, "high": zone["hi"] + 0.4,
           "low": zone["lo"] - 0.5, "close": zone["lo"], "volume": 100, "spread": .3}
    bars2 = bars[:base + 3] + [rip]
    out = a.observe(bars2, len(bars2) - 1)
    trig = [r for r in out if r["side"] == "short"]
    assert [r["event"] for r in trig] == ["TRIGGER"]
    assert "size" in trig[0]["text"] and "at risk" in trig[0]["text"] and "No order placed" in trig[0]["text"]
    assert tg.msgs[-1][1] is False                      # TRIGGER is not silent
    # 3) drop through TP1 and TP2 -> two TARGET alerts
    t2 = t + timedelta(minutes=5)
    drop = {"time": t2, "open": zone["lo"], "high": zone["lo"] + 0.1,
            "low": zone["t2"] - 0.1, "close": zone["t2"], "volume": 100, "spread": .3}
    bars3 = bars2 + [drop]
    out = a.observe(bars3, len(bars3) - 1)
    tgt = [r for r in out if r["event"] == "TARGET"]
    assert len(tgt) == 2 and "TP1" in tgt[0]["text"] and "TP2" in tgt[1]["text"]
    # 4) stop traded -> STOP, and the level is burned for this session
    t3 = t2 + timedelta(minutes=5)
    squeeze = {"time": t3, "open": zone["t2"], "high": zone["stop"] + 1,
               "low": zone["t2"], "close": zone["stop"] + 0.5, "volume": 100, "spread": .3}
    bars4 = bars3 + [squeeze]
    out = a.observe(bars4, len(bars4) - 1)
    assert any(r["event"] == "STOP" for r in out)
    key = next(k for k, v in a.zones.items() if v["zone"]["side"] == "short")
    assert a.zones[key]["state"] == "burned"
    # same session, price back at the zone: no new STALK / TRIGGER for it
    bars5 = bars4 + [dict(rip, time=t3 + timedelta(minutes=5))]
    out = a.observe(bars5, len(bars5) - 1)
    assert not [r for r in out if r["side"] == "short" and r["event"] in ("STALK", "TRIGGER")]
    st = json.loads((tmp_path / "state.json").read_text())
    assert st["zones"][key]["state"] == "burned"


def test_restart_does_not_reannounce(tmp_path):
    bars = _three_days([4000, 4010, 4000], [4000, 4010, 4000], [4005, 4005])
    base = len(bars) - 78
    a = _alerter(tmp_path)
    first = a.observe(bars, base + 2)
    assert first
    b = _alerter(tmp_path)                      # new process, same state file
    assert b.observe(bars, base + 3) == [] or all(r["event"] != "STALK" for r in b.observe(bars, base + 3))


def test_zone_key_ignores_atr_wobble():
    z1 = {"side": "long", "kind": "prev VAL", "level": 4000.0, "entry": 4000.1, "lo": 3999.5, "hi": 4000.5}
    z2 = dict(z1, lo=3999.2, hi=4000.8, entry=4000.0, kind="prev VAL")
    assert alerts.zone_key(z1) == alerts.zone_key(z2)
    lvn1 = {"side": "long", "kind": "LVN dip-buy (1 test)", "level": 3990.0, "entry": 3990}
    lvn2 = dict(lvn1, kind="LVN dip-buy (2 test)")
    assert alerts.zone_key(lvn1) == alerts.zone_key(lvn2)


def test_real_data_dry_run_is_not_spammy(tmp_path):
    bars = engine.load_bars()
    a = _alerter(tmp_path)
    from gold_bot import guide
    modes = []
    emitted = []
    for i in range(700, len(bars)):
        g = guide.compute(bars, i)
        if g.get("ok"):
            modes.append((g["time"], g["mode"]))
        emitted.extend(a.observe(bars, i, g=g))
    expected = [t for (t, mode), (_, previous) in zip(modes[1:], modes)
                if mode != previous]
    actual = [r["time"] for r in emitted if r["event"] == "MODE"]
    # The recorded fixture spans multiple sessions: session boundaries and
    # opening confirmation are genuine transitions, not duplicate alerts.
    assert actual == expected
    # Per-stream spam guards. Every event here is a real state transition,
    # so the guards bound the *rate*, not the absolute count: the fixture
    # spans ~11 days of M5 bars.
    counts = {}
    for r in emitted:
        counts[r["event"]] = counts.get(r["event"], 0) + 1
    days = (bars[-1]["time"] - bars[700]["time"]).total_seconds() / 86400
    for event, per_day in (("STALK", 6), ("TRIGGER", 3), ("STOP", 3),
                           ("TARGET", 3), ("INVALID", 3), ("CANCEL", 6),
                           ("MODE", 8), ("CHARACTER", 8)):
        assert counts.get(event, 0) <= per_day * days, (event, counts.get(event, 0))
    # A character change must never be announced twice for the same change.
    character_times = [r["time"] for r in emitted if r["event"] == "CHARACTER"]
    assert len(character_times) == len(set(character_times))




def test_untradeable_zone_is_never_announced(tmp_path):
    """A zone the account cannot size at the 0.1 oz floor must not be stalked:
    the old code announced it with 'Size 0.0 oz · $0.00 at risk'."""
    from gold_bot import guide
    z = guide._zone("long", "wide stop", 4000.0, 4001.0, stop=3900.0,
                    targets=[4010.0, 4020.0], atr=2.2, balance=200.0,
                    risk_pct=1.0, why=["a", "b"])
    assert z["tradeable"] is False and z["size_oz"] == 0.0
    a = _alerter(tmp_path)
    fake_g = {"ok": True, "session": {"kind": "RTH", "date": "2026-12-08"},
              "price": 4000.0, "atr": 2.2, "ema20": 4000.0, "stretch_atr": 0.0,
              "mode": "mean-reversion", "regime": {"name": "bullish", "overlap": 0.1},
              "nofly": [], "time": "2026-12-08T15:00:00", "zones": [z]}
    out = a.observe([{"time": datetime(2026, 12, 8, 15, 0), "open": 4000, "high": 4001,
                      "low": 3999, "close": 4000, "volume": 100, "spread": 0.3}],
                    0, g=fake_g)
    assert not [r for r in out if r["event"] == "STALK"]


def test_trigger_uses_guide_confirmation_gates(tmp_path):
    from gold_bot import guide
    from copy import deepcopy
    t = datetime(2026, 12, 4, 15, 0)
    bar = {"time": t, "open": 100.5, "high": 102, "low": 99.5,
           "close": 101, "volume": 100, "spread": .3}
    base = guide._zone("long", "test", 99, 101, 97, [105], 2, 1000, 1, ["test"], level=100)
    for name, changes in [
        ("confirmed", {}),
        ("no_rejection", {"bar": dict(bar, low=100.1)}),
        ("no_fly", {"nofly": ["POC"]}),
        ("stretch", {"stretch": 1.5}),
        ("pending", {"mode": "wait"}),
        ("premarket", {"mode": "pre-market"}),
        ("stop_hit", {"bar": dict(bar, low=96)}),
        ("chase", {"bar": dict(bar, high=104, close=103)}),
    ]:
        z = deepcopy(base)
        b = changes.get("bar", bar)
        nofly = changes.get("nofly", [])
        mode = changes.get("mode", "mean-reversion")
        guide._position_guidance(z, b, 2, changes.get("stretch", 0), nofly, mode)
        g = {"ok": True, "session": {"kind": "RTH", "date": "2026-12-04"},
             "price": b["close"], "atr": 2, "ema20": 100, "stretch_atr": 0,
             "mode": mode, "regime": {"name": "balance"}, "reasons": [],
             "nofly": nofly, "time": t.isoformat(), "zones": [z]}
        a = _alerter(tmp_path / name)
        key = alerts.zone_key(z)
        a.zones[key] = {"state": "stalk", "zone": z, "epoch": "RTH 2026-12-04"}
        out = a.observe([b], 0, g=g)
        assert bool([r for r in out if r["event"] == "TRIGGER"]) == (name == "confirmed"), name
        assert z["ready"] == (name == "confirmed"), name


def test_live_alert_with_unverified_sizing_never_formats_dummy_quantity():
    from gold_bot import guide
    z = guide._zone('long', 'test', 99, 101, 97, [105], 2, 200, 1, ['test'])
    z.update(size_oz=None, risk_usd=None, order='No order')
    g = {'risk_verified': False, 'price': 100, 'atr': 2, 'ema20': 100,
         'stretch_atr': 0, 'mode': 'trend-long', 'regime': {'name': 'bullish'}}
    message = alerts.format_zone(z, g, 'TRIGGER', 'UTC')
    assert 'position sizing not verified' in message
    assert 'midpoint size' not in message and 'No order placed' in message


# ------------------------------------------------------- change of character

def _choch_bars():
    """Bars whose last bar is a confirmed CHoCH (character bearish -> bullish).

    Mirrors the structure fixture: a rally, a sell-off that breaks structure
    down (character becomes bearish), then a reclaim of the swing high.
    """
    def _bar(t, o, h, l, c, v=100.0):
        return {"time": t, "open": o, "high": h, "low": l, "close": c,
                "volume": v, "spread": 0.3}

    def _zigzag(legs):
        closes = [4000.0]
        for target, n in legs:
            last = closes[-1]
            for k in range(1, n + 1):
                closes.append(last + (target - last) * k / n)
        return closes

    t0 = datetime(2026, 8, 24, 9, 30)
    moves = _zigzag([(4022, 6), (3990, 6), (4008, 5), (3968, 7), (4030, 10)])
    rows, prev = [], 4000.0
    for i, c in enumerate(moves):
        o = prev
        rows.append(_bar(t0 + timedelta(minutes=5 * i), o,
                         max(o, c) + 0.5, min(o, c) - 0.5, c))
        prev = c
    return rows


def _choch_guide(bars, i):
    """A minimal guide payload so the character logic is tested on its own.

    The zone guide needs a completed RTH session; this fixture has none, so
    the guide payload is supplied directly and only the structure read (which
    needs nothing but closed bars) does the real work.
    """
    b = bars[i]
    return {"ok": True, "session": {"kind": "RTH", "date": "2026-08-24"},
            "price": b["close"], "atr": 2.0, "ema20": b["close"],
            "stretch_atr": 0.0, "mode": "mean-reversion",
            "regime": {"name": "balance"}, "reasons": [], "nofly": [],
            "time": b["time"].isoformat(), "zones": []}


def test_a_fresh_choch_announces_the_character_change_once(tmp_path):
    from gold_bot import structure
    bars = _choch_bars()
    idx = 31
    st = structure.read(bars, idx)
    assert st["character"]["last_change"]["bars_ago"] == 0

    a = _alerter(tmp_path)
    out = a.observe(bars, idx, g=_choch_guide(bars, idx))
    changes = [r for r in out if r["event"] == "CHARACTER"]
    assert len(changes) == 1
    text = changes[0]["text"]
    assert "CHARACTER CHANGE" in text
    assert "Bearish" in text and "Bullish" in text
    # it must name the direction it closed, not a vague "above/below"
    assert "Closed above the $4,008.50 swing" in text
    # it must not read as an instruction or a reversal signal
    assert "not a reversal signal" in text
    assert "no order is placed" in text.lower()
    assert a.character == "bullish"


def test_the_same_choch_is_not_announced_again_on_later_bars(tmp_path):
    a = _alerter(tmp_path)
    bars = _choch_bars()
    first = [r for r in a.observe(bars, 31, g=_choch_guide(bars, 31))
             if r["event"] == "CHARACTER"]
    assert len(first) == 1
    # the next bar reads the same (now older) character change: no repeat
    later = a.observe(bars, 32, g=_choch_guide(bars, 32))
    assert not [r for r in later if r["event"] == "CHARACTER"]


def test_character_state_is_persisted_between_sessions(tmp_path):
    a = _alerter(tmp_path)
    a.observe(_choch_bars(), 31, g=_choch_guide(_choch_bars(), 31))
    assert a.character == "bullish"
    b = _alerter(tmp_path)          # same state file -> reload
    assert b.character == "bullish"


def test_character_alert_is_silent_and_never_reads_as_a_zone(tmp_path):
    tg = FakeTG()
    a = _alerter(tmp_path, tg)
    bars = _choch_bars()
    out = a.observe(bars, 31, g=_choch_guide(bars, 31))
    change = [r for r in out if r["event"] == "CHARACTER"][0]
    assert change["side"] is None and change["kind"] is None
    assert change["lo"] is None and change["hi"] is None
    # it is announced quietly: the Telegram delivery is silent
    assert tg.msgs and tg.msgs[-1][1] is True



def test_an_old_character_change_never_announces(tmp_path):
    """A change that is already behind us is background, not an event."""
    a = _alerter(tmp_path)
    bars = _choch_bars()
    out = a.observe(bars, 33, g=_choch_guide(bars, 33))
    assert not [r for r in out if r["event"] == "CHARACTER"]

