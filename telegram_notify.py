#!/usr/bin/env python3
"""
Telegram transport for the read-only A+ Consensus Trade Setup cards.

`tools/gold_consensus_telegram.py` (started every minute by
`services/scalper-gold-telegram.timer`) evaluates exactly what
`/gold/consensus` shows and, on a state transition, posts the setup — Entry,
Stop Loss, TP1 / TP2 / TP3 and the validity window — to the Telegram chat
named in the repo's `.env`:

    TELEGRAM_BOT_TOKEN="123456789:AA..."      # from @BotFather
    TELEGRAM_CHAT_ID="123456789"              # your chat / group id

`tools/btc_consensus_telegram.py` (started every minute by
`services/scalper-btc-telegram.timer`) does the same for `/btc/consensus`
with its own state file, its own 15m-anchored validity and `TELEGRAM_BTC_ENABLED`.

This module is the stdlib-only half of both: it reads the configuration
(process environment first, then the `.env` file, quotes stripped), formats
the messages, decides whether a transition deserves one (deduplication through
a small JSON state file) and performs the single HTTPS POST to the Bot API.
The two books are told apart by a small *profile* (`GOLD_PROFILE` /
`BTC_PROFILE`: instrument label, anchor timeframe, validity keys, re-arm
window, state/lock file, timer unit). Every public function takes an optional
`profile` and defaults to Gold, so the Gold call sites and their pinned
behaviour are unchanged.

Boundaries — the same as the page it mirrors:

* viewer-only: a Telegram card is the descriptive, closed-candle reference the
  dashboard shows. It is not a signal, not a strategy gate, never an order;
* this module imports nothing from the engine — no `config`, no MT5 bridge, no
  logger — and never touches orders, account, positions or `TRADING_MODE`;
* it never raises on a configuration, network or API problem: every function
  returns a dict that says what happened. The bot token is redacted from every
  description and is never written to the state file or the journal.
"""

from __future__ import annotations

import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:                                    # Python ≥ 3.9: optional display nicety
    from zoneinfo import ZoneInfo
except Exception:                       # pragma: no cover - tzdata missing
    ZoneInfo = None

ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"
STATE_PATH = ROOT / "logs" / "telegram_setup_state.json"
LOCK_PATH = ROOT / "logs" / "telegram_setup_state.lock"

API_BASE = "https://api.telegram.org"
SEND_TIMEOUT_SECONDS = 10.0
MESSAGE_LIMIT = 4096                   # Telegram sendMessage hard limit
STATE_VERSION = 1

TOKEN_KEY = "TELEGRAM_BOT_TOKEN"
CHAT_KEY = "TELEGRAM_CHAT_ID"
TZ_KEY = "TELEGRAM_TIMEZONE"
READY_KEY = "TELEGRAM_NOTIFY_READY"
STALKING_KEY = "TELEGRAM_NOTIFY_STALKING"
STAND_DOWN_KEY = "TELEGRAM_NOTIFY_STAND_DOWN"
REPEAT_KEY = "TELEGRAM_SETUP_REPEAT"
REVISION_KEY = "TELEGRAM_NOTIFY_REVISIONS"
API_BASE_KEY = "TELEGRAM_API_BASE"     # tests / explicit proxy only
TIMEOUT_KEY = "TELEGRAM_TIMEOUT_SECONDS"
BTC_ENABLED_KEY = "TELEGRAM_BTC_ENABLED"   # 0 = the Bitcoin sender stays silent

# A READY card is re-sent on a later anchor only once the card that went out
# has expired (its validity window has passed), or on every new anchor with
# TELEGRAM_SETUP_REPEAT=1. A STALKING heads-up re-arms after this long on the
# same side. Both keep a market that stays "ready" for hours from producing a
# message every candle, while a fresh setup is never missed.
STALKING_REARM_SECONDS = 30 * 60          # Gold: one heads-up per 30-min window
DEFAULT_REARM_SECONDS = 30 * 60
# A same-side READY card is revised only when its levels move by at least this
# many 5m ATR(14) (or the order type changes). Small tick-level recalculations
# stay deduplicated; a materially different trade does not stay silent.
LEVEL_REVISION_ATR = 0.25

# --------------------------------------------------------------------------- #
# instrument profiles
# --------------------------------------------------------------------------- #
# One notifier per book. The profile carries everything that differs between
# the Gold and the Bitcoin card: the label, the anchor timeframe the validity
# clock uses, the validity keys the card builder emits, the re-arm window, the
# dedup state/lock file and the timer unit that drives it. Nothing here reads a
# price, a vote or a level — the card itself always comes from the page payload.
GOLD_PROFILE = {
    "key": "gold",
    "instrument": "Gold",
    "default_symbol": "GOLD",
    "feed": "MT5",
    "anchor_tf": "5m",
    "next_close_key": "next_5m_reeval_at",
    "session_key": "session",
    "state_path": STATE_PATH,
    "lock_path": LOCK_PATH,
    "stalking_rearm_seconds": STALKING_REARM_SECONDS,
    "default_rearm_seconds": DEFAULT_REARM_SECONDS,
    "timer_unit": "scalper-gold-telegram.timer",
    "check_every": "every minute",
    "enabled_key": None,               # Gold is always on when configured
}

BTC_PROFILE = {
    "key": "btc",
    "instrument": "Bitcoin",
    "default_symbol": "BTC-USD",
    "feed": "BTC-USD",
    "anchor_tf": "15m",
    "next_close_key": "next_close_reeval_at",
    "session_key": "market",
    "state_path": ROOT / "logs" / "telegram_btc_setup_state.json",
    "lock_path": ROOT / "logs" / "telegram_btc_setup_state.lock",
    # Bitcoin's card is 15m-anchored and valid for 6 closed candles = 90 min,
    # so both re-arm windows follow the card's own validity, exactly as Gold's
    # 30 minutes follow its 5m card.
    "stalking_rearm_seconds": 90 * 60,
    "default_rearm_seconds": 90 * 60,
    "timer_unit": "scalper-btc-telegram.timer",
    # The Bitcoin setup is 15m-anchored and its fastest gate is the 5m
    # fast-timing check, so the timer runs on the 5m grid (:45 past every fifth
    # minute) instead of every minute like Gold's.
    "check_every": "every five minutes",
    "enabled_key": BTC_ENABLED_KEY,
}

PROFILES = {"gold": GOLD_PROFILE, "btc": BTC_PROFILE}


def profile_for(profile=None) -> dict:
    """`None` / `'gold'` / `'btc'` / a profile dict → that profile dict.

    An unknown name is a programming error (not a configuration, network or API
    problem), so it raises instead of silently notifying the wrong book.
    """
    if profile is None:
        return GOLD_PROFILE
    if isinstance(profile, dict):
        return profile
    try:
        return PROFILES[str(profile)]
    except KeyError:
        raise ValueError(f"unknown Telegram profile: {profile!r}") from None


def state_path_for(profile=None) -> Path:
    """The dedup state file of a profile, resolved at call time.

    Gold resolves through the module constant `STATE_PATH` (the same lookup the
    module has always done), so an explicitly overridden constant is honoured;
    Bitcoin always uses its own file and can never be pointed at Gold's.
    """
    prof = profile_for(profile)
    return STATE_PATH if prof is GOLD_PROFILE else Path(prof["state_path"])


def lock_path_for(profile=None) -> Path:
    """The flock file of a profile, resolved at call time (see `state_path_for`)."""
    prof = profile_for(profile)
    return LOCK_PATH if prof is GOLD_PROFILE else Path(prof["lock_path"])


KIND_READY = "ready"
KIND_STALKING = "stalking"
KIND_STAND_DOWN = "stand_down"
KIND_TEST = "test"

TRUTHY = {"1", "true", "yes", "on"}
FALSY = {"0", "false", "no", "off"}

DISCLAIMER = ("Read-only reference from closed MT5 candles — not a signal and "
              "not an order. Verify broker spread and the news calendar before "
              "any manual execution.")
BTC_DISCLAIMER = ("Read-only reference from closed BTC-USD candles — not a signal "
                  "and not an order. Verify the live quote, spread and funding "
                  "before any manual execution.")


# The Bitcoin card can be built from the broker's own BTCUSD CFD candles
# (`BTC_CLOCK_SOURCE=xm`). The closing line and the title must then say so: a
# CFD is not spot, and its tick count is not exchange volume.
BTC_XM_DISCLAIMER = ("Read-only reference from closed XM BTCUSD CFD candles — not a "
                     "signal and not an order. A broker CFD, not spot BTC-USD; volume is "
                     "broker tick count. Verify the live quote, spread and funding before "
                     "any manual execution.")
BTC_XM_LABEL = "Bitcoin (XM CFD)"


def disclaimer_for(profile=None) -> str:
    """The card's closing line: names the feed the card was actually built from."""
    return BTC_DISCLAIMER if profile_for(profile)["key"] == "btc" else DISCLAIMER


def _disclaimer(setup: dict, prof: dict) -> str:
    """Per-card disclaimers: the setup payload knows which source produced it."""
    if prof["key"] == "btc" and setup.get("price_basis") == "cfd":
        return BTC_XM_DISCLAIMER
    return disclaimer_for(prof)


def _instrument(setup: dict, prof: dict) -> str:
    """`Bitcoin` normally; `Bitcoin (XM CFD)` when the card is broker-sourced."""
    if prof["key"] == "btc" and setup.get("price_basis") == "cfd":
        return BTC_XM_LABEL
    return prof["instrument"]


def by_hand_hint(exc) -> str | None:
    """Why a by-hand run died on an import, or `None` when it is not that.

    `--status` and `--test` need nothing but the standard library, so they work
    with any interpreter. A run that actually reads candles imports the
    dashboard (FastAPI) and therefore needs the project's venv interpreter —
    the one the timer unit uses. Without this the only clue is
    `ModuleNotFoundError: No module named 'fastapi'`.
    """
    if isinstance(exc, ModuleNotFoundError):
        return ("this run reads candles, so it imports the dashboard (FastAPI): use the "
                "project's venv interpreter — the one the timer unit runs "
                "(RUNBOOK: mt5env/bin/python <this tool>). --status and --test are "
                "stdlib-only and work with any python3")
    return None


# --------------------------------------------------------------------------- #
# configuration
# --------------------------------------------------------------------------- #
def parse_env_file(path) -> dict[str, str]:
    """`KEY=VALUE` pairs from a dotenv-style file; `{}` when it cannot be read.

    Accepts `KEY=value`, `KEY="value"`, `KEY='value'`, `export KEY=value`,
    blank lines and `#` comments. Surrounding quotes (the format used for the
    Telegram keys: `TELEGRAM_BOT_TOKEN="..."`) and whitespace are stripped; an
    unquoted value loses an inline ` # comment`.
    """
    out: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1].strip()
        else:
            cut = re.search(r"\s+#", value)
            if cut:
                value = value[:cut.start()].rstrip()
        out[key] = value
    return out


def _first_token(raw) -> str:
    """`'0   # off'` → `'0'`: systemd's EnvironmentFile keeps a trailing comment
    inside an unquoted value, so only the first token is the setting."""
    return str(raw if raw is not None else "").strip().split()[0] if str(raw or "").strip() else ""


def _to_bool(raw, default: bool) -> bool:
    value = _first_token(raw).lower()
    if not value:
        return default
    if value in TRUTHY:
        return True
    if value in FALSY:
        return False
    return default


def mask_token(token: str) -> str:
    """`123456789:AAH…xyz` — enough to recognise a bot, never enough to use it."""
    token = str(token or "")
    if not token:
        return ""
    if len(token) <= 12:
        return token[:3] + "…"
    return token[:10] + "…" + token[-3:]


def mask_chat(chat_id: str) -> str:
    chat_id = str(chat_id or "")
    if not chat_id:
        return ""
    return ("•" * max(0, len(chat_id) - 4)) + chat_id[-4:]


def redact(text, *secrets) -> str:
    """Replace every secret in `text` so an error never leaks the bot token."""
    out = str(text if text is not None else "")
    for secret in secrets:
        secret = str(secret or "")
        if len(secret) >= 6:
            out = out.replace(secret, "***")
    return out


def _load_tz(name: str):
    """`(tzinfo, label)` for an IANA name; UTC for '', 'UTC' or anything unknown."""
    clean = _first_token(name)
    if not clean or clean.upper() in {"UTC", "Z", "ETC/UTC", "GMT"}:
        return timezone.utc, "UTC"
    if ZoneInfo is None:
        return timezone.utc, "UTC"
    try:
        tz = ZoneInfo(clean)
    except Exception:
        return timezone.utc, "UTC"
    label = datetime(2026, 1, 1, tzinfo=tz).tzname() or ""
    if not label or label.startswith(("+", "-")):
        # Modern tzdata carries no abbreviations for most zones (Asia/Kuala_
        # Lumpur reports '+08'); the city part of the key is the honest label.
        label = clean.split("/")[-1].replace("_", " ")
    return tz, label


def load_telegram_config(environ=None, env_file=None, profile=None) -> dict:
    """Merged Telegram configuration: process env first, then the `.env` file.

    Never raises. `configured` is False (and `missing` names the keys) when
    either the bot token or the chat id is absent or empty — the empty-string
    placeholders in `.env.example` count as absent. `enabled` is the per-book
    switch (`TELEGRAM_BTC_ENABLED`, default on); Gold has none and is always
    enabled once configured.
    """
    prof = profile_for(profile)
    env = dict(os.environ if environ is None else environ)
    file_values = parse_env_file(ENV_FILE if env_file is None else env_file)
    merged = dict(file_values)
    for key, value in env.items():
        if value is not None and str(value).strip() != "":
            merged[key] = str(value).strip()
    from_env = all(str(env.get(k) or "").strip() for k in (TOKEN_KEY, CHAT_KEY))

    token = str(merged.get(TOKEN_KEY) or "").strip()
    chat_id = str(merged.get(CHAT_KEY) or "").strip()
    missing = [key for key, value in ((TOKEN_KEY, token), (CHAT_KEY, chat_id)) if not value]
    tz, tz_label = _load_tz(merged.get(TZ_KEY) or "UTC")
    try:
        timeout = float(_first_token(merged.get(TIMEOUT_KEY)) or SEND_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        timeout = SEND_TIMEOUT_SECONDS
    timeout = min(max(timeout, 1.0), 60.0)
    enabled_key = prof.get("enabled_key")
    return {
        "profile": prof["key"],
        "enabled": _to_bool(merged.get(enabled_key), True) if enabled_key else True,
        "configured": not missing,
        "missing": missing,
        "source": "env" if from_env else ("file" if not missing else "none"),
        "bot_token": token,
        "chat_id": chat_id,
        "token_masked": mask_token(token),
        "chat_masked": mask_chat(chat_id),
        "timezone": _first_token(merged.get(TZ_KEY)) or "UTC",
        "tz": tz,
        "tz_label": tz_label,
        "notify_ready": _to_bool(merged.get(READY_KEY), True),
        "notify_stalking": _to_bool(merged.get(STALKING_KEY), True),
        "notify_stand_down": _to_bool(merged.get(STAND_DOWN_KEY), True),
        "repeat": _to_bool(merged.get(REPEAT_KEY), False),
        "notify_revisions": _to_bool(merged.get(REVISION_KEY), True),
        "api_base": str(merged.get(API_BASE_KEY) or API_BASE).rstrip("/"),
        "timeout": timeout,
    }


def public_config(cfg: dict) -> dict:
    """The configuration without secrets — for `--status`, logs and the page."""
    return {
        "profile": cfg.get("profile") or "gold",
        "enabled": bool(cfg.get("enabled", True)),
        "configured": bool(cfg.get("configured")),
        "missing": list(cfg.get("missing") or []),
        "source": cfg.get("source"),
        "token_masked": cfg.get("token_masked"),
        "chat_masked": cfg.get("chat_masked"),
        "timezone": cfg.get("timezone"),
        "tz_label": cfg.get("tz_label"),
        "notify_ready": cfg.get("notify_ready"),
        "notify_stalking": cfg.get("notify_stalking"),
        "notify_stand_down": cfg.get("notify_stand_down"),
        "repeat": cfg.get("repeat"),
        "notify_revisions": cfg.get("notify_revisions"),
    }


# --------------------------------------------------------------------------- #
# formatting helpers
# --------------------------------------------------------------------------- #
_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S",
                 "%Y-%m-%dT%H:%M", "%Y-%m-%d")


def parse_utc(text) -> datetime | None:
    """Parse the card's 'YYYY-MM-DD HH:MM' UTC stamps (ISO forms accepted)."""
    if not text:
        return None
    if isinstance(text, datetime):
        return text if text.tzinfo else text.replace(tzinfo=timezone.utc)
    raw = str(text).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        pass
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def epoch_of(text) -> float | None:
    stamp = parse_utc(text)
    return stamp.timestamp() if stamp is not None else None


def fmt_time(utc_text, cfg: dict | None = None) -> str:
    """`10:35 UTC` — plus `(18:35 Kuala Lumpur)` when a timezone is configured."""
    stamp = parse_utc(utc_text)
    if stamp is None:
        return str(utc_text or "—")
    base = stamp.strftime("%H:%M") + " UTC"
    cfg = cfg or {}
    tz = cfg.get("tz") or timezone.utc
    if cfg.get("tz_label") == "UTC" or tz is timezone.utc:
        return base
    try:
        local = stamp.astimezone(tz)
    except Exception:
        return base
    if local.utcoffset() == timedelta(0):
        return base
    clock = local.strftime("%H:%M")
    if local.date() != stamp.date():
        clock = local.strftime("%a ") + clock
    return f"{base} ({clock} {cfg.get('tz_label') or ''})".rstrip()


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def _money(value) -> str:
    if value is None:
        return "—"
    try:
        return "${:,.2f}".format(float(value))
    except (TypeError, ValueError):
        return _esc(value)


def _num(value, default: str = "—") -> str:
    if value is None:
        return default
    return _esc(value)


def _clip(text: str, limit: int = MESSAGE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def _symbol(setup: dict, profile=None) -> str:
    return _esc(setup.get("symbol") or profile_for(profile)["default_symbol"])


# --------------------------------------------------------------------------- #
# messages
# --------------------------------------------------------------------------- #
def format_ready_message(setup: dict, cfg: dict | None = None, profile=None, *,
                         revised: bool = False) -> str:
    """The full A+ card: Entry, Stop Loss, TP1/TP2/TP3, validity, trigger.

    ``revised`` marks a same-side card whose material levels changed while
    the earlier card was still inside its validity window.
    """
    cfg = cfg or {}
    prof = profile_for(profile)
    tf = prof["anchor_tf"]
    plan = setup.get("primary") or {}
    validity = setup.get("validity") or {}
    side = plan.get("side") or setup.get("side") or ""
    icon = "🔴" if side == "SELL" else "🟢"
    remaining = validity.get("remaining_minutes")
    remaining_txt = f"{int(round(float(remaining)))} min left" if remaining is not None else "re-evaluating"
    picture = setup.get("picture")
    direction = setup.get("consensus_direction")
    session = (setup.get(prof["session_key"]) or {}).get("name")
    title = (f"A+ {_esc(side)} SETUP READY — REVISED LEVELS" if revised
             else f"A+ {_esc(side)} SETUP READY")
    identity = None
    if setup.get("setup_id") or setup.get("levels_id"):
        identity = (f"🆔 {_esc(setup.get('setup_id') or '—')}"
                    f" · levels {_esc(setup.get('levels_id') or '—')}")
    lines = [
        f"{icon} <b>{title}</b> — {_instrument(setup, prof)} ({_symbol(setup, prof)})",
        ("🔁 <b>Revised card</b> — Entry / SL / TP changed materially from the "
         "previous alert; use this version, not the earlier levels.") if revised else None,
        identity,
        f"<b>Entry</b> {_money(plan.get('entry'))} · zone {_money(plan.get('entry_zone_low'))}–"
        f"{_money(plan.get('entry_zone_high'))} · {_esc(plan.get('order_type'))}",
        f"<b>Stop Loss</b> {_money(plan.get('stop_loss'))} "
        f"(1R = {_money(plan.get('risk_distance'))}, {_num(plan.get('sl_atr_mult'))}× ATR)",
        f"<b>TP1</b> {_money(plan.get('tp1'))} (+{_num(plan.get('tp1_r'))}R → SL to BE {_money(plan.get('be_lock_price'))})",
        f"<b>TP2</b> {_money(plan.get('tp2'))} (+{_num(plan.get('tp2_r'))}R · primary target)",
        f"<b>TP3</b> {_money(plan.get('tp3'))} (+{_num(plan.get('tp3_r'))}R · runner)",
        f"⏳ <b>Valid until</b> {_esc(fmt_time(validity.get('expires_at'), cfg))} · {remaining_txt} · "
        f"anchored on the {_esc(fmt_time(validity.get('anchor_closed_at'), cfg))} {tf} close",
        " · ".join(b for b in (
            _esc(session) if session else None,
            f"{_num(setup.get('gates_passed'))}/{_num(setup.get('gates_total'))} gates",
            f"{tf} consensus {_esc(direction)}" if direction else None,
            _esc(picture) if picture else None,
            f"next {tf} close {_esc(fmt_time(validity.get(prof['next_close_key']), cfg))}",
        ) if b),
        f"🎯 {_esc(plan.get('trigger'))}",
        f"⛔ {_esc(plan.get('invalidation'))}",
        f"🧱 {_esc(plan.get('stop_warning'))}" if plan.get("stop_warning") else None,
        (f"🧭 {_esc((plan.get('target_path') or {}).get('warning'))}"
         if (plan.get("target_path") or {}).get("warning") else None),
        f"⚠️ {_disclaimer(setup, prof)}",
    ]
    return _clip("\n".join(line for line in lines if line))


def format_stalking_message(setup: dict, cfg: dict | None = None, profile=None) -> str:
    """Heads-up: consensus aligned, waiting for the entry zone / fast timing."""
    cfg = cfg or {}
    prof = profile_for(profile)
    tf = prof["anchor_tf"]
    plan = setup.get("primary") or {}
    validity = setup.get("validity") or {}
    side = plan.get("side") or setup.get("side") or ""
    missing = setup.get("missing_conditions") or []
    missing_txt = "; ".join(_esc(str(item)) for item in missing[:3]) or "—"
    session = (setup.get(prof["session_key"]) or {}).get("name")
    lines = [
        f"🟡 <b>{_esc(side)} CONSENSUS ALIGNED — WAIT FOR ENTRY ZONE</b> — "
        f"{_instrument(setup, prof)} ({_symbol(setup, prof)})",
        f"Entry zone {_money(plan.get('entry_zone_low'))}–{_money(plan.get('entry_zone_high'))} · "
        f"SL {_money(plan.get('stop_loss'))} · TP1 {_money(plan.get('tp1'))} / "
        f"TP2 {_money(plan.get('tp2'))} / TP3 {_money(plan.get('tp3'))}",
        f"Last {tf} close {_money(plan.get('reference_close'))} · {_esc(plan.get('order_type'))}",
        f"Missing: {missing_txt}",
        f"⚠️ {_disclaimer(setup, prof)}",
        " · ".join(b for b in (
            f"{_num(setup.get('gates_passed'))}/{_num(setup.get('gates_total'))} gates",
            _esc(session) if session else None,
            f"next {tf} close {_esc(fmt_time(validity.get(prof['next_close_key']), cfg))}",
        ) if b),
        "⚠️ Read-only reference — not a signal. The full A+ card is sent once all 6 gates pass.",
    ]
    return _clip("\n".join(line for line in lines if line))


def format_stand_down_message(previous: dict, setup: dict, cfg: dict | None = None,
                              profile=None) -> str:
    """The earlier card is no longer active — do not act on its levels."""
    cfg = cfg or {}
    prof = profile_for(profile)
    summary = (previous or {}).get("summary") or {}
    side = (previous or {}).get("side") or summary.get("side") or ""
    status = setup.get("status") or ""
    headline = setup.get("headline") or ""
    reason = setup.get("wait_reason") or ""
    valid_until = previous.get("expires_at") or summary.get("expires_at")
    valid_txt = f" — was valid until {_esc(fmt_time(valid_until, cfg))}" if valid_until else ""
    levels = (
        f"Earlier levels — <b>do not enter on them</b>: Entry {_money(summary.get('entry'))} · "
        f"SL {_money(summary.get('stop_loss'))} · TP1 {_money(summary.get('tp1'))} / "
        f"TP2 {_money(summary.get('tp2'))}{valid_txt}"
        if summary.get("entry") is not None else
        "Earlier levels — <b>do not enter on them</b>: the card that went out is no longer active."
    )
    earlier_cfd = (previous or {}).get("price_basis") == "cfd"
    lines = [
        f"⚪ <b>{_esc(side)} SETUP NO LONGER ACTIVE</b> — "
        f"{BTC_XM_LABEL if earlier_cfd else prof['instrument']} ({_symbol(setup, prof)})",
        f"Now: <b>{_esc(status)}</b> — {_esc(headline)}",
        f"Why: {_esc(reason)}" if reason else None,
        levels,
        "A new card is sent only when a fresh setup aligns on closed candles.",
        f"⚠️ {BTC_XM_DISCLAIMER if earlier_cfd else disclaimer_for(prof)}",
    ]
    return _clip("\n".join(line for line in lines if line))


def format_test_message(cfg: dict, me: dict | None = None, profile=None) -> str:
    """What `--test` posts: proves the token, the chat and the toggles at once."""
    prof = profile_for(profile)
    me = me or {}
    who = f" (@{_esc(me.get('username'))})" if me.get("username") else ""
    sends = ["A+ SETUP READY card (Entry / SL / TP1–TP3 / validity window)"]
    if cfg.get("notify_revisions", True):
        sends.append("REVISED LEVELS card when Entry / SL / TP moves materially")
    if cfg.get("notify_stalking"):
        sends.append("WAIT FOR ENTRY heads-up while consensus is aligned")
    if cfg.get("notify_stand_down"):
        sends.append("stand-down when a card expires or the setup invalidates")
    tz_txt = (f"UTC and {cfg.get('tz_label')}"
              if (cfg.get("tz_label") and cfg.get("tz_label") != "UTC") else "UTC")
    lines = [
        f"✅ <b>Scalper Telegram alerts are armed</b> — A+ {prof['instrument']} Consensus Trade Setup",
        f"Bot {_esc(cfg.get('token_masked'))}{who} · chat {_esc(cfg.get('chat_masked'))}",
        f"Sends: {'; '.join(sends)}" + (f"; re-sends the READY card on every {prof['anchor_tf']} close (TELEGRAM_SETUP_REPEAT=1)" if cfg.get("repeat") else "") + ".",
        f"Times are shown in {tz_txt}. Checked {prof['check_every']} by {prof['timer_unit']}.",
        f"⚠️ {disclaimer_for(prof)}",
    ]
    return _clip("\n".join(lines))


# --------------------------------------------------------------------------- #
# transport
# --------------------------------------------------------------------------- #
class _Response:
    """Minimal file-like answer so tests can fake `open()` without sockets."""

    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, *_) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _post(url: str, form: dict, *, timeout: float, opener):
    data = urllib.parse.urlencode(form).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "User-Agent": "scalper-gold-consensus-telegram/1.0"},
    )
    client = opener or urllib.request.build_opener()
    try:
        handle = client.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:
            pass
        return exc.code, body
    with handle:
        status = getattr(handle, "status", None) or handle.getcode()
        return int(status), handle.read()


def _decode(body: bytes) -> dict:
    try:
        parsed = json.loads(body.decode("utf-8", "replace") or "{}")
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def send_message(cfg: dict, text: str, *, opener=None, timeout: float | None = None,
                 api_base: str | None = None) -> dict:
    """One `sendMessage` to the configured chat. Never raises.

    HTML parse mode with every dynamic value escaped; if Telegram still
    refuses the entities (HTTP 400) the text is retried once as plain text.
    The result carries `ok`, `status_code`, a token-redacted `description`,
    `message_id` and the parse mode that was accepted.
    """
    token = str(cfg.get("bot_token") or "")
    chat_id = str(cfg.get("chat_id") or "")
    base = str(api_base or cfg.get("api_base") or API_BASE).rstrip("/")
    timeout = float(timeout if timeout is not None else cfg.get("timeout") or SEND_TIMEOUT_SECONDS)
    text = _clip(str(text or ""))
    result = {"ok": False, "status_code": None, "description": "", "message_id": None,
              "parse_mode": None, "attempts": 0}
    if not token or not chat_id:
        result["description"] = "Telegram is not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)"
        return result
    url = f"{base}/bot{token}/sendMessage"
    for parse_mode in ("HTML", None):
        form = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
        if parse_mode:
            form["parse_mode"] = parse_mode
        result["attempts"] += 1
        try:
            status, body = _post(url, form, timeout=timeout, opener=opener)
        except Exception as exc:                       # network / DNS / timeout
            result["status_code"] = None
            result["description"] = f"{type(exc).__name__}: {redact(exc, token)}"
            result["parse_mode"] = parse_mode
            return result
        payload = _decode(body)
        description = redact(payload.get("description") or f"HTTP {status}", token)
        result["status_code"] = int(status)
        result["parse_mode"] = parse_mode
        if 200 <= status < 300 and payload.get("ok") is not True:
            # A 200 without Telegram's {"ok": true} (proxy / captive portal, or
            # an API error Telegram chose to answer 200 for) is not a delivery:
            # fail closed rather than report a card as sent.
            result["description"] = (payload.get("description")
                                     or "unexpected 200 response without Telegram's ok:true")
            return result
        if 200 <= status < 300:
            sent = payload.get("result") or {}
            result.update(ok=True, description=description or "OK",
                          message_id=sent.get("message_id") if isinstance(sent, dict) else None)
            return result
        result["description"] = description
        retry_plain = status == 400 and parse_mode == "HTML" and "parse" in description.lower()
        if not retry_plain:
            return result
    return result


def verify_bot(cfg: dict, *, opener=None, timeout: float | None = None,
               api_base: str | None = None) -> dict:
    """`getMe`: proves the token without posting anything. Never raises."""
    token = str(cfg.get("bot_token") or "")
    base = str(api_base or cfg.get("api_base") or API_BASE).rstrip("/")
    timeout = float(timeout if timeout is not None else cfg.get("timeout") or SEND_TIMEOUT_SECONDS)
    if not token:
        return {"ok": False, "description": "Telegram is not configured (TELEGRAM_BOT_TOKEN)"}
    url = f"{base}/bot{token}/getMe"
    try:
        status, body = _post(url, {}, timeout=timeout, opener=opener)
    except Exception as exc:
        return {"ok": False, "description": f"{type(exc).__name__}: {redact(exc, token)}"}
    payload = _decode(body)
    me = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    ok = 200 <= status < 300 and bool(me.get("id"))
    return {"ok": ok, "status_code": int(status),
            "description": redact(payload.get("description") or f"HTTP {status}", token),
            "id": me.get("id"), "username": me.get("username"), "first_name": me.get("first_name")}


def send_test(cfg: dict, *, opener=None, timeout: float | None = None,
              api_base: str | None = None, profile=None) -> dict:
    """`getMe` then a test card; the result names the bot that answered."""
    me = verify_bot(cfg, opener=opener, timeout=timeout, api_base=api_base)
    if not me.get("ok"):
        return {"ok": False, "stage": "getMe", "description": me.get("description"),
                "status_code": me.get("status_code")}
    sent = send_message(cfg, format_test_message(cfg, me, profile=profile), opener=opener,
                        timeout=timeout, api_base=api_base)
    sent["stage"] = "sendMessage"
    sent["bot_username"] = me.get("username")
    return sent


# --------------------------------------------------------------------------- #
# state (deduplication)
# --------------------------------------------------------------------------- #
def default_state() -> dict:
    return {"version": STATE_VERSION, "updated_at": None, "last": None,
            "last_check": None, "last_error": None,
            "counts": {"sent": 0, "failed": 0, "skipped": 0}}


def _normalise_state(raw) -> dict:
    state = default_state()
    if not isinstance(raw, dict):
        return state
    state["updated_at"] = raw.get("updated_at")
    state["last"] = raw.get("last") if isinstance(raw.get("last"), dict) else None
    state["last_check"] = raw.get("last_check") if isinstance(raw.get("last_check"), dict) else None
    state["last_error"] = raw.get("last_error") if isinstance(raw.get("last_error"), dict) else None
    counts = raw.get("counts")
    if isinstance(counts, dict):
        for key in state["counts"]:
            try:
                state["counts"][key] = int(counts.get(key) or 0)
            except (TypeError, ValueError):
                pass
    return state


def load_state(path=None) -> dict:
    """The notifier's memory. A missing or corrupt file is an empty state."""
    path = Path(path or STATE_PATH)
    try:
        return _normalise_state(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        return default_state()


def save_state(state: dict, path=None) -> bool:
    """Atomic write (temp file + rename); True when the file is in place."""
    path = Path(path or STATE_PATH)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _iso(stamp: datetime) -> str:
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _summary_for(kind: str, setup: dict, previous: dict | None) -> dict:
    plan = setup.get("primary") or {}
    if kind == KIND_STAND_DOWN:
        return dict((previous or {}).get("summary") or {})
    return {
        "side": plan.get("side") or setup.get("side"),
        "setup_id": setup.get("setup_id"),
        "levels_id": setup.get("levels_id"),
        "levels_as_of": setup.get("levels_as_of"),
        "order_type": plan.get("order_type"),
        "atr14": plan.get("atr14"),
        "entry": plan.get("entry"),
        "entry_zone_low": plan.get("entry_zone_low"),
        "entry_zone_high": plan.get("entry_zone_high"),
        "stop_loss": plan.get("stop_loss"),
        "tp1": plan.get("tp1"),
        "tp2": plan.get("tp2"),
        "tp3": plan.get("tp3"),
        "expires_at": (setup.get("validity") or {}).get("expires_at"),
    }


def _skip(reason: str, **extra) -> dict:
    return {"action": "skip", "kind": None, "reason": reason, "message": None,
            "key": None, "record": None, **extra}


def _send(kind: str, message: str, key: str, record: dict) -> dict:
    return {"action": "send", "kind": kind, "reason": None, "message": message,
            "key": key, "record": record}


def _material_revision(previous: dict, setup: dict, plan: dict) -> bool:
    """True when a same-side READY card's trade levels changed materially.

    Identity fields are required: legacy records without them keep the old
    dedup behaviour. The comparison uses the current 5m ATR(14), so a few
    cents of recalculation do not produce a new card while a genuinely
    different entry/stop/target set does.
    """
    if not previous or previous.get("kind") != KIND_READY:
        return False
    summary = previous.get("summary") or {}
    old_id = summary.get("levels_id") or previous.get("levels_id")
    new_id = setup.get("levels_id") or plan.get("levels_id")
    if not old_id or not new_id or old_id == new_id:
        return False
    if summary.get("order_type") and plan.get("order_type") \
            and summary.get("order_type") != plan.get("order_type"):
        return True
    try:
        atr = float(plan.get("atr14") or summary.get("atr14") or 0.0)
    except (TypeError, ValueError):
        atr = 0.0
    threshold = max(0.0, LEVEL_REVISION_ATR * atr)
    compared = False
    for key in ("entry", "stop_loss", "tp1", "tp2", "tp3"):
        old, new = summary.get(key), plan.get(key)
        if old is None or new is None:
            continue
        try:
            moved = abs(float(new) - float(old))
        except (TypeError, ValueError):
            return True
        compared = True
        if moved >= threshold:
            return True
    return not compared


def decide(setup: dict | None, state: dict | None, cfg: dict, *,
           now: datetime | None = None, profile=None) -> dict:
    """Pure transition logic: does this card deserve a Telegram message?

    Returns `{"action": "send"|"skip", "kind", "reason", "message", "key",
    "record"}`. `record` is what becomes `state["last"]` *after a successful
    send*; a skipped evaluation never changes it, so a feed outage or a
    failed POST is retried on the next run instead of being forgotten.

    Rules (defaults; every one has a `TELEGRAM_*` toggle). The anchor
    timeframe and the re-arm windows come from the profile — 5m / 30 min for
    Gold, 15m / 90 min for Bitcoin:

    * wait / stand-aside            → nothing
    * unavailable (no closed bar)   → nothing, state kept (never a false
                                      stand-down on a dead feed)
    * anything → A+ READY           → full card. Re-sent on a later anchor
                                      only after the sent card's validity
                                      window passed (or every anchor with
                                      TELEGRAM_SETUP_REPEAT=1); a side flip
                                      is always a new card. While the card is
                                      still valid, a material Entry/SL/TP
                                      revision sends a REVISED LEVELS card
                                      unless TELEGRAM_NOTIFY_REVISIONS=0.
    * anything → STALKING           → heads-up, re-armed after one validity
                                      window per side
    * READY/STALKING → wait         → stand-down quoting the earlier levels
    """
    prof = profile_for(profile)
    tf = prof["anchor_tf"]
    rearm_seconds = prof["stalking_rearm_seconds"]
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    now_ts = current.timestamp()
    state = _normalise_state(state)
    previous = state.get("last") or {}
    if not setup or not setup.get("available"):
        return _skip(f"setup unavailable — no closed {tf} {prof['feed']} candles; nothing to say")
    code = setup.get("status_code")
    side = setup.get("side")
    plan = setup.get("primary")
    validity = setup.get("validity") or {}
    anchor = validity.get("anchor_closed_at") or validity.get("anchor_closed_time") or "bar"
    prev_kind = previous.get("kind")
    prev_side = previous.get("side")
    prev_sent_ts = previous.get("sent_ts")
    prev_expires_ts = previous.get("expires_ts")
    prev_ready_active = (prev_kind == KIND_READY and prev_sent_ts is not None
                         and prev_expires_ts is not None and now_ts < prev_expires_ts)

    if code == "actionable" and side in ("BUY", "SELL") and plan:
        if not cfg.get("notify_ready", True):
            return _skip("A+ READY notifications are disabled (TELEGRAM_NOTIFY_READY=0)")
        revision = False
        if prev_ready_active and prev_side == side:
            new_anchor = anchor != previous.get("anchor")
            revision = _material_revision(previous, setup, plan)
            send_revision = revision and bool(cfg.get("notify_revisions", True))
            if not (cfg.get("repeat") and new_anchor) and not send_revision:
                left = max(0, int(round((prev_expires_ts - now_ts) / 60)))
                reason = (f"the {side} A+ card for this setup was already sent "
                          f"({left} min of its validity left)")
                if revision and not cfg.get("notify_revisions", True):
                    reason += "; revised-level alerts are disabled"
                return _skip(reason)
        else:
            send_revision = False
        expires_ts = epoch_of(validity.get("expires_at"))
        if expires_ts is None:
            anchor_ts = epoch_of(anchor)
            fallback = prof["default_rearm_seconds"]
            expires_ts = (anchor_ts + fallback) if anchor_ts else now_ts + fallback
        record = {
            "kind": KIND_READY, "side": side, "status_code": code, "anchor": anchor,
            "expires_at": validity.get("expires_at"), "expires_ts": expires_ts,
            "sent_at": _iso(current), "sent_ts": now_ts,
            "setup_id": setup.get("setup_id"),
            "levels_id": setup.get("levels_id"),
            "revised": bool(send_revision),
            "summary": _summary_for(KIND_READY, setup, None),
        }
        key = f"READY|{side}|{anchor}"
        if send_revision:
            key += f"|REV|{setup.get('levels_id') or 'levels'}"
        return _send(KIND_READY,
                     format_ready_message(setup, cfg, profile=prof, revised=send_revision),
                     key, record)

    if code == "stalking" and side in ("BUY", "SELL") and plan:
        if not cfg.get("notify_stalking", True):
            return _skip("STALKING notifications are disabled (TELEGRAM_NOTIFY_STALKING=0)")
        if prev_kind == KIND_STALKING and prev_side == side and prev_sent_ts is not None \
                and (now_ts - float(prev_sent_ts)) < rearm_seconds:
            return _skip(f"the {side} WAIT FOR ENTRY heads-up was sent less than "
                         f"{int(rearm_seconds // 60)} min ago")
        record = {
            "kind": KIND_STALKING, "side": side, "status_code": code, "anchor": anchor,
            "expires_at": None, "expires_ts": None,
            "sent_at": _iso(current), "sent_ts": now_ts,
            "summary": _summary_for(KIND_STALKING, setup, None),
        }
        return _send(KIND_STALKING, format_stalking_message(setup, cfg, profile=prof),
                     f"STALK|{side}|{anchor}", record)

    if prev_kind in (KIND_READY, KIND_STALKING):
        if not cfg.get("notify_stand_down", True):
            return _skip("stand-down notifications are disabled (TELEGRAM_NOTIFY_STAND_DOWN=0)")
        record = {
            "kind": KIND_STAND_DOWN, "side": prev_side, "status_code": code, "anchor": anchor,
            "expires_at": None, "expires_ts": None,
            "sent_at": _iso(current), "sent_ts": now_ts,
            "summary": _summary_for(KIND_STAND_DOWN, setup, previous),
        }
        return _send(KIND_STAND_DOWN, format_stand_down_message(previous, setup, cfg, profile=prof),
                     f"DOWN|{prev_side}|{prev_kind}|{anchor}", record)

    return _skip(f"no active setup ({setup.get('status') or code}); nothing to say")


def status_snapshot(path=None, cfg: dict | None = None, profile=None) -> dict:
    """What the dashboard shows: armed or not, and the last card that went out.

    Secrets never leave this function — only the masked token and chat id.
    """
    prof = profile_for(profile)
    cfg = cfg if cfg is not None else load_telegram_config(profile=prof)
    resolved = Path(path) if path else state_path_for(prof)
    state = load_state(resolved)
    last = state.get("last") or {}
    error = state.get("last_error") or {}
    check = state.get("last_check") or {}
    return {
        **public_config(cfg),
        # The profile argument is authoritative: a caller can hand in a config
        # loaded for the other book, but the snapshot always names the book it
        # is reporting on.
        "profile": prof["key"],
        "last_kind": last.get("kind"),
        "last_side": last.get("side"),
        "last_anchor": last.get("anchor"),
        "last_setup_id": last.get("setup_id"),
        "last_levels_id": last.get("levels_id"),
        "last_revised": bool(last.get("revised")),
        "last_sent_at": last.get("sent_at"),
        "last_ok": True if last else None,
        "last_error": {k: error.get(k) for k in ("kind", "at", "status_code", "description")} if error else None,
        # The most recent evaluation, whatever it decided. "No card for hours"
        # is almost always answered here: the notifier is alive and its reason
        # for staying quiet (no active setup, a dead feed, a card already sent,
        # a toggle off) — so it never has to be inferred from the journal.
        "last_check": ({k: check.get(k) for k in
                        ("at", "status_code", "side", "anchor", "action", "kind", "reason")}
                       if check else None),
        "counts": dict(state.get("counts") or {}),
        "state_path": str(resolved),
        "timer_unit": prof["timer_unit"],
    }
