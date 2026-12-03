#!/usr/bin/env python3
"""Hermetic checks for the Telegram notifier behind `/gold/consensus`:
`telegram_notify.py` (config, formatting, transport, transition rules, state)
and `tools/gold_consensus_telegram.py` (the one-shot runner).

What must hold:

  * the user's `.env` format — `TELEGRAM_BOT_TOKEN="..."` / `TELEGRAM_CHAT_ID="..."`
    with quotes — is read correctly; process env wins; the empty placeholders
    in `.env.example` are "not configured", never a half-configured bot;
  * the bot token never appears in a masked config, a status snapshot, a
    message, an error description or the state file;
  * the A+ card carries Entry, Stop Loss, TP1/TP2/TP3 and the validity window,
    HTML-escaped, within Telegram's length limit; SELL, STALKING, stand-down
    and test cards read correctly;
  * the transport never raises: 200 → ok, 400 parse error → one plain-text
    retry, 401/429/5xx/network → ok=False with a redacted description;
  * one card per setup: READY is de-duplicated for its 30-min validity and
    re-armed afterwards (or on every anchor with repeat), STALKING re-arms after
    30 min, a feed outage never produces a stand-down, READY → wait does;
  * the runner: --dry-run sends nothing and writes nothing, a failed send keeps
    the previous state (so it is retried), a successful send persists it,
    --test exits 2 without configuration, --status needs no MT5;
  * both modules are viewer-only by construction (AST scan: stdlib imports
    only, no engine import, no order / account / `TRADING_MODE` reference).

Run:  python3 tests/test_telegram_notify.py      # exit 0 = PASS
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
NOW = datetime(2026, 12, 1, 10, 38, tzinfo=timezone.utc)


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + str(detail)) if detail else ''}")
    RESULTS.append(bool(ok))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tn = load("telegram_notify", ROOT / "telegram_notify.py")
runner = load("gold_consensus_telegram", ROOT / "tools" / "gold_consensus_telegram.py")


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
    path = tmp / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def cfg_with(tmp: Path, extra_env=None, env_text=None, **overrides):
    tmp.mkdir(parents=True, exist_ok=True)
    env_file = write_env(tmp, env_text if env_text is not None
                         else f'TELEGRAM_BOT_TOKEN="{TOKEN}"\nTELEGRAM_CHAT_ID="{CHAT}"\n')
    cfg = tn.load_telegram_config(environ=dict(extra_env or {}), env_file=env_file)
    cfg.update(overrides)
    return cfg


def make_setup(code="actionable", side="BUY", anchor="2026-12-01 10:35",
               expires="2026-12-01 11:05", available=True, symbol="GOLD"):
    plan = {
        "side": side or "BUY", "active": code == "actionable",
        "order_type": f"{(side or 'BUY').title()} Near 5m EMA(20) Value Zone",
        "reference_close": 2650.5, "entry": 2650.5, "entry_zone_low": 2649.8,
        "entry_zone_high": 2651.2, "stop_loss": 2646.9, "risk_distance": 3.6,
        "sl_atr_mult": 1.5, "tp1": 2655.9, "tp1_r": 1.5, "be_lock_price": 2650.5,
        "tp2": 2659.5, "tp2_r": 2.5, "tp3": 2663.1, "tp3_r": 3.5,
        "trigger": "5m closed inside the EMA(20) value zone.",
        "invalidation": "Setup invalidated if a 5m candle closes below SL (2646.90).",
    }
    if side == "SELL":
        plan.update(stop_loss=2654.1, tp1=2645.1, tp2=2641.5, tp3=2637.9,
                    entry_zone_low=2649.8, entry_zone_high=2651.2, be_lock_price=2650.5)
    status = {"actionable": "A+ SETUP READY", "stalking": "WAIT FOR ENTRY / PULLBACK",
              "wait": "WAIT FOR GOOD CONDITIONS", "unavailable": "UNAVAILABLE"}[code]
    setup = {
        "available": available, "symbol": symbol, "status": status, "status_code": code,
        "actionable": code == "actionable",
        "side": side if code in ("actionable", "stalking") else None,
        "consensus_direction": "bullish" if side == "BUY" else "bearish",
        "picture": "ALIGNED" if code in ("actionable", "stalking") else "NO DIRECTION",
        "headline": f"{status} — headline", "wait_reason": "Quality gates incomplete.",
        "gates_passed": 6 if code == "actionable" else (4 if code == "stalking" else 2),
        "gates_total": 6,
        "missing_conditions": [] if code == "actionable" else [
            "5. Unstretched 5m EMA(20) value zone (no impulse chasing)",
            "6. 1m fast timing confirmation (verified & not opposing 5m)"],
        "primary": plan if code in ("actionable", "stalking") else None,
        "session": {"name": "London / New York Overlap (Prime Gold Liquidity)", "in_session": True},
        "validity": {"valid_bars_5m": 6, "window_minutes": 30,
                     "anchor_closed_at": anchor, "expires_at": expires,
                     "remaining_minutes": 27.0 if code != "wait" else 0,
                     "remaining_seconds": 1620 if code != "wait" else 0,
                     "next_5m_reeval_at": "2026-12-01 10:40", "next_5m_in_seconds": 120,
                     "expired": False},
    }
    return setup


def make_context(setup):
    return {"tab": "gold_consensus", "consensus": {"available": setup["available"],
                                                   "source_mode": "mt5", "symbol": setup["symbol"],
                                                   "trade_setup": setup}}


# --------------------------------------------------------------------------- #
def main() -> int:
    # Hermetic: autosync's unit loads .env (EnvironmentFile), so the box's REAL
    # TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are exported into the gate's
    # environment. The tool is right to prefer the process env; the suite must
    # never see those values, or "--status / --test with an absent env file ⇒
    # not configured" would fail only under autosync (2026-12-01 19:30 UTC:
    # 181/183 → rollback). Remove them for the whole run.
    for key in [k for k in os.environ if k.startswith("TELEGRAM_")]:
        os.environ.pop(key, None)
    tmp = Path(tempfile.mkdtemp(prefix="tg_"))

    # --- 1. .env parsing (the user's quoted format) ---------------------- #
    env = write_env(tmp, "\n".join([
        "# comment",
        "MT5_LOGIN=123",
        'TELEGRAM_BOT_TOKEN="' + TOKEN + '"',
        "TELEGRAM_CHAT_ID='" + CHAT + "'",
        "  TELEGRAM_TIMEZONE = Asia/Kuala_Lumpur   # inline comment",
        "export TELEGRAM_NOTIFY_STALKING=0",
        "EMPTY=",
        "not a pair",
        "1BAD=x",
    ]))
    parsed = tn.parse_env_file(env)
    check("double-quoted value is unquoted", parsed.get("TELEGRAM_BOT_TOKEN") == TOKEN, parsed.get("TELEGRAM_BOT_TOKEN"))
    check("single-quoted value is unquoted", parsed.get("TELEGRAM_CHAT_ID") == CHAT)
    check("whitespace around key/value is stripped and inline comment dropped",
          parsed.get("TELEGRAM_TIMEZONE") == "Asia/Kuala_Lumpur", parsed.get("TELEGRAM_TIMEZONE"))
    check("`export` prefix accepted", parsed.get("TELEGRAM_NOTIFY_STALKING") == "0")
    check("comments, non-pairs and invalid keys ignored",
          "MT5_LOGIN" in parsed and "not a pair" not in parsed and "1BAD" not in parsed)
    check("empty value kept as empty string", parsed.get("EMPTY") == "")
    check("missing file → {}", tn.parse_env_file(tmp / "absent.env") == {})

    # --- 2. configuration ------------------------------------------------- #
    cfg = tn.load_telegram_config(environ={}, env_file=env)
    check("configured from .env alone", cfg["configured"] and cfg["source"] == "file")
    check("token read intact", cfg["bot_token"] == TOKEN)
    check("chat id read intact", cfg["chat_id"] == CHAT)
    check("token is masked (raw never shown)", TOKEN not in cfg["token_masked"] and "…" in cfg["token_masked"], cfg["token_masked"])
    check("chat id masked to its last 4", cfg["chat_masked"].endswith(CHAT[-4:]) and CHAT not in cfg["chat_masked"], cfg["chat_masked"])
    tz_label = cfg["tz_label"]
    check("timezone label is a readable name, not '+08'",
          bool(tz_label) and not tz_label.startswith(("+", "-")), tz_label)
    check("stalking toggle read from .env (0 → off)", cfg["notify_stalking"] is False)
    check("other toggles keep their defaults",
          cfg["notify_ready"] is True and cfg["notify_stand_down"] is True and cfg["repeat"] is False)
    check("timeout bounded", cfg["timeout"] == tn.SEND_TIMEOUT_SECONDS)
    # systemd's EnvironmentFile keeps a trailing comment inside an unquoted
    # value ('0   # off'): only the first token is the setting, never a silent
    # fallback to the default.
    sysd = tn.load_telegram_config(environ={
        "TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": CHAT,
        "TELEGRAM_NOTIFY_STALKING": "0   # off, too chatty", "TELEGRAM_SETUP_REPEAT": "yes # on",
        "TELEGRAM_TIMEZONE": "Asia/Kuala_Lumpur # MYT", "TELEGRAM_TIMEOUT_SECONDS": "4 # s"}, env_file=tmp / "absent.env")
    check("trailing comments after a toggle are ignored (systemd EnvironmentFile style)",
          sysd["notify_stalking"] is False and sysd["repeat"] is True, sysd["notify_stalking"])
    check("trailing comment after the timezone is ignored", sysd["tz_label"] == tz_label and sysd["timezone"] == "Asia/Kuala_Lumpur", sysd["timezone"])
    check("trailing comment after the timeout is ignored", sysd["timeout"] == 4.0, sysd["timeout"])

    env_cfg = tn.load_telegram_config(
        environ={"TELEGRAM_BOT_TOKEN": "env-token-123456", "TELEGRAM_CHAT_ID": "42",
                 "TELEGRAM_NOTIFY_READY": "no", "TELEGRAM_SETUP_REPEAT": "1",
                 "TELEGRAM_TIMEZONE": "Nowhere/Invalid"},
        env_file=env)
    check("process env wins over .env", env_cfg["bot_token"] == "env-token-123456" and env_cfg["chat_id"] == "42")
    check("source says env when both come from the process", env_cfg["source"] == "env")
    check("toggle overrides: no / 1", env_cfg["notify_ready"] is False and env_cfg["repeat"] is True)
    check("unknown timezone falls back to UTC", env_cfg["tz_label"] == "UTC" and env_cfg["tz"] == timezone.utc)

    empty_dir = tmp / "empty"
    empty_dir.mkdir()
    empty = write_env(empty_dir, 'TELEGRAM_BOT_TOKEN=""\nTELEGRAM_CHAT_ID=""\n')
    blank = tn.load_telegram_config(environ={}, env_file=empty)
    check("empty quoted placeholders are NOT configured",
          blank["configured"] is False and set(blank["missing"]) == {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"},
          blank["missing"])
    half = tn.load_telegram_config(environ={"TELEGRAM_BOT_TOKEN": TOKEN}, env_file=tmp / "absent.env")
    check("token without chat id is not configured", half["configured"] is False and half["missing"] == ["TELEGRAM_CHAT_ID"])
    check("public_config carries no raw secrets",
          TOKEN not in json.dumps(tn.public_config(cfg)) and CHAT not in json.dumps(tn.public_config(cfg)))
    check("redact() strips a secret from error text",
          tn.redact(f"boom at https://api.telegram.org/bot{TOKEN}/sendMessage", TOKEN) == "boom at https://api.telegram.org/bot***/sendMessage")
    check("redact() ignores secrets too short to matter", tn.redact("abc", "ab") == "abc")

    # --- 3. time formatting ---------------------------------------------- #
    check("UTC-only config prints UTC", tn.fmt_time("2026-12-01 10:35", env_cfg) == "10:35 UTC")
    # Hermetic: the gate must not depend on the box's system tzdata. When the
    # zone cannot load, the code falls back to UTC; the suite verifies whichever
    # branch this host provides, never the other one.
    if bool(tn.ZoneInfo) and cfg["tz"] is not timezone.utc:
        check("configured timezone is appended in parentheses",
              tn.fmt_time("2026-12-01 10:35", cfg) == f"10:35 UTC (18:35 {tz_label})",
              tn.fmt_time("2026-12-01 10:35", cfg))
        cross = tn.fmt_time("2026-12-01 17:30", cfg)
        check("a local date change shows the weekday", "Wed 01:30" in cross, cross)
    else:
        check("no system tzdata → the configured zone degrades to UTC-only times (never an error)",
              tn.fmt_time("2026-12-01 10:35", cfg) == "10:35 UTC" and tz_label == "UTC", tz_label)
    check("unparseable / missing stamps never raise", tn.fmt_time(None, cfg) == "—" and tn.fmt_time("garbage", cfg) == "garbage")
    check("ISO stamps parse too", tn.epoch_of("2026-12-01T10:35:00Z") == datetime(2026, 12, 1, 10, 35, tzinfo=timezone.utc).timestamp())

    # --- 4. message formatting ------------------------------------------- #
    setup = make_setup()
    msg = tn.format_ready_message(setup, cfg)
    for token in ("A+ BUY SETUP READY", "$2,650.50", "$2,649.80–$2,651.20", "$2,646.90",
                  "$2,655.90", "+1.5R", "$2,659.50", "+2.5R", "$2,663.10", "+3.5R",
                  "Valid until", "11:05 UTC", "27 min left", "10:35 UTC", "6/6 gates", "ALIGNED"):
        check(f"READY card contains {token!r}", token in msg)
    check("READY card is explicit that it is not a signal", "not a signal" in msg and "not an order" in msg)
    check("READY card stays under Telegram's 4096 limit", len(msg) <= tn.MESSAGE_LIMIT, len(msg))
    hostile = make_setup()
    hostile["primary"]["trigger"] = "<b>bold</b> & <script>x</script>"
    hostile_msg = tn.format_ready_message(hostile, cfg)
    check("dynamic text is HTML-escaped", "&lt;b&gt;bold&lt;/b&gt; &amp; &lt;script&gt;" in hostile_msg
          and "<script>" not in hostile_msg)
    check("message text never embeds the token or chat id", TOKEN not in msg and CHAT not in msg)
    sell = tn.format_ready_message(make_setup(side="SELL"), cfg)
    check("SELL card is a SELL", "🔴 <b>A+ SELL SETUP READY</b>" in sell and "$2,654.10" in sell and "$2,641.50" in sell)
    long = make_setup()
    long["primary"]["trigger"] = "x" * 6000
    check("oversized text is clipped, not rejected", len(tn.format_ready_message(long, cfg)) == tn.MESSAGE_LIMIT)
    check("missing numbers render as a dash, never crash",
          "—" in tn.format_ready_message({**make_setup(), "primary": {"side": "BUY"}}, cfg))

    stalk = tn.format_stalking_message(make_setup(code="stalking"), cfg)
    check("STALKING heads-up names the wait", "WAIT FOR ENTRY ZONE" in stalk and "🟡" in stalk)
    check("STALKING heads-up carries zone / SL / TPs and the missing gates",
          "$2,649.80–$2,651.20" in stalk and "$2,646.90" in stalk and "$2,655.90" in stalk
          and "Missing: 5. Unstretched" in stalk and "4/6 gates" in stalk)
    down = tn.format_stand_down_message({"side": "BUY", "expires_at": "2026-12-01 11:05",
                                         "summary": {"entry": 2650.5, "stop_loss": 2646.9,
                                                     "tp1": 2655.9, "tp2": 2659.5}},
                                        make_setup(code="wait"), cfg)
    check("stand-down says the earlier levels must not be used",
          "BUY SETUP NO LONGER ACTIVE" in down and "do not enter on them" in down
          and "$2,650.50" in down and "was valid until 11:05 UTC" in down and "WAIT FOR GOOD CONDITIONS" in down)
    check("stand-down without a previous summary still reads",
          "no longer active" in tn.format_stand_down_message({}, make_setup(code="wait"), cfg).lower())
    test_msg = tn.format_test_message(cfg, {"username": "scalper_gold_bot"})
    check("test card names the bot handle and the masked chat",
          "(@scalper_gold_bot)" in test_msg and CHAT not in test_msg and "Telegram alerts are armed" in test_msg)
    check("test card lists the enabled sends",
          "A+ SETUP READY card" in test_msg and "stand-down" in test_msg and "WAIT FOR ENTRY" not in test_msg)

    # --- 5. transport ------------------------------------------------------ #
    op = FakeOpener([ok_body(4242)])
    res = tn.send_message(cfg, msg, opener=op)
    check("200 → ok with message_id", res["ok"] and res["message_id"] == 4242 and res["status_code"] == 200, res)
    call = op.calls[0]
    check("POST goes to /bot<token>/sendMessage", call["url"] == f"https://api.telegram.org/bot{TOKEN}/sendMessage", call["url"])
    check("form carries chat_id, text, HTML parse mode and no link preview",
          call["form"]["chat_id"] == CHAT and call["form"]["parse_mode"] == "HTML"
          and call["form"]["disable_web_page_preview"] == "true" and call["form"]["text"] == msg)
    check("bounded timeout is passed through", call["timeout"] == cfg["timeout"])

    op = FakeOpener([(400, {"ok": False, "description": "Bad Request: can't parse entities: ..."}),
                     ok_body(5)])
    res = tn.send_message(cfg, "<b>broken", opener=op)
    check("400 parse error → one plain-text retry that succeeds",
          res["ok"] and res["attempts"] == 2 and res["parse_mode"] is None and len(op.calls) == 2, res)
    check("... and the retry drops parse_mode", "parse_mode" not in op.calls[1]["form"])

    op = FakeOpener([(401, {"ok": False, "description": "Unauthorized"})])
    res = tn.send_message(cfg, msg, opener=op)
    check("401 → ok=False, description kept, no retry",
          res["ok"] is False and res["status_code"] == 401 and "Unauthorized" in res["description"] and len(op.calls) == 1, res)
    op = FakeOpener([(429, {"ok": False, "description": "Too Many Requests: retry after 5", "parameters": {"retry_after": 5}})])
    res = tn.send_message(cfg, msg, opener=op)
    check("429 → ok=False with Telegram's description", res["ok"] is False and "retry after 5" in res["description"])
    op = FakeOpener([(502, b"<html>bad gateway</html>")])
    res = tn.send_message(cfg, msg, opener=op)
    check("non-JSON 5xx body → ok=False, HTTP code reported", res["ok"] is False and res["status_code"] == 502)
    op = FakeOpener([(200, b"<html>captive portal</html>")])
    res = tn.send_message(cfg, msg, opener=op)
    check("a 200 without Telegram's ok:true (proxy/portal) is NOT reported as delivered",
          res["ok"] is False and res["status_code"] == 200 and "ok:true" in res["description"], res)
    op = FakeOpener([(200, {"ok": False, "description": "chat not found"})])
    res = tn.send_message(cfg, msg, opener=op)
    check("a 200 carrying ok:false (wrong chat id) is a failure, not a delivery",
          res["ok"] is False and "chat not found" in res["description"], res)
    op = FakeOpener([OSError(f"connection refused to /bot{TOKEN}/sendMessage")])
    res = tn.send_message(cfg, msg, opener=op)
    check("network error → ok=False, no exception, token redacted",
          res["ok"] is False and TOKEN not in res["description"] and "OSError" in res["description"], res)
    op = FakeOpener([urllib.error.URLError("dns failure")])
    check("URLError → ok=False", tn.send_message(cfg, msg, opener=op)["ok"] is False)
    op = FakeOpener([ok_body()])
    res = tn.send_message({**cfg, "chat_id": ""}, msg, opener=op)
    check("unconfigured → ok=False without any HTTP call", res["ok"] is False and op.calls == [], res)
    op = FakeOpener([ok_body()])
    tn.send_message(cfg, "x" * 5000, opener=op)
    check("text is clipped to 4096 before posting", len(op.calls[0]["form"]["text"]) <= tn.MESSAGE_LIMIT)

    op = FakeOpener([(200, {"ok": True, "result": {"id": 1, "username": "scalper_gold_bot", "first_name": "Scalper"}}),
                     ok_body(9)])
    res = tn.send_test(cfg, opener=op)
    check("--test transport: getMe then sendMessage, both recorded",
          res["ok"] and res["bot_username"] == "scalper_gold_bot" and len(op.calls) == 2
          and op.calls[0]["url"].endswith("/getMe") and op.calls[1]["url"].endswith("/sendMessage"))
    check("test card names the bot that answered", "(@scalper_gold_bot)" in op.calls[1]["form"]["text"])
    op = FakeOpener([(401, {"ok": False, "description": "Unauthorized"})])
    res = tn.send_test(cfg, opener=op)
    check("--test transport: a bad token fails at getMe and posts nothing",
          res["ok"] is False and res["stage"] == "getMe" and len(op.calls) == 1, res)
    check("verify_bot without a token fails closed", tn.verify_bot({"bot_token": ""})["ok"] is False)
    res = tn.verify_bot(cfg, opener=FakeOpener([OSError("down")]))
    check("verify_bot network error → ok=False, no raise", res["ok"] is False)

    # --- 6. transition rules (toggles at their defaults: everything on) --- #
    cfg_on = cfg_with(tmp / "toggles_default")

    def decided(setup_, state, cfg_=None, now=NOW):
        return tn.decide(setup_, state, cfg_on if cfg_ is None else cfg_, now=now)

    ready = make_setup()
    d = decided(ready, None)
    check("first READY → send a ready card", d["action"] == "send" and d["kind"] == "ready", d)
    check("dedup key is READY|side|anchor", d["key"] == "READY|BUY|2026-12-01 10:35", d["key"])
    rec = d["record"]
    check("record stores expiry epoch, summary and timestamp",
          rec["expires_ts"] == datetime(2026, 12, 1, 11, 5, tzinfo=timezone.utc).timestamp()
          and rec["summary"]["entry"] == 2650.5 and rec["sent_at"] == "2026-12-01T10:38:00Z"
          and TOKEN not in json.dumps(rec), rec)
    state = {**tn.default_state(), "last": rec}
    d = decided(ready, state)
    check("READY again inside the validity window → skip", d["action"] == "skip" and "already sent" in d["reason"], d["reason"])
    check("... even on a new 5m anchor", decided(make_setup(anchor="2026-12-01 10:40", expires="2026-12-01 11:10"), state)["action"] == "skip")
    later = NOW + timedelta(minutes=28)                      # 11:06 — the card expired at 11:05
    d = decided(make_setup(anchor="2026-12-01 11:00", expires="2026-12-01 11:30"), state, now=later)
    check("READY on a later anchor after the sent card expired → a new card", d["action"] == "send" and d["key"].endswith("11:00"), d.get("key"))
    d = decided(make_setup(anchor="2026-12-01 10:40", expires="2026-12-01 11:10"), state, {**cfg_on, "repeat": True})
    check("repeat=1 → READY re-sent on every new anchor", d["action"] == "send", d)
    d = decided(ready, state, {**cfg_on, "repeat": True})
    check("repeat=1 → same anchor is still deduplicated", d["action"] == "skip")
    d = decided(make_setup(side="SELL"), state)
    check("side flip BUY → SELL is a new card", d["action"] == "send" and d["record"]["side"] == "SELL")
    d = decided(ready, None, {**cfg_on, "notify_ready": False})
    check("TELEGRAM_NOTIFY_READY=0 silences READY", d["action"] == "skip" and "disabled" in d["reason"])
    d = decided(make_setup(expires=None), None)
    check("unparsable expiry falls back to the anchor + 30-min re-arm window",
          d["record"]["expires_ts"] == tn.epoch_of("2026-12-01 10:35") + 1800, d["record"]["expires_ts"])
    d = decided(ready, {**tn.default_state(), "last": {"kind": "ready", "side": "BUY"}})
    check("a legacy record without expiry is treated as expired (re-armed once)", d["action"] == "send")

    # Material level revisions are a new card; sub-threshold noise is not.
    versioned = make_setup()
    versioned["setup_id"] = "GOLD|BUY|2026-12-01 10:35"
    versioned["levels_id"] = "levels-old"
    versioned["levels_as_of"] = "2026-12-01 10:35"
    versioned["primary"]["atr14"] = 1.0
    d = decided(versioned, None)
    versioned_state = {**tn.default_state(), "last": d["record"]}
    check("first versioned READY stores setup and level ids",
          d["record"]["setup_id"] == "GOLD|BUY|2026-12-01 10:35"
          and d["record"]["levels_id"] == "levels-old"
          and d["record"]["summary"]["levels_id"] == "levels-old")

    revised = make_setup(anchor="2026-12-01 10:40", expires="2026-12-01 11:10")
    revised["setup_id"] = "GOLD|BUY|2026-12-01 10:40"
    revised["levels_id"] = "levels-new"
    revised["levels_as_of"] = "2026-12-01 10:40"
    revised["primary"]["atr14"] = 1.0
    revised["primary"]["entry"] = 2651.0                 # +0.50 = 0.50 ATR
    d = decided(revised, versioned_state)
    check("material same-side level revision → REVISED LEVELS card",
          d["action"] == "send" and d["kind"] == "ready"
          and d["record"]["revised"] is True
          and "|REV|levels-new" in d["key"]
          and "REVISED LEVELS" in d["message"]
          and "use this version" in d["message"], d.get("key"))

    small = make_setup(anchor="2026-12-01 10:40", expires="2026-12-01 11:10")
    small["setup_id"] = "GOLD|BUY|2026-12-01 10:40"
    small["levels_id"] = "levels-small"
    small["primary"]["atr14"] = 1.0
    small["primary"]["entry"] = 2650.6                  # +0.10 < 0.25 ATR
    check("sub-threshold level noise stays deduplicated",
          decided(small, versioned_state)["action"] == "skip")

    order_change = make_setup(anchor="2026-12-01 10:40", expires="2026-12-01 11:10")
    order_change["setup_id"] = "GOLD|BUY|2026-12-01 10:40"
    order_change["levels_id"] = "levels-order"
    order_change["primary"]["atr14"] = 1.0
    order_change["primary"]["order_type"] = "Buy Limit on Pullback to 5m EMA(20)"
    check("order-type change is always a material revision",
          decided(order_change, versioned_state)["action"] == "send")
    check("TELEGRAM_NOTIFY_REVISIONS=0 keeps the original dedup behaviour",
          "disabled" in decided(revised, versioned_state,
                                {**cfg_on, "notify_revisions": False})["reason"])
    check("repeat=1 still re-sends on a new anchor when revisions are disabled",
          decided(revised, versioned_state,
                  {**cfg_on, "notify_revisions": False, "repeat": True})["action"] == "send")

    stalking = make_setup(code="stalking")
    d = decided(stalking, None)
    check("first STALKING → heads-up", d["action"] == "send" and d["kind"] == "stalking" and d["key"].startswith("STALK|BUY|"))
    st_state = {**tn.default_state(), "last": d["record"]}
    check("STALKING again within 30 min → skip",
          decided(make_setup(code="stalking", anchor="2026-12-01 10:40"), st_state)["action"] == "skip")
    check("STALKING after 30 min → re-armed",
          decided(stalking, st_state, now=NOW + timedelta(minutes=31))["action"] == "send")
    check("STALKING on the other side → sent", decided(make_setup(code="stalking", side="SELL"), st_state)["action"] == "send")
    check("TELEGRAM_NOTIFY_STALKING=0 silences the heads-up",
          "disabled" in decided(stalking, None, {**cfg_on, "notify_stalking": False})["reason"])
    d = decided(stalking, state)
    check("READY → STALKING downgrade sends the heads-up (which carries the levels), not a stand-down",
          d["kind"] == "stalking", d.get("kind"))

    waiting = make_setup(code="wait")
    check("wait with no earlier card → nothing", decided(waiting, None)["action"] == "skip")
    check("wait after a stand-down → nothing more",
          decided(waiting, {**tn.default_state(), "last": {"kind": "stand_down", "side": "BUY", "sent_ts": 1}})["action"] == "skip")
    d = decided(waiting, state)
    check("READY → wait → stand-down", d["action"] == "send" and d["kind"] == "stand_down", d)
    check("stand-down quotes the earlier card's levels and validity",
          "$2,650.50" in d["message"] and "$2,646.90" in d["message"] and "11:05 UTC" in d["message"] and "do not enter" in d["message"])
    check("stand-down record keeps the earlier summary for the page",
          d["record"]["summary"]["stop_loss"] == 2646.9 and d["record"]["side"] == "BUY")
    check("STALKING → wait → stand-down too", decided(waiting, st_state)["kind"] == "stand_down")
    check("TELEGRAM_NOTIFY_STAND_DOWN=0 silences the stand-down",
          "disabled" in decided(waiting, state, {**cfg_on, "notify_stand_down": False})["reason"])
    d = decided(make_setup(available=False, code="unavailable"), state)
    check("unavailable feed → skip, never a false stand-down", d["action"] == "skip" and "unavailable" in d["reason"], d["reason"])
    check("... and the earlier READY record is kept (so the outage is retried, not forgotten)",
          tn._normalise_state(state)["last"]["kind"] == "ready")
    check("None setup → skip", decided(None, None)["action"] == "skip")
    check("decide() never sends: a skipped evaluation returns no record", decided(waiting, None)["record"] is None)

    # --- 7. state file ----------------------------------------------------- #
    sp = tmp / "logs" / "telegram_setup_state.json"
    check("missing state file → defaults", tn.load_state(sp)["last"] is None and tn.load_state(sp)["counts"]["sent"] == 0)
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text("{corrupt json", encoding="utf-8")
    check("corrupt state file → defaults, no raise", tn.load_state(sp)["last"] is None)
    st = tn.default_state()
    st["last"] = rec
    st["counts"]["sent"] = 3
    check("save_state writes atomically (no .tmp left behind)",
          tn.save_state(st, sp) and not (tmp / "logs" / "telegram_setup_state.json.tmp").exists())
    loaded = tn.load_state(sp)
    check("state round-trips", loaded["last"]["anchor"] == rec["anchor"]
          and loaded["last"]["expires_ts"] == rec["expires_ts"] and loaded["counts"]["sent"] == 3)
    check("state file never contains the token", TOKEN not in sp.read_text())
    check("save_state to an unwritable path returns False, no raise",
          tn.save_state(st, Path("/proc/definitely/not/writable/state.json")) is False)
    snap = tn.status_snapshot(sp, cfg)
    check("status snapshot: armed, masked, last card named",
          snap["configured"] and snap["last_kind"] == "ready" and snap["last_side"] == "BUY"
          and snap["chat_masked"].endswith("4321") and TOKEN not in json.dumps(snap) and CHAT not in json.dumps(snap))
    st["last_error"] = {"kind": "ready", "at": "x", "status_code": 401, "description": "Unauthorized", "extra": "dropped"}
    tn.save_state(st, sp)
    check("status snapshot reports the last error without leaking extra fields",
          set(tn.status_snapshot(sp, cfg)["last_error"]) == {"kind", "at", "status_code", "description"})
    # "No card for hours" is answered by the last evaluation, not guessed from
    # the journal: what the notifier saw and why it stayed quiet.
    st["last_check"] = {"at": "2026-12-01T10:38:15Z", "status_code": "wait", "side": None,
                        "anchor": "2026-12-01 10:35", "action": "skip", "kind": None,
                        "reason": "no active setup (WAIT FOR GOOD CONDITIONS); nothing to say",
                        "dry_run": False, "extra": "dropped"}
    tn.save_state(st, sp)
    check("status snapshot reports the last evaluation and its reason, without extra fields",
          tn.status_snapshot(sp, cfg)["last_check"] == {
              "at": "2026-12-01T10:38:15Z", "status_code": "wait", "side": None,
              "anchor": "2026-12-01 10:35", "action": "skip", "kind": None,
              "reason": "no active setup (WAIT FOR GOOD CONDITIONS); nothing to say"})
    check("no evaluation yet → last_check is None, never an invented one",
          tn.status_snapshot(tmp / "never_written.json", cfg)["last_check"] is None)

    # --- 8. the one-shot runner ------------------------------------------- #
    state_file = tmp / "logs" / "runner_state.json"
    op = FakeOpener([OSError("dry run must not hit the network")])
    ctx = make_context(ready)
    out = io.StringIO()
    with redirect_stdout(out):
        payload = runner.run_once(cfg=cfg, context=ctx, state_path=state_file, dry_run=True, opener=op, now=NOW)
    check("--dry-run: no HTTP call", op.calls == [])
    check("--dry-run: prints the card, writes no state file", payload["dry_run"] and "$2,650.50" in payload["message"]
          and not state_file.exists())
    check("run with an unconfigured chat does nothing", runner.run_once(
        cfg=tn.load_telegram_config(environ={}, env_file=tmp / "absent.env"), context=ctx,
        state_path=state_file, now=NOW)["action"] == "not_configured")
    check("run on a non-Gold instance reads nothing and says so", runner.run_once(
        cfg=cfg, context=None, state_path=state_file, now=NOW)["reason"].startswith("Gold-only"))
    op = FakeOpener([OSError("telegram down")])
    payload = runner.run_once(cfg=cfg, context=ctx, state_path=state_file, opener=op, now=NOW)
    st = tn.load_state(state_file)
    check("failed send → action send, ok False, exit-worthy", payload["action"] == "send" and payload["ok"] is False)
    check("failed send → previous state kept (nothing recorded as sent)",
          st["last"] is None and st["counts"]["failed"] == 1 and st["last_error"]["description"].startswith("OSError"))
    op = FakeOpener([ok_body(1)])
    payload = runner.run_once(cfg=cfg, context=ctx, state_path=state_file, opener=op, now=NOW)
    st = tn.load_state(state_file)
    check("retry after failure delivers the card", payload["ok"] and payload["kind"] == "ready" and len(op.calls) == 1)
    check("success persists the card and clears the error",
          st["last"]["kind"] == "ready" and st["counts"]["sent"] == 1 and st["last_error"] is None)
    check("last_check recorded with the decision", st["last_check"]["action"] == "send" and st["last_check"]["anchor"] == "2026-12-01 10:35")
    op = FakeOpener([OSError("must not be called for a duplicate")])
    payload = runner.run_once(cfg=cfg, context=ctx, state_path=state_file, opener=op, now=NOW + timedelta(minutes=1))
    check("second run inside the validity window → deduplicated, no HTTP", payload["action"] == "skip" and op.calls == []
          and tn.load_state(state_file)["counts"]["skipped"] == 1)
    op = FakeOpener([ok_body(3)])
    payload = runner.run_once(cfg=cfg, context=make_context(make_setup(anchor="2026-12-01 10:40", expires="2026-12-01 11:10")),
                              state_path=state_file, opener=op, now=NOW + timedelta(minutes=2), repeat=True)
    check("runner: the --repeat override re-sends a READY card on a new anchor", payload["action"] == "send" and payload["ok"])
    op = FakeOpener([ok_body(2)])
    payload = runner.run_once(cfg=cfg, context=make_context(waiting), state_path=state_file, opener=op, now=NOW + timedelta(minutes=6))
    check("runner sends the stand-down when the page flips to wait", payload["kind"] == "stand_down" and payload["ok"])
    op = FakeOpener([OSError("x")])
    payload = runner.run_once(cfg=cfg, context=make_context(waiting), state_path=state_file, opener=op, now=NOW)
    check("runner: nothing more after the stand-down", payload["action"] == "skip")

    # runner CLI pieces
    code, payload = runner.do_test(tn.load_telegram_config(environ={}, env_file=tmp / "absent.env"))
    check("--test without configuration → exit 2", code == 2 and payload["ok"] is False and "TELEGRAM_BOT_TOKEN" in payload["description"])
    op = FakeOpener([(200, {"ok": True, "result": {"id": 1, "username": "scalper_gold_bot"}}), ok_body(1)])
    code, payload = runner.do_test(cfg_with(tmp / "cli", ), opener=op)
    check("--test with a good token → exit 0 and two calls", code == 0 and payload["ok"] and len(op.calls) == 2, payload)
    op = FakeOpener([(401, {"ok": False, "description": "Unauthorized"})])
    code, payload = runner.do_test(cfg, opener=op)
    check("--test with a bad token → exit 1", code == 1 and payload["ok"] is False)
    code, payload = runner.do_status(cfg, state_file)
    check("--status: exit 0, masked config + last card, no secrets",
          code == 0 and payload["configured"] and payload["last_kind"] == "stand_down"
          and TOKEN not in json.dumps(payload))
    out = io.StringIO()
    with redirect_stdout(out):
        code = runner.main(["--status", "--env-file", str(tmp / "absent.env"), "--state-file", str(tmp / "none.json")])
    body = json.loads(out.getvalue())
    check("main --status works with no .env and no state (checkout-safe)",
          code == 0 and body["configured"] is False and body["action"] == "status"
          and set(body["missing"]) == {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"})

    lock_path = Path(str(state_file) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    held = lock_path.open("a+")
    fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    out = io.StringIO()
    with redirect_stdout(out):
        code = runner.main(["--verbose", "--env-file", str(env), "--state-file", str(state_file)])
    held.close()
    check("a held lock makes the run exit 0 without evaluating", code == 0 and "holds the lock" in out.getvalue(), out.getvalue())

    # main() end to end with the dashboard replaced by a fake context and the
    # Bot API replaced by a fake opener (no network, no MT5). main() evaluates
    # against the real clock, so the fixture's 5m anchor is built relative to it.
    real_now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    anchor = (real_now - timedelta(minutes=3)).strftime("%Y-%m-%d %H:%M")
    expires = (real_now + timedelta(minutes=27)).strftime("%Y-%m-%d %H:%M")
    live_ready = make_setup(anchor=anchor, expires=expires)
    saved_build = runner.build_context
    runner.build_context = lambda: make_context(live_ready)
    try:
        fresh = tmp / "logs" / "main_state.json"
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--dry-run", "--env-file", str(env), "--state-file", str(fresh)],
                               opener=FakeOpener([OSError("dry run must not post")]))
        check("main --dry-run prints only the card, exits 0, writes no state",
              code == 0 and out.getvalue().startswith("🟢") and not fresh.exists(), (code, out.getvalue()[:40]))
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
        check("main --verbose prints the skipped evaluation", code == 0 and '"action": "skip"' in out.getvalue())
        runner.build_context = lambda: make_context(waiting)
        op = FakeOpener([OSError("telegram unreachable")])
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--env-file", str(env), "--state-file", str(fresh)], opener=op)
        check("main: a failed card (here the stand-down) is reported and exits 1 — visible in systemctl status",
              code == 1 and '"ok": false' in out.getvalue() and "telegram unreachable" in out.getvalue()
              and len(op.calls) == 1 and TOKEN not in out.getvalue(), (code, out.getvalue()[:160]))
        check("... and the READY record is kept so the next tick retries",
              tn.load_state(fresh)["last"]["kind"] == "ready" and tn.load_state(fresh)["last_error"]["kind"] == "stand_down")
        runner.build_context = lambda: (_ for _ in ()).throw(RuntimeError("mt5 bridge down"))
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--env-file", str(env), "--state-file", str(fresh)], opener=FakeOpener([]))
        check("a context error is reported (visible) and exits 1",
              code == 1 and '"action": "error"' in out.getvalue() and "mt5 bridge down" in out.getvalue())
        # The 2026-12-03 by-hand trap: `--dry-run` with the system python3 dies
        # on `import dashboard` (FastAPI). The error must name the interpreter.
        runner.build_context = lambda: (_ for _ in ()).throw(
            ModuleNotFoundError("No module named 'fastapi'"))
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--dry-run", "--env-file", str(env), "--state-file", str(fresh)],
                               opener=FakeOpener([]))
        check("a by-hand run on the wrong interpreter says which interpreter to use",
              code == 1 and "mt5env/bin/python" in out.getvalue() and "fastapi" in out.getvalue(),
              out.getvalue()[:200])
        runner.build_context = lambda: None
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--verbose", "--env-file", str(env), "--state-file", str(fresh)], opener=FakeOpener([]))
        check("non-Gold instance → exit 0, nothing read", code == 0 and "Gold-only" in out.getvalue())
        # --test through main() with the fake opener: exit code reflects delivery.
        op = FakeOpener([(200, {"ok": True, "result": {"id": 1, "username": "scalper_gold_bot"}}), ok_body(12)])
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--test", "--env-file", str(env)], opener=op)
        check("main --test: exit 0, getMe + one card, no secrets printed",
              code == 0 and len(op.calls) == 2 and TOKEN not in out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            code = runner.main(["--test", "--env-file", str(tmp / "absent.env")], opener=FakeOpener([]))
        check("main --test without configuration: exit 2, nothing posted", code == 2)
    finally:
        runner.build_context = saved_build

    # --- 9. AST boundaries ------------------------------------------------- #
    def strip_docstrings(tree):
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.body and isinstance(node.body[0], ast.Expr) \
                        and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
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
          not names & {"config", "logger", "run", "strategy", "paper", "mt5_bridge", "dashboard", "gold_view",
                       "gold_consensus", "portfolio", "risk_guard", "live_position", "socket", "requests"})
    for token in ("order_send", "positions_get", "account_info", "MT5Bridge", "TRADING_MODE", "initialize(", "symbol_select"):
        check(f"telegram_notify code (docstrings aside) has no {token}", token not in source)
    names, top, source = imports_of(ROOT / "tools" / "gold_consensus_telegram.py")
    check("runner's module-level imports are stdlib + telegram_notify only",
          top <= {"argparse", "fcntl", "json", "sys", "datetime", "pathlib", "__future__", "telegram_notify"}, sorted(top))
    check("runner imports the dashboard lazily (inside build_context) and nothing else from the repo",
          names - top == {"dashboard"}, sorted(names - top))
    for token in ("mt5_bridge", "order_send", "positions_get", "account_info", "MT5Bridge", "TRADING_MODE",
                  "initialize(", "shutdown(", "symbol_select", "strategy", "paper", "risk_guard", "live_position"):
        check(f"runner code (docstrings aside) has no {token}", token not in source)
    check("runner reaches MT5 only through the dashboard's read-only context",
          "dashboard.gold_consensus_context()" in source and "import dashboard" in source)

    # --- 10. deploy artifacts --------------------------------------------- #
    for name in ("services/scalper-gold-telegram.service", "services/scalper-gold-telegram.timer"):
        text = (ROOT / name).read_text(encoding="utf-8")
        check(f"{name} exists", bool(text.strip()))
    unit = (ROOT / "services" / "scalper-gold-telegram.service").read_text(encoding="utf-8")
    check("service runs the notifier with the mt5env python and loads .env",
          "/root/scalper/mt5env/bin/python /root/scalper/tools/gold_consensus_telegram.py" in unit
          and "EnvironmentFile=-/root/scalper/.env" in unit)
    check("service is a oneshot without an [Install] section (timer is the only trigger)",
          "Type=oneshot" in unit and not any(line.strip().startswith("[Install]") for line in unit.splitlines()))
    timer = (ROOT / "services" / "scalper-gold-telegram.timer").read_text(encoding="utf-8")
    check("timer fires every minute at :15s, no catch-up burst",
          "OnCalendar=*-*-* *:*:15" in timer and "Persistent=false" in timer and "Unit=scalper-gold-telegram.service" in timer)
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    check(".env.example documents the quoted Telegram keys",
          'TELEGRAM_BOT_TOKEN=""' in example and 'TELEGRAM_CHAT_ID=""' in example)
    for path in (ROOT / "deploy.sh", ROOT / "tools" / "autosync.sh"):
        text = path.read_text(encoding="utf-8")
        check(f"{path.name} classifies telegram_notify.py as a dashboard input",
              text.count("telegram_notify.py") >= 3, text.count("telegram_notify.py"))
    dashboard_src = (ROOT / "dashboard.py").read_text(encoding="utf-8")
    check("dashboard imports telegram_notify for the status line", "import telegram_notify" in dashboard_src)
    template = (ROOT / "templates" / "gold_consensus.html").read_text(encoding="utf-8")
    check("the consensus page renders the Telegram status line", "consensus-telegram-status" in template)

    failed = RESULTS.count(False)
    print(f"\n{'ALL PASS' if failed == 0 else str(failed) + ' FAILED'}: "
          f"{RESULTS.count(True)}/{len(RESULTS)} telegram-notify checks")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
