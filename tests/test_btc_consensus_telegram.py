#!/usr/bin/env python3
"""Hermetic checks for the Bitcoin Telegram notifier behind `/btc/consensus`:
the `BTC_PROFILE` half of `telegram_notify.py` (config switch, Bitcoin cards,
15m-anchored transition + dedup rules, separate state) and
`tools/btc_consensus_telegram.py` (the one-shot runner).

What must hold:

  * Bitcoin is a *profile*, not a fork: the Gold card, its 5m/30-min rules and
    its `logs/telegram_setup_state.json` are untouched (the Gold suite
    `tests/test_telegram_notify.py` still pins them — this suite re-checks the
    handful of Gold defaults the profile refactor could have moved);
  * the Bitcoin card says Bitcoin (BTC-USD), is anchored on the 15m close,
    quotes the 90-minute validity and the 24/7 market label, never the Gold
    "MT5 candles" wording, and stays HTML-escaped and under 4096 chars;
  * one card per setup: READY is de-duplicated for its 90-minute validity and
    re-armed afterwards (or on every anchor with repeat), STALKING re-arms
    after 90 min, a feed outage never produces a stand-down, READY → wait does;
  * Gold and Bitcoin never read or suppress each other's state;
  * `TELEGRAM_BTC_ENABLED=0` silences Bitcoin only; the runner's `--dry-run`
    sends nothing and writes nothing, a failed send keeps the previous state
    (so it is retried), a successful send persists it, `--test` exits 2 without
    configuration, `--status` needs no feed;
  * both modules stay viewer-only by construction (AST scan: stdlib imports
    only, no engine import, no order / account / `TRADING_MODE` reference) and
    the browser still never sends anything.

Run:  python3 tests/test_btc_consensus_telegram.py      # exit 0 = PASS
"""
from __future__ import annotations

import ast
import fcntl
import importlib.util
import io
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = []

TOKEN = "123456789:AAH-secret-token-xyz"
CHAT = "987654321"
NOW = datetime(2026, 12, 3, 12, 38, tzinfo=timezone.utc)


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + str(detail)) if detail else ''}")
    RESULTS.append(bool(ok))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tn = load("telegram_notify", ROOT / "telegram_notify.py")
runner = load("btc_consensus_telegram", ROOT / "tools" / "btc_consensus_telegram.py")
BTC = tn.BTC_PROFILE
GOLD = tn.GOLD_PROFILE


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
class FakeOpener:
    """Records every request and answers from a scripted list."""

    def __init__(self, answers):
        self.answers = list(answers)        # (status, body_bytes_or_dict) or Exception
        self.calls = []

    def open(self, request, timeout=None):
        form = urllib.parse.parse_qs(request.data.decode("utf-8"))
        self.calls.append({"url": request.full_url, "method": request.get_method(),
                           "timeout": timeout, "form": {k: v[0] for k, v in form.items()}})
        if not self.answers:
            raise AssertionError("unexpected extra HTTP call")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
        return tn._Response(status, body)


def ok_body(message_id=777):
    return (200, {"ok": True, "result": {"message_id": message_id}})


def write_env(tmp: Path, text: str) -> Path:
    tmp.mkdir(parents=True, exist_ok=True)
    path = tmp / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def cfg_btc(tmp: Path, extra_env=None, env_text=None, **overrides):
    tmp.mkdir(parents=True, exist_ok=True)
    env_file = write_env(tmp, env_text if env_text is not None
                         else f'TELEGRAM_BOT_TOKEN="{TOKEN}"\nTELEGRAM_CHAT_ID="{CHAT}"\n')
    cfg = tn.load_telegram_config(environ=dict(extra_env or {}), env_file=env_file, profile="btc")
    cfg.update(overrides)
    return cfg


def make_setup(code="actionable", side="BUY", anchor="2026-12-03 12:30",
               expires="2026-12-03 14:00", available=True, symbol="BTC-USD"):
    """The shape `btc_consensus.build_trade_setup()` returns (15m-anchored)."""
    plan = {
        "side": side or "BUY", "active": code == "actionable",
        "order_type": f"{(side or 'BUY').title()} Near 15m EMA(20) Value Zone",
        "reference_close": 91116.0, "entry": 91116.0, "entry_zone_low": 91087.0,
        "entry_zone_high": 91173.0, "stop_loss": 90909.0, "risk_distance": 207.0,
        "sl_atr_mult": 1.75, "tp1": 91426.5, "tp1_r": 1.5, "be_lock_price": 91160.0,
        "tp2": 91633.5, "tp2_r": 2.5, "tp3": 91840.5, "tp3_r": 3.5,
        "trigger": "Enter inside the 15m EMA(20) value zone on a 5m pullback close.",
        "invalidation": "Cancel if SL breached on a 15m close.",
    }
    if side == "SELL":
        plan.update(stop_loss=91371.0, tp1=90805.5, tp2=90598.5, tp3=90391.5)
    status = {"actionable": "A+ SETUP READY", "stalking": "WAIT FOR ENTRY / PULLBACK",
              "wait": "WAIT FOR GOOD CONDITIONS", "unavailable": "UNAVAILABLE"}[code]
    return {
        "available": available, "symbol": symbol, "status": status, "status_code": code,
        "actionable": code == "actionable",
        "side": side if code in ("actionable", "stalking") else None,
        "consensus_direction": "bullish" if side == "BUY" else "bearish",
        "picture": "ALIGNED" if code in ("actionable", "stalking") else "NO DIRECTION",
        "headline": f"{status} — headline", "wait_reason": "Quality gates incomplete.",
        "gates_passed": 6 if code == "actionable" else (4 if code == "stalking" else 2),
        "gates_total": 6,
        "missing_conditions": [] if code == "actionable" else [
            "5. Unstretched 15m EMA(20) value zone (no impulse chasing)",
            "6. 5m fast timing confirmation (verified & not opposing 15m)"],
        "primary": plan if code in ("actionable", "stalking") else None,
        # Bitcoin has `market`, never Gold's `session`.
        "market": {"open": True, "weekend_thin": False, "name": "Deep-Liquidity Hours (EU / US)",
                   "window": "24/7 — Bitcoin trades around the clock (no session gate)"},
        "validity": {"valid_bars": 6, "bar_tf": "15m", "window_minutes": 90,
                     "anchor_closed_at": anchor, "expires_at": expires,
                     "remaining_minutes": 82.0 if code != "wait" else 0,
                     "remaining_seconds": 4920 if code != "wait" else 0,
                     "next_close_reeval_at": "2026-12-03 12:45", "next_close_in_seconds": 420,
                     "expired": False},
    }


def make_context(setup):
    return {"tab": "btc_consensus", "consensus": {"available": setup["available"],
                                                  "source_mode": "btc_view", "symbol": setup["symbol"],
                                                  "trade_setup": setup}}


# --------------------------------------------------------------------------- #
def main() -> int:
    # Hermetic, exactly like the Gold suite: autosync's unit loads .env, so the
    # box's REAL TELEGRAM_* values are exported into the gate's environment.
    for key in [k for k in os.environ if k.startswith("TELEGRAM_")]:
        os.environ.pop(key, None)
    tmp = Path(tempfile.mkdtemp(prefix="tgbtc_"))

    # --- 1. profiles: Bitcoin is additive, Gold is untouched -------------- #
    check("profile_for(None) is Gold", tn.profile_for() is GOLD and tn.profile_for("gold") is GOLD)
    check("profile_for('btc') is Bitcoin", tn.profile_for("btc") is BTC and tn.profile_for(BTC) is BTC)
    try:
        tn.profile_for("eth")
        check("an unknown profile raises instead of notifying the wrong book", False)
    except ValueError:
        check("an unknown profile raises instead of notifying the wrong book", True)
    check("Gold keeps its state file", GOLD["state_path"] == tn.STATE_PATH
          and str(GOLD["state_path"]).endswith("logs/telegram_setup_state.json"))
    check("Bitcoin has its own state file",
          BTC["state_path"] != GOLD["state_path"]
          and str(BTC["state_path"]).endswith("logs/telegram_btc_setup_state.json"))
    check("Bitcoin has its own lock file",
          BTC["lock_path"] != GOLD["lock_path"]
          and str(BTC["lock_path"]).endswith("logs/telegram_btc_setup_state.lock"))
    check("Gold keeps 5m / 30 min", GOLD["anchor_tf"] == "5m"
          and GOLD["stalking_rearm_seconds"] == tn.STALKING_REARM_SECONDS == 1800
          and GOLD["default_rearm_seconds"] == tn.DEFAULT_REARM_SECONDS == 1800)
    check("Bitcoin is 15m-anchored with a 90-minute re-arm",
          BTC["anchor_tf"] == "15m" and BTC["stalking_rearm_seconds"] == 5400
          and BTC["default_rearm_seconds"] == 5400)
    check("Bitcoin reads the Bitcoin card's own validity keys",
          BTC["next_close_key"] == "next_close_reeval_at" and BTC["session_key"] == "market"
          and BTC["default_symbol"] == "BTC-USD")
    check("timer units are distinct", GOLD["timer_unit"] == "scalper-gold-telegram.timer"
          and BTC["timer_unit"] == "scalper-btc-telegram.timer")

    # --- 2. configuration -------------------------------------------------- #
    cfg = cfg_btc(tmp / "cfg")
    check("Bitcoin shares the Gold bot token and chat", cfg["bot_token"] == TOKEN and cfg["chat_id"] == CHAT)
    check("Bitcoin is enabled by default", cfg["enabled"] is True and cfg["profile"] == "btc")
    off = cfg_btc(tmp / "off", env_text=f'TELEGRAM_BOT_TOKEN="{TOKEN}"\nTELEGRAM_CHAT_ID="{CHAT}"\n'
                                         "TELEGRAM_BTC_ENABLED=0\n")
    check("TELEGRAM_BTC_ENABLED=0 disables Bitcoin only", off["enabled"] is False and off["configured"])
    off_sysd = cfg_btc(tmp / "off2", extra_env={"TELEGRAM_BTC_ENABLED": "0   # off, Gold only"})
    check("a trailing comment after the switch is ignored (systemd style)", off_sysd["enabled"] is False)
    gold_cfg = tn.load_telegram_config(environ={}, env_file=write_env(tmp / "goldcfg", "TELEGRAM_BTC_ENABLED=0\n"))
    check("the Bitcoin switch never touches the Gold profile",
          gold_cfg["enabled"] is True and gold_cfg["profile"] == "gold" and gold_cfg["configured"] is False)
    pub = tn.public_config(cfg)
    check("public_config names the profile and carries no secrets",
          pub["profile"] == "btc" and pub["enabled"] is True
          and TOKEN not in json.dumps(pub) and CHAT not in json.dumps(pub))

    # --- 3. the Bitcoin card ---------------------------------------------- #
    setup = make_setup()
    msg = tn.format_ready_message(setup, cfg, profile=BTC)
    for token in ("A+ BUY SETUP READY", "Bitcoin (BTC-USD)", "$91,116.00", "$91,087.00–$91,173.00",
                  "$90,909.00", "$91,426.50", "+1.5R", "$91,633.50", "+2.5R", "$91,840.50", "+3.5R",
                  "Valid until", "14:00 UTC", "82 min left", "12:30 UTC", "15m close",
                  "next 15m close 12:45 UTC", "15m consensus bullish", "6/6 gates",
                  "Deep-Liquidity Hours (EU / US)", "not a signal", "not an order"):
        check(f"BTC READY card contains {token!r}", token in msg, msg[:200] if token not in msg else "")
    check("BTC READY card never claims MT5 candles", "MT5" not in msg and "Gold" not in msg)
    check("BTC READY card stays under Telegram's 4096 limit", len(msg) <= tn.MESSAGE_LIMIT, len(msg))
    check("BTC READY card never embeds the token or chat id", TOKEN not in msg and CHAT not in msg)
    sell = tn.format_ready_message(make_setup(side="SELL"), cfg, profile=BTC)
    check("BTC SELL card is a SELL", "🔴 <b>A+ SELL SETUP READY</b>" in sell and "$91,371.00" in sell)
    hostile = make_setup()
    hostile["primary"]["trigger"] = "<b>bold</b> & <script>x</script>"
    hostile_msg = tn.format_ready_message(hostile, cfg, profile=BTC)
    check("dynamic text is HTML-escaped", "&lt;b&gt;bold&lt;/b&gt; &amp; &lt;script&gt;" in hostile_msg
          and "<script>" not in hostile_msg)
    long = make_setup()
    long["primary"]["trigger"] = "x" * 6000
    check("oversized text is clipped, not rejected",
          len(tn.format_ready_message(long, cfg, profile=BTC)) == tn.MESSAGE_LIMIT)
    check("missing numbers render as a dash, never crash",
          "—" in tn.format_ready_message({**make_setup(), "primary": {"side": "BUY"}}, cfg, profile=BTC))
    check("a card without a symbol falls back to BTC-USD, never GOLD",
          "Bitcoin (BTC-USD)" in tn.format_ready_message({**make_setup(), "symbol": None}, cfg, profile=BTC))

    stalk = tn.format_stalking_message(make_setup(code="stalking"), cfg, profile=BTC)
    check("BTC STALKING heads-up names the wait and the instrument",
          "WAIT FOR ENTRY ZONE" in stalk and "🟡" in stalk and "Bitcoin (BTC-USD)" in stalk)
    check("BTC STALKING heads-up is 15m-anchored",
          "Last 15m close $91,116.00" in stalk and "next 15m close 12:45 UTC" in stalk
          and "Last 5m close" not in stalk and "next 5m close" not in stalk)
    check("BTC STALKING heads-up carries zone / SL / TPs and the missing gates",
          "$91,087.00–$91,173.00" in stalk and "$90,909.00" in stalk and "$91,426.50" in stalk
          and "Missing: 5. Unstretched 15m" in stalk and "4/6 gates" in stalk)
    down = tn.format_stand_down_message({"side": "BUY", "expires_at": "2026-12-03 14:00",
                                         "summary": {"entry": 91116.0, "stop_loss": 90909.0,
                                                     "tp1": 91426.5, "tp2": 91633.5}},
                                        make_setup(code="wait"), cfg, profile=BTC)
    check("BTC stand-down says the earlier levels must not be used",
          "BUY SETUP NO LONGER ACTIVE" in down and "Bitcoin (BTC-USD)" in down
          and "do not enter on them" in down and "$91,116.00" in down
          and "was valid until 14:00 UTC" in down and "WAIT FOR GOOD CONDITIONS" in down)
    test_msg = tn.format_test_message(cfg, {"username": "scalper_btc_bot"}, profile=BTC)
    check("BTC test card names the Bitcoin timer and the bot handle",
          "(@scalper_btc_bot)" in test_msg and "scalper-btc-telegram.timer" in test_msg
          and "Bitcoin Consensus Trade Setup" in test_msg and CHAT not in test_msg)
    check("BTC test card states the real cadence, not Gold's",
          "Checked every five minutes by scalper-btc-telegram.timer" in test_msg
          and "Checked every minute by scalper-gold-telegram.timer" in tn.format_test_message(cfg))
    check("BTC test card quotes the 15m repeat wording", "every 15m close" in
          tn.format_test_message({**cfg, "repeat": True}, None, profile=BTC))
    check("Gold wording is still Gold",
          "Gold (GOLD)" in tn.format_ready_message(
              {"symbol": "GOLD", "primary": {"side": "BUY"}, "validity": {}}, cfg)
          and "scalper-gold-telegram.timer" in tn.format_test_message(cfg))

    # --- 4. transition + dedup rules (90-minute validity) ------------------ #
    state = tn.default_state()
    d = tn.decide(setup, state, cfg, now=NOW, profile=BTC)
    check("READY → send a full card", d["action"] == "send" and d["kind"] == "ready"
          and d["key"] == "READY|BUY|2026-12-03 12:30" and "Bitcoin (BTC-USD)" in d["message"])
    check("the record carries the card's own expiry",
          d["record"]["expires_ts"] == tn.epoch_of("2026-12-03 14:00"))
    state["last"] = d["record"]
    d2 = tn.decide(setup, state, cfg, now=NOW + timedelta(minutes=30), profile=BTC)
    check("no second card 30 min later (90-min validity)", d2["action"] == "skip"
          and "52 min of its validity left" in d2["reason"], d2["reason"])
    newer = make_setup(anchor="2026-12-03 12:45", expires="2026-12-03 14:15")
    d3 = tn.decide(newer, state, cfg, now=NOW + timedelta(minutes=30), profile=BTC)
    check("a new 15m anchor inside the validity still does not re-send", d3["action"] == "skip")
    d4 = tn.decide(newer, state, {**cfg, "repeat": True},
                   now=NOW + timedelta(minutes=30), profile=BTC)
    check("TELEGRAM_SETUP_REPEAT=1 re-sends on the new anchor", d4["action"] == "send"
          and d4["key"] == "READY|BUY|2026-12-03 12:45")
    d5 = tn.decide(setup, state, cfg, now=NOW + timedelta(minutes=83), profile=BTC)
    check("re-armed once the sent card's 90 minutes passed", d5["action"] == "send")
    d6 = tn.decide(make_setup(side="SELL"), state, cfg, now=NOW + timedelta(minutes=5), profile=BTC)
    check("a side flip is always a new card", d6["action"] == "send" and d6["record"]["side"] == "SELL")

    st = tn.default_state()
    s1 = tn.decide(make_setup(code="stalking"), st, cfg, now=NOW, profile=BTC)
    check("STALKING → heads-up", s1["action"] == "send" and s1["kind"] == "stalking")
    st["last"] = s1["record"]
    s2 = tn.decide(make_setup(code="stalking"), st, cfg, now=NOW + timedelta(minutes=45), profile=BTC)
    check("STALKING is not repeated after 45 min (Bitcoin re-arms at 90)", s2["action"] == "skip"
          and "less than 90 min ago" in s2["reason"], s2["reason"])
    s3 = tn.decide(make_setup(code="stalking"), st, cfg, now=NOW + timedelta(minutes=91), profile=BTC)
    check("STALKING re-arms after 90 min", s3["action"] == "send")
    check("the Gold 30-minute STALKING rule is unchanged",
          "less than 30 min ago" in tn.decide(make_setup(code="stalking"), st, cfg, now=NOW + timedelta(minutes=5))["reason"])

    st = tn.default_state()
    st["last"] = tn.decide(setup, st, cfg, now=NOW, profile=BTC)["record"]
    sd = tn.decide(make_setup(code="wait"), st, cfg, now=NOW + timedelta(minutes=10), profile=BTC)
    check("READY → wait sends the stand-down", sd["action"] == "send" and sd["kind"] == "stand_down"
          and "NO LONGER ACTIVE" in sd["message"])
    dead = tn.decide(make_setup(code="unavailable", available=False), st, cfg, now=NOW, profile=BTC)
    check("a dead feed sends nothing and keeps the card",
          dead["action"] == "skip" and "no closed 15m BTC-USD candles" in dead["reason"])
    check("an unavailable setup is never a stand-down", dead["kind"] is None)
    for toggle, needle in (("notify_ready", "TELEGRAM_NOTIFY_READY=0"),
                           ("notify_stalking", "TELEGRAM_NOTIFY_STALKING=0"),
                           ("notify_stand_down", "TELEGRAM_NOTIFY_STAND_DOWN=0")):
        code = {"notify_ready": "actionable", "notify_stalking": "stalking",
                "notify_stand_down": "wait"}[toggle]
        got = tn.decide(make_setup(code=code), st, {**cfg, toggle: False}, now=NOW, profile=BTC)
        check(f"{toggle}=0 silences its card", got["action"] == "skip" and needle in got["reason"])

    # --- 5. Gold and Bitcoin never share state ---------------------------- #
    gold_state = tmp / "logs" / "telegram_setup_state.json"
    btc_state = tmp / "logs" / "telegram_btc_setup_state.json"
    gold_state.parent.mkdir(parents=True, exist_ok=True)
    gs = tn.default_state()
    gs["last"] = tn.decide(setup, gs, cfg, now=NOW)["record"]       # a *Gold* record
    tn.save_state(gs, gold_state)
    bs = tn.load_state(btc_state)
    check("a Gold state file is invisible to the Bitcoin notifier", bs["last"] is None)
    bsd = tn.decide(setup, bs, cfg, now=NOW, profile=BTC)
    check("Bitcoin sends its first card even though Gold already sent one",
          bsd["action"] == "send" and bsd["kind"] == "ready")
    bs["last"] = bsd["record"]
    tn.save_state(bs, btc_state)
    check("writing Bitcoin state leaves the Gold file untouched",
          tn.load_state(gold_state)["last"]["kind"] == "ready"
          and tn.load_state(btc_state)["last"]["kind"] == "ready")
    snap_btc = tn.status_snapshot(btc_state, cfg, profile=BTC)
    snap_gold = tn.status_snapshot(gold_state, tn.load_telegram_config(
        environ={}, env_file=tmp / "cfg" / ".env"))
    check("status snapshots name their own book and timer",
          snap_btc["profile"] == "btc" and snap_btc["timer_unit"] == "scalper-btc-telegram.timer"
          and snap_gold["profile"] == "gold" and snap_gold["timer_unit"] == "scalper-gold-telegram.timer")
    check("status snapshots carry no secrets", TOKEN not in json.dumps(snap_btc) + json.dumps(snap_gold))

    # "No card for hours" is answered by the last evaluation, not guessed from
    # the journal: what the notifier saw and why it stayed quiet.
    bs["last_check"] = {"at": "2026-12-03T12:38:15Z", "status_code": "wait", "side": None,
                        "anchor": "2026-12-03 12:30", "action": "skip", "kind": None,
                        "reason": "no active setup (WAIT FOR GOOD CONDITIONS); nothing to say",
                        "dry_run": False, "extra": "dropped"}
    tn.save_state(bs, btc_state)
    check("the Bitcoin snapshot reports the last evaluation and its reason, without extra fields",
          tn.status_snapshot(btc_state, cfg, profile=BTC)["last_check"] == {
              "at": "2026-12-03T12:38:15Z", "status_code": "wait", "side": None,
              "anchor": "2026-12-03 12:30", "action": "skip", "kind": None,
              "reason": "no active setup (WAIT FOR GOOD CONDITIONS); nothing to say"})
    check("no evaluation yet → last_check is None, never an invented one",
          tn.status_snapshot(tmp / "never_written.json", cfg, profile=BTC)["last_check"] is None)

    # The Gold state path is still the module constant, resolved at call time:
    # an explicitly overridden `telegram_notify.STATE_PATH` must move Gold's
    # snapshot (the Gold route suite patches it), and must never move Bitcoin's.
    patched = tmp / "logs" / "patched_gold_state.json"
    ps = tn.default_state()
    ps["last"] = {"kind": "ready", "side": "SELL", "anchor": "2026-12-03 12:00",
                  "sent_at": "2026-12-03T12:00:30Z", "expires_ts": 1.0}
    tn.save_state(ps, patched)
    original_state_path = tn.STATE_PATH
    tn.STATE_PATH = patched
    try:
        moved_gold = tn.status_snapshot()
        moved_btc = tn.status_snapshot(profile=BTC)
        check("an overridden STATE_PATH still moves the Gold snapshot",
              moved_gold["last_side"] == "SELL" and moved_gold["state_path"] == str(patched))
        check("... and never moves Bitcoin's (its own file is authoritative)",
              moved_btc["state_path"] == str(BTC["state_path"])
              and moved_btc["state_path"] != str(patched))
        check("the runner's Bitcoin paths are the profile's, not Gold's",
              runner.STATE_PATH == BTC["state_path"] and runner.LOCK_PATH == BTC["lock_path"]
              and runner.STATE_PATH != patched)
    finally:
        tn.STATE_PATH = original_state_path
    check("state_path_for / lock_path_for resolve per profile",
          tn.state_path_for() == tn.STATE_PATH and tn.lock_path_for() == tn.LOCK_PATH
          and tn.state_path_for("btc") == BTC["state_path"]
          and tn.lock_path_for("btc") == BTC["lock_path"])

    # --- 5b. the real `btc_consensus` payload, not a hand-written fixture -- #
    # The fixture above mirrors the builder; this proves the mirror is right by
    # pushing a genuinely READY card built by btc_consensus.from_bars() through
    # the same decide()/format path the timer uses (pinned clock, no feed).
    import btc_consensus as bc  # noqa: PLC0415 — stdlib-only, like the page

    integ_now = datetime(2026, 12, 3, 12, 0, 30, tzinfo=timezone.utc)

    def tape(tf, closes, *, now=integ_now, rng=66.0):
        secs = bc.BAR_SECONDS[tf]
        last_close = int(now.timestamp()) // secs * secs
        bars = []
        for i, close in enumerate(closes):
            stamp = last_close - (len(closes) - i) * secs
            bars.append({"time": datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
                         "open": close, "high": close + rng, "low": close - rng,
                         "close": close, "volume": 100.0})
        tail = closes[-1] - 50.0                      # the still-forming candle
        bars.append({"time": datetime.fromtimestamp(last_close, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
                     "open": tail + 50, "high": tail + 60, "low": tail - 5,
                     "close": tail, "volume": 1.0})
        return bars

    seq = []
    level = 90000.0
    for idx in range(70):                             # the suite's proven BUY tape
        level += (36.0 if idx % 3 != 2 else -24.0)
        seq.append(round(level, 2))
    seq += [level - 60.0, level - 96.0, level - 84.0, level - 66.0, level - 78.0,
            level - 54.0, level - 36.0, level - 18.0, level - 6.0, level + 0.0]
    real = bc.from_bars(
        {"5m": tape("5m", seq), "15m": tape("15m", seq),
         "1h": tape("1h", seq), "4h": tape("4h", seq)},
        symbol="BTC-USD", source_mode="btc_view", now=integ_now,
        fast_check={"ok": True, "bars": 240, "aligned_ratio": 1.0, "unique_ratio": 1.0,
                    "cross_check_pct": 0.0, "cross_check_ok": True})["trade_setup"]
    check("the real builder produces the READY card the notifier expects",
          real["status_code"] == "actionable" and real["side"] == "BUY"
          and real["primary"] is not None and real["validity"]["anchor_closed_at"] == "2026-12-03 12:00"
          and real["validity"]["expires_at"] == "2026-12-03 13:30"
          and real["validity"]["window_minutes"] == 90, real["status"])
    rd = tn.decide(real, tn.default_state(), cfg, now=integ_now, profile=BTC)
    check("the real payload yields a sendable Bitcoin card",
          rd["action"] == "send" and rd["kind"] == "ready" and rd["key"] == "READY|BUY|2026-12-03 12:00")
    for token in ("Bitcoin (BTC-USD)", "anchored on the 12:00 UTC 15m close",
                  "Valid until</b> 13:30 UTC", "next 15m close 12:15 UTC",
                  "Deep-Liquidity Hours (EU / US)", "15m consensus bullish",
                  "closed BTC-USD candles", f"${real['primary']['entry']:,.2f}",
                  f"${real['primary']['stop_loss']:,.2f}", f"${real['primary']['tp1']:,.2f}",
                  f"${real['primary']['tp2']:,.2f}", f"${real['primary']['tp3']:,.2f}"):
        check(f"the real card contains {token!r}", token in rd["message"])
    check("the real card never mentions Gold or MT5", "Gold" not in rd["message"] and "MT5" not in rd["message"])
    rs = tn.default_state()
    rs["last"] = rd["record"]
    check("the real card is de-duplicated for its own 90 minutes",
          tn.decide(real, rs, cfg, now=integ_now + timedelta(minutes=30), profile=BTC)["action"] == "skip")
    check("... and re-armed once they pass",
          tn.decide(real, rs, cfg, now=integ_now + timedelta(minutes=91), profile=BTC)["action"] == "send")
    check("the record's expiry is the card's own 13:30 UTC",
          rd["record"]["expires_ts"] == tn.epoch_of("2026-12-03 13:30"))

    # --- 6. the one-shot runner ------------------------------------------- #
    state_file = tmp / "logs" / "runner_btc_state.json"
    ready = make_setup()
    waiting = make_setup(code="wait")
    ctx = make_context(ready)
    op = FakeOpener([OSError("dry run must not hit the network")])
    out = io.StringIO()
    with redirect_stdout(out):
        payload = runner.run_once(cfg=cfg, context=ctx, state_path=state_file, dry_run=True,
                                  opener=op, now=NOW)
    check("--dry-run: no HTTP call", op.calls == [])
    check("--dry-run: prints the card, writes no state file",
          payload["dry_run"] and "Bitcoin (BTC-USD)" in payload["message"] and not state_file.exists())
    check("run with an unconfigured chat does nothing", runner.run_once(
        cfg=tn.load_telegram_config(environ={}, env_file=tmp / "absent.env", profile="btc"),
        context=ctx, state_path=state_file, now=NOW)["action"] == "not_configured")
    disabled = runner.run_once(cfg=cfg_btc(tmp / "off3", env_text=(
        f'TELEGRAM_BOT_TOKEN="{TOKEN}"\nTELEGRAM_CHAT_ID="{CHAT}"\nTELEGRAM_BTC_ENABLED=0\n')),
        context=ctx, state_path=state_file, now=NOW)
    check("TELEGRAM_BTC_ENABLED=0 → skip, nothing read from state, nothing sent",
          disabled["action"] == "skip" and "TELEGRAM_BTC_ENABLED=0" in disabled["reason"]
          and not state_file.exists())
    check("no context at all is a skip, not a crash", runner.run_once(
        cfg=cfg, context=None, state_path=state_file, now=NOW)["action"] == "skip")

    op = FakeOpener([OSError("telegram down")])
    payload = runner.run_once(cfg=cfg, context=ctx, state_path=state_file, opener=op, now=NOW)
    st = tn.load_state(state_file)
    check("failed send → action send, ok False, exit-worthy",
          payload["action"] == "send" and payload["ok"] is False)
    check("failed send → previous state kept (nothing recorded as sent)",
          st["last"] is None and st["counts"]["failed"] == 1
          and st["last_error"]["description"].startswith("OSError"))
    op = FakeOpener([ok_body(1)])
    payload = runner.run_once(cfg=cfg, context=ctx, state_path=state_file, opener=op, now=NOW)
    st = tn.load_state(state_file)
    check("retry after failure delivers the card",
          payload["ok"] and payload["kind"] == "ready" and len(op.calls) == 1)
    check("success persists the card and clears the error",
          st["last"]["kind"] == "ready" and st["counts"]["sent"] == 1 and st["last_error"] is None)
    check("last_check recorded with the decision",
          st["last_check"]["action"] == "send" and st["last_check"]["anchor"] == "2026-12-03 12:30")
    op = FakeOpener([OSError("must not be called for a duplicate")])
    payload = runner.run_once(cfg=cfg, context=ctx, state_path=state_file, opener=op,
                              now=NOW + timedelta(minutes=40))
    check("second run inside the 90-minute validity → deduplicated, no HTTP",
          payload["action"] == "skip" and op.calls == []
          and tn.load_state(state_file)["counts"]["skipped"] == 1)
    op = FakeOpener([ok_body(2)])
    payload = runner.run_once(cfg=cfg, context=make_context(waiting), state_path=state_file,
                              opener=op, now=NOW + timedelta(minutes=41))
    check("runner sends the stand-down when the page flips to wait",
          payload["kind"] == "stand_down" and payload["ok"])
    op = FakeOpener([OSError("x")])
    payload = runner.run_once(cfg=cfg, context=make_context(waiting), state_path=state_file,
                              opener=op, now=NOW)
    check("runner: nothing more after the stand-down", payload["action"] == "skip")

    # runner CLI pieces
    code, payload = runner.do_test(tn.load_telegram_config(environ={}, env_file=tmp / "absent.env",
                                                           profile="btc"))
    check("--test without configuration → exit 2",
          code == 2 and payload["ok"] is False and "TELEGRAM_BOT_TOKEN" in payload["description"])
    op = FakeOpener([(200, {"ok": True, "result": {"id": 1, "username": "scalper_btc_bot"}}), ok_body(1)])
    code, payload = runner.do_test(cfg_btc(tmp / "cli"), opener=op)
    check("--test with a good token → exit 0 and two calls",
          code == 0 and payload["ok"] and len(op.calls) == 2, payload)
    check("... and the test card is the Bitcoin one",
          "Bitcoin Consensus Trade Setup" in op.calls[1]["form"]["text"])
    op = FakeOpener([(401, {"ok": False, "description": "Unauthorized"})])
    code, payload = runner.do_test(cfg, opener=op)
    check("--test with a bad token → exit 1", code == 1 and payload["ok"] is False)
    code, payload = runner.do_status(cfg, state_file)
    check("--status: exit 0, masked config + last card, no secrets",
          code == 0 and payload["configured"] and payload["last_kind"] == "stand_down"
          and payload["profile"] == "btc" and TOKEN not in json.dumps(payload))
    out = io.StringIO()
    with redirect_stdout(out):
        code = runner.main(["--status", "--env-file", str(tmp / "absent.env"),
                            "--state-file", str(tmp / "none.json")])
    body = json.loads(out.getvalue())
    check("main --status works with no .env and no state (checkout-safe)",
          code == 0 and body["configured"] is False and body["action"] == "status"
          and body["profile"] == "btc" and body["timer_unit"] == "scalper-btc-telegram.timer")

    lock_path = Path(str(state_file) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    held = lock_path.open("a+")
    fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    out = io.StringIO()
    with redirect_stdout(out):
        code = runner.main(["--verbose", "--env-file", str(tmp / "cfg" / ".env"),
                            "--state-file", str(state_file)])
    held.close()
    check("a held lock makes the run exit 0 without evaluating",
          code == 0 and "holds the lock" in out.getvalue(), out.getvalue())

    # main() end to end with the dashboard replaced by a fake context and the
    # Bot API replaced by a fake opener (no network, no feed). main() evaluates
    # against the real clock, so the fixture's 15m anchor is built relative to it.
    env = tmp / "cfg" / ".env"
    real_now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    anchor = (real_now - timedelta(minutes=8)).strftime("%Y-%m-%d %H:%M")
    expires = (real_now + timedelta(minutes=82)).strftime("%Y-%m-%d %H:%M")
    live_ready = make_setup(anchor=anchor, expires=expires)
    saved_build = runner.build_context
    runner.build_context = lambda: make_context(live_ready)
    try:
        fresh = tmp / "logs" / "main_btc_state.json"
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--dry-run", "--env-file", str(env), "--state-file", str(fresh)],
                               opener=FakeOpener([OSError("dry run must not post")]))
        check("main --dry-run prints only the card, exits 0, writes no state",
              code == 0 and out.getvalue().startswith("🟢") and not fresh.exists(),
              (code, out.getvalue()[:40]))
        op = FakeOpener([ok_body(11)])
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--env-file", str(env), "--state-file", str(fresh)], opener=op)
        body = json.loads(out.getvalue())
        check("main: an uneventful run is silent, a sent card is one JSON line",
              code == 0 and body["action"] == "send" and body["ok"] and body["kind"] == "ready"
              and len(op.calls) == 1 and TOKEN not in out.getvalue(), out.getvalue()[:120])
        op = FakeOpener([OSError("duplicate must not post")])
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--env-file", str(env), "--state-file", str(fresh)], opener=op)
        check("main: the duplicate run prints nothing, posts nothing and exits 0",
              code == 0 and out.getvalue() == "" and op.calls == [], (code, out.getvalue()[:80]))
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--verbose", "--env-file", str(env), "--state-file", str(fresh)],
                               opener=FakeOpener([]))
        check("main --verbose prints the skipped evaluation",
              code == 0 and '"action": "skip"' in out.getvalue())
        runner.build_context = lambda: make_context(waiting)
        op = FakeOpener([OSError("telegram unreachable")])
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--env-file", str(env), "--state-file", str(fresh)], opener=op)
        check("main: a failed card (here the stand-down) is reported and exits 1",
              code == 1 and '"ok": false' in out.getvalue() and "telegram unreachable" in out.getvalue()
              and len(op.calls) == 1 and TOKEN not in out.getvalue(), (code, out.getvalue()[:160]))
        check("... and the READY record is kept so the next tick retries",
              tn.load_state(fresh)["last"]["kind"] == "ready"
              and tn.load_state(fresh)["last_error"]["kind"] == "stand_down")
        runner.build_context = lambda: (_ for _ in ()).throw(RuntimeError("public feeds down"))
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--env-file", str(env), "--state-file", str(fresh)],
                               opener=FakeOpener([]))
        check("a context error is reported (visible) and exits 1",
              code == 1 and '"action": "error"' in out.getvalue() and "public feeds down" in out.getvalue())
        # The by-hand trap: `--dry-run` with the system python3 dies on
        # `import dashboard` (FastAPI). The error must name the interpreter.
        runner.build_context = lambda: (_ for _ in ()).throw(
            ModuleNotFoundError("No module named 'fastapi'"))
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--dry-run", "--env-file", str(env), "--state-file", str(fresh)],
                               opener=FakeOpener([]))
        check("a by-hand run on the wrong interpreter says which interpreter to use",
              code == 1 and "mt5env/bin/python" in out.getvalue() and "fastapi" in out.getvalue(),
              out.getvalue()[:200])
        op = FakeOpener([(200, {"ok": True, "result": {"id": 1, "username": "scalper_btc_bot"}}), ok_body(12)])
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--test", "--env-file", str(env)], opener=op)
        check("main --test: exit 0, getMe + one card, no secrets printed",
              code == 0 and len(op.calls) == 2 and TOKEN not in out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--test", "--env-file", str(tmp / "absent.env")],
                               opener=FakeOpener([]))
        check("main --test without configuration: exit 2, nothing posted", code == 2)
    finally:
        runner.build_context = saved_build

    # --- 7. AST boundaries ------------------------------------------------- #
    def strip_docstrings(tree):
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.body and isinstance(node.body[0], ast.Expr) \
                        and isinstance(node.body[0].value, ast.Constant) \
                        and isinstance(node.body[0].value.value, str):
                    node.body = node.body[1:] or [ast.Pass()]
        return tree

    def imports_of(path):
        tree = strip_docstrings(ast.parse(Path(path).read_text(encoding="utf-8")))
        names, top = set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module.split(".")[0])
        for node in tree.body:                       # module-level imports only
            if isinstance(node, ast.Import):
                top.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top.add(node.module.split(".")[0])
        return names, top, ast.unparse(tree)

    names, top, source = imports_of(ROOT / "telegram_notify.py")
    allowed = {"html", "json", "os", "re", "urllib", "datetime", "pathlib", "zoneinfo", "__future__"}
    check("telegram_notify imports stdlib only", names <= allowed, sorted(names - allowed))
    check("telegram_notify never imports the engine",
          not names & {"config", "logger", "run", "strategy", "paper", "mt5_bridge", "dashboard",
                       "gold_view", "gold_consensus", "btc_view", "btc_consensus", "portfolio",
                       "risk_guard", "live_position", "socket", "requests"})
    for token in ("order_send", "positions_get", "account_info", "MT5Bridge", "TRADING_MODE",
                  "initialize(", "symbol_select"):
        check(f"telegram_notify code (docstrings aside) has no {token}", token not in source)
    names, top, source = imports_of(ROOT / "tools" / "btc_consensus_telegram.py")
    check("runner's module-level imports are stdlib + telegram_notify only",
          top <= {"argparse", "fcntl", "json", "sys", "datetime", "pathlib", "__future__",
                  "telegram_notify"}, sorted(top))
    check("runner imports the dashboard lazily (inside build_context) and nothing else from the repo",
          names - top == {"dashboard"}, sorted(names - top))
    for token in ("mt5_bridge", "order_send", "positions_get", "account_info", "MT5Bridge", "TRADING_MODE",
                  "initialize(", "shutdown(", "symbol_select", "strategy", "paper", "risk_guard",
                  "live_position", "gold_consensus_context", "gold_view"):
        check(f"runner code (docstrings aside) has no {token}", token not in source)
    check("runner reads Bitcoin candles only through the dashboard's read-only context",
          "dashboard.btc_consensus_context()" in source and "import dashboard" in source)

    # --- 8. deploy artifacts + page surface ------------------------------- #
    for name in ("services/scalper-btc-telegram.service", "services/scalper-btc-telegram.timer"):
        text = (ROOT / name).read_text(encoding="utf-8")
        check(f"{name} exists", bool(text.strip()))
    unit = (ROOT / "services" / "scalper-btc-telegram.service").read_text(encoding="utf-8")
    check("service runs the Bitcoin notifier with the mt5env python and loads .env",
          "/root/scalper/mt5env/bin/python /root/scalper/tools/btc_consensus_telegram.py" in unit
          and "EnvironmentFile=-/root/scalper/.env" in unit)
    check("service is a oneshot without an [Install] section (timer is the only trigger)",
          "Type=oneshot" in unit
          and not any(line.strip().startswith("[Install]") for line in unit.splitlines()))
    check("the Gold service is untouched",
          "/root/scalper/tools/gold_consensus_telegram.py"
          in (ROOT / "services" / "scalper-gold-telegram.service").read_text(encoding="utf-8"))
    timer = (ROOT / "services" / "scalper-btc-telegram.timer").read_text(encoding="utf-8")
    check("timer fires at :45s on every fifth minute (the 5m grid), no catch-up burst",
          "OnCalendar=*-*-* *:00,05,10,15,20,25,30,35,40,45,50,55:45" in timer
          and "Persistent=false" in timer and "Unit=scalper-btc-telegram.service" in timer)
    check("the Gold timer still fires every minute at :15s",
          "OnCalendar=*-*-* *:*:15" in
          (ROOT / "services" / "scalper-gold-telegram.timer").read_text(encoding="utf-8"))
    runbook_text = (ROOT / "RUNBOOK.md").read_text(encoding="utf-8")
    # `.env.example` is deliberately NOT touched by this change: neither
    # deploy.sh nor tools/autosync.sh classifies it, so an edit there is an
    # unrecognised path that would fail safe and restart BOTH trading books.
    # The switch is documented in RUNBOOK.md instead.
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    check("the Bitcoin switch is documented in RUNBOOK, not in .env.example",
          "TELEGRAM_BTC_ENABLED" in runbook_text and "TELEGRAM_BTC_ENABLED" not in example)
    for path in (ROOT / "deploy.sh", ROOT / "tools" / "autosync.sh"):
        text = path.read_text(encoding="utf-8")
        check(f"{path.name} keeps tools/ and services/ inert for every unit",
              "tools/*|services/*" in text or ("tools/*" in text and "services/*" in text))
    dashboard_src = (ROOT / "dashboard.py").read_text(encoding="utf-8")
    check("dashboard builds the Bitcoin Telegram status for the tab",
          "telegram_notify.status_snapshot(profile=telegram_notify.BTC_PROFILE)" in dashboard_src)
    template = (ROOT / "templates" / "btc_consensus.html").read_text(encoding="utf-8")
    check("the Bitcoin consensus page renders the Telegram status line",
          "consensus-telegram-status" in template and "scalper-btc-telegram.timer" in template)
    check("the Bitcoin page shows the last check and its reason",
          "Last check" in template and "tg.last_check.reason" in template)
    js = (ROOT / "templates" / "_btc_consensus_alerts.js.html").read_text(encoding="utf-8")
    check("the Bitcoin alerts JS renders the server-side status and never transports",
          "renderTelegramStatus(data.telegram)" in js and "api.telegram.org" not in js
          and "TELEGRAM_" not in js)
    check("the Bitcoin alerts JS renders the last check and its reason",
          "telegramLastCheckHtml(tg)" in js and "c.reason" in js)
    gold_js = (ROOT / "templates" / "_gold_consensus_alerts.js.html").read_text(encoding="utf-8")
    gold_tpl = (ROOT / "templates" / "gold_consensus.html").read_text(encoding="utf-8")
    check("the Gold page and JS show the same last-check line",
          "telegramLastCheckHtml(tg)" in gold_js and "Last check" in gold_tpl
          and "tg.last_check.reason" in gold_tpl)
    check("both notifier tools explain a wrong-interpreter run",
          "telegram_notify.by_hand_hint(exc)" in
          (ROOT / "tools" / "gold_consensus_telegram.py").read_text(encoding="utf-8")
          and "telegram_notify.by_hand_hint(exc)" in
          (ROOT / "tools" / "btc_consensus_telegram.py").read_text(encoding="utf-8"))
    check("RUNBOOK sends candle-reading by-hand runs to the venv interpreter",
          "mt5env/bin/python tools/gold_consensus_telegram.py --dry-run" in runbook_text
          and "mt5env/bin/python tools/btc_consensus_telegram.py --dry-run" in runbook_text)
    runbook = runbook_text
    check("RUNBOOK documents the Bitcoin notifier",
          "tools/btc_consensus_telegram.py" in runbook and "scalper-btc-telegram.timer" in runbook)

    failed = RESULTS.count(False)
    print(f"\n{'ALL PASS' if failed == 0 else str(failed) + ' FAILED'}: "
          f"{RESULTS.count(True)}/{len(RESULTS)} btc-telegram-notify checks")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
