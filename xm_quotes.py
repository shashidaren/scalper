"""Read-only local XM quote snapshot reader; never accesses MT5 or the network.

Two independent surfaces:

* `read_snapshot()` — GOLD/BTCUSD bid/ask, fail-closed on a stale publisher.
* `read_btc_history()` / `read_btc_history_utc()` — the staged BTCUSD candles.
  The first returns broker-clock labels only. The second additionally converts
  to UTC using the bounded intervals from `tools/xm_clock_evidence.py` and
  judges the newest candle's freshness in UTC; it refuses (never guesses) when
  the evidence is missing, stale, or does not cover the candles.
"""
import json
import math
import os
import sys
import time
from pathlib import Path
from datetime import datetime, timezone

DEFAULT_PATH = "/var/lib/scalper-mt5/xm-quotes.json"
SYMBOLS = ("GOLD", "BTCUSD")
MAX_AGE = 30.0


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _location(data):
    """`{server, path, company}` the publisher stamped, or `{}` when it did not.

    Bounded and shape-checked: this is only ever compared with an operator's
    claim, never used to derive prices, offsets or a symbol.
    """
    raw = data.get("location") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key in ("server", "path", "company"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()[:260]
    return out


def read_snapshot(path=None, now=None):
    """Return only validated market fields. A stale writer never looks live."""
    now = time.time() if now is None else float(now)
    result = {"source": "XM MT5", "connected": False,
              "error": "XM quote feed unavailable", "quotes": {}}
    try:
        with Path(path or os.environ.get("XM_QUOTES_FILE", DEFAULT_PATH)).open(encoding="utf-8") as f:
            raw = f.read(16385)
        if len(raw) > 16384:
            return result
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("version") != 1 or data.get("source") != "XM MT5":
            return result
        published = _number(data.get("published_at"))
        if published is None or not -2 <= now - published <= MAX_AGE:
            result["error"] = "XM quote feed is stale or clock is inconsistent"
            return result
        location = _location(data)
        if location:
            result["location"] = location
        quotes = data.get("quotes")
        if not isinstance(quotes, dict):
            return result
        result.update(connected=True, error=None)
        for name in SYMBOLS:
            row = quotes.get(name)
            if not isinstance(row, dict):
                result["quotes"][name] = {"status": "unavailable"}
                continue
            bid, ask = _number(row.get("bid")), _number(row.get("ask"))
            if bid is None or ask is None or bid <= 0 or ask < bid:
                result["quotes"][name] = {"status": "unavailable"}
                continue
            changed = _number(row.get("last_change_at"))
            status, age = "waiting for an update", None
            if changed is not None:
                age = now - changed
                if changed > published + 2 or age < -2:
                    status, age = "clock inconsistent", None
                elif age <= MAX_AGE:
                    status = "recently changed"
                else:
                    status = "stale"
            result["quotes"][name] = {"bid": bid, "ask": ask,
                                      "status": status, "seconds_since_change": age}
        return result
    except (OSError, ValueError, TypeError, UnicodeError):
        return result

BTC_HISTORY_PATH = "/var/lib/scalper-mt5/xm-btc-history.json"
GOLD_HISTORY_PATH = "/var/lib/scalper-mt5/xm-gold-history.json"
BTC_HISTORY_FRAMES = ("5m", "15m", "1h", "4h", "1d")
GOLD_HISTORY_FRAMES = ("1m", "5m", "15m", "1h", "1d")
BTC_HISTORY_MAX_AGE = 90.0
HISTORY_SPECS = {
    "BTCUSD": {"path": BTC_HISTORY_PATH, "env": "XM_BTC_HISTORY_FILE",
               "frames": BTC_HISTORY_FRAMES},
    "GOLD": {"path": GOLD_HISTORY_PATH, "env": "XM_GOLD_HISTORY_FILE",
             "frames": GOLD_HISTORY_FRAMES},
}


def read_btc_history(tf, path=None, now=None):
    """Return labelled broker-clock bars; never infer UTC or use a fallback."""
    return _read_history(tf, "BTCUSD", path=path, now=now)


def read_gold_history(tf, path=None, now=None):
    """Return labelled broker-clock GOLD bars; never infer UTC or fall back."""
    return _read_history(tf, "GOLD", path=path, now=now)


def _read_history(tf, symbol, path=None, now=None):
    spec = HISTORY_SPECS[symbol]
    result = {"source": "XM MT5", "symbol": symbol, "tf": tf,
              "available": False, "error": "XM candle snapshot unavailable", "bars": []}
    if tf not in spec["frames"]:
        result["error"] = "Unsupported timeframe"
        return result
    now = time.time() if now is None else float(now)
    try:
        with Path(path or os.environ.get(spec["env"], spec["path"])).open(encoding="utf-8") as f:
            raw = f.read(524289)
        if len(raw) > 524288:
            return result
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("version") != 1
                or data.get("source") != "XM MT5" or data.get("symbol") != symbol):
            return result
        stamp = _number(data.get("published_at"))
        # A stale publisher and a disagreeing host clock are different faults
        # with different fixes; the old single message named both and so told the
        # operator nothing. Say which one it is, and in seconds.
        if stamp is None:
            result["error"] = "XM candle snapshot has no readable published_at"
            return result
        age = now - stamp
        if age > BTC_HISTORY_MAX_AGE:
            result["error"] = (f"XM candle publisher stale — last snapshot {age:.0f}s old "
                               f"(limit {BTC_HISTORY_MAX_AGE:.0f}s); it is not running")
            return result
        if age < -2:
            result["error"] = (f"host clock is {-age:.0f}s BEHIND the publisher's clock — "
                               "the two hosts disagree, so freshness cannot be judged")
            return result
        location = _location(data)
        if location:
            result["location"] = location
        elif "location" not in data:
            # New publishers ALWAYS emit the key (maybe empty strings). Its
            # absence means the process writing this file predates the stamp, so
            # say that instead of leaving a bare None to be misread.
            result["stale_publisher_code"] = True
        if data.get("connected") is not True:
            result["error"] = "XM terminal disconnected or wrong broker"
            return result
        frames = data.get("frames")
        rows = frames.get(tf) if isinstance(frames, dict) else None
        if not isinstance(rows, list) or not 2 <= len(rows) <= 300:
            result["error"] = "XM candles unavailable for this timeframe"
            return result
        bars = []
        for row in rows:
            if not isinstance(row, dict):
                return result
            server = row.get("server_time")
            vol = row.get("tick_volume")
            if (isinstance(server, bool) or not isinstance(server, int)
                    or not 946684800 <= server <= 4102444800
                    or isinstance(vol, bool) or not isinstance(vol, int) or vol < 0):
                return result
            prices = {k: _number(row.get(k)) for k in ("open", "high", "low", "close")}
            if (any(v is None or v <= 0 for v in prices.values())
                    or prices["high"] < max(prices["open"], prices["close"])
                    or prices["low"] > min(prices["open"], prices["close"])
                    or prices["low"] > prices["high"]
                    or (bars and server <= bars[-1]["server_time"])):
                return result
            # Decoding the numeric clock label with UTC avoids host timezone
            # conversion; the resulting text is broker time, NOT UTC.
            label = datetime.fromtimestamp(server, timezone.utc).strftime("%Y-%m-%d %H:%M")
            bars.append({"server_time": server, "broker_time": label,
                         **prices, "tick_volume": vol})
        result.update(available=True, error=None, bars=bars,
                      published_at=stamp, publisher_age_seconds=max(0.0, now - stamp),
                      time_basis="Broker server clock; UTC offset and historical DST rules not verified")
        return result
    except (OSError, ValueError, TypeError, UnicodeError, OverflowError):
        return result


# --- staged BTCUSD: broker clock → UTC with bounded, recorded evidence -------- #
DEFAULT_CLOCK_EVIDENCE = Path(__file__).resolve().parent / "docs" / "xm_clock_evidence_2026-12-06.json"
# Claims the OPERATOR states about this terminal: the server it is connected to,
# a sha256 footprint of account/server identity (never the login), and the
# earliest candle UTC the host actually saw. Kept outside the repo so a
# dashboard restart needs no service-unit change (the snapshot-path pattern),
# and never containing a credential.
DEFAULT_CLOCK_CLAIMS_PATH = "/var/lib/scalper-mt5/xm-btc-clock.json"
CLOCK_CLAIM_KEYS = ("server", "account_footprint", "observed_from")
# Dashboard-side switches (BTC_CLOCK_SOURCE, XM_CLOCK_COMPANY, snapshot paths).
# The dashboard units do not read the repo `.env`, and adding `EnvironmentFile=`
# to a unit means editing a service unit — so these are read from a small
# hand-installed defaults file instead. `$ENV_VARS_FILE` still wins, and unset
# variables keep the shipped behaviour (public feed, no XM source).
DEFAULT_ENV_VARS_FILE = "/etc/scalper/xm-clock.env"
ENV_VARS_FILE_KEYS = ("BTC_CLOCK_SOURCE", "XM_CLOCK_COMPANY", "XM_QUOTES_FILE",
                      "XM_BTC_HISTORY_FILE", "XM_BTC_CLOCK_FILE",
                      "GOLD_CLOCK_SOURCE", "XM_GOLD_HISTORY_FILE")


def load_env_vars(path=None):
    """Load allow-listed dashboard switches once; never overrides the real env.

    Read-only, tiny (`KEY=VALUE`, optional quotes, `#` comments), and it stores
    nothing: a malformed line or a missing file simply leaves the defaults.
    Returns the file used, or `None`.
    """
    target = Path(path or os.environ.get("ENV_VARS_FILE", DEFAULT_ENV_VARS_FILE))
    try:
        with target.open(encoding="utf-8") as handle:
            lines = handle.read(8193).splitlines()[:200]
    except (OSError, UnicodeError):
        return None
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, _, value = text.partition("=")
        key = key.strip()
        if key not in ENV_VARS_FILE_KEYS or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ[key] = value
    return str(target)


_ENV_VARS_LOADED = load_env_vars()


def read_clock_claims(path=None):
    """`(claims, error)` from the operator's claims file; never invents a server."""
    target = Path(path or os.environ.get("XM_BTC_CLOCK_FILE", DEFAULT_CLOCK_CLAIMS_PATH))
    try:
        with target.open(encoding="utf-8") as handle:
            raw = handle.read(4097)
        if len(raw) > 4096:
            return {}, f"{target}: claims file is too large"
        data = json.loads(raw)
    except FileNotFoundError:
        return {}, (f"no clock claims at {target}: state the connected server once with "
                    "tools/xm_btc_probe.py --write-clock (the offset evidence alone does "
                    "not identify this terminal)")
    except (OSError, ValueError, UnicodeError) as exc:
        return {}, f"{target}: unreadable clock claims ({exc})"
    if not isinstance(data, dict):
        return {}, f"{target}: clock claims must be a JSON object"
    claims = {key: str(data[key]) for key in CLOCK_CLAIM_KEYS
              if isinstance(data.get(key), str) and data[key].strip()}
    if "server" not in claims:
        return {}, f"{target}: clock claims do not name a server"
    return claims, None


def _clock_evidence():
    """(module, path) for the evidence builder, or (None, reason).

    The builder is imported lazily and never hard-required: the labelled
    broker-clock preview must keep working on a host whose checkout predates
    the tool or whose interpreters cannot see `tools/` as a package.
    """
    root = str(Path(__file__).resolve().parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from tools import xm_clock_evidence  # noqa: PLC0415 — optional on purpose
        return xm_clock_evidence, None
    except Exception:                                       # noqa: BLE001
        return None, "clock-evidence module unavailable in this deployment"


def read_btc_history_utc(tf, path=None, now=None, *, evidence_path=None,
                         server=None, account_footprint=None, observed_from=None,
                         convert=True, claims_path=None):
    """Staged BTCUSD candles with a proven UTC basis, or a fail-closed refusal.

    Same snapshot and same validation as `read_btc_history()`. On top of that:

    * the offset comes only from recorded observations (never a default, never
      inferred from candles or from the Gold collector in this process);
    * `freshness` judges the newest candle in UTC — stale, future-dated or
      off-grid candles are reported, and `utc_ready` is False;
    * with `convert`, each bar also carries `utc_time` from
      `tools/xm_btc_clock.convert_history()`, which raises rather than trim.

    `utc_ready` is the single flag a caller should gate on. It is False when
    the evidence is missing/refused, the snapshot is unavailable, or the
    newest candle fails the freshness check. Everything the caller needs to
    explain *why* is in `error` / `reasons`.
    """
    now = time.time() if now is None else float(now)
    result = read_btc_history(tf, path=path, now=now)
    result.update(_utc_addendum(
        tf, result, now, evidence_path=evidence_path, server=server,
        account_footprint=account_footprint, observed_from=observed_from,
        convert=convert, claims_path=claims_path))
    return result


def read_gold_history_utc(tf, path=None, now=None, *, evidence_path=None,
                          server=None, account_footprint=None, observed_from=None,
                          convert=True, claims_path=None):
    """Staged GOLD candles with a proven UTC basis, or a fail-closed refusal.

    Same snapshot, same evidence, same broker clock as the BTCUSD feed — the
    clock belongs to the terminal, not to one symbol — so GOLD inherits the
    exact same fail-closed contract: missing/stale/unproven evidence, a
    claim/terminal mismatch, or a failed freshness check all refuse.
    """
    now = time.time() if now is None else float(now)
    result = read_gold_history(tf, path=path, now=now)
    result.update(_utc_addendum(
        tf, result, now, evidence_path=evidence_path, server=server,
        account_footprint=account_footprint, observed_from=observed_from,
        convert=convert, claims_path=claims_path))
    return result


def _utc_addendum(tf, result, now, *, evidence_path=None, server=None,
                  account_footprint=None, observed_from=None,
                  convert=True, claims_path=None):
    """Shared UTC-evidence half of the staged readers (BTC and GOLD alike)."""
    result = dict(result)
    addendum = {"time_basis_label": result.get("time_basis"), "utc_ready": False,
                "utc_error": None, "freshness": None, "utc_time_basis": None,
                "clock": None, "convert_error": None}
    if server is None:
        claims, claims_error = read_clock_claims(claims_path)
        addendum["clock_claims"] = claims or None
        if claims_error:
            addendum["utc_error"] = claims_error
            return addendum
        server = claims.get("server")
        account_footprint = account_footprint or claims.get("account_footprint")
        if observed_from is None and claims.get("observed_from"):
            try:
                observed_from = datetime.strptime(
                    claims["observed_from"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            except ValueError:
                addendum["utc_error"] = ("clock claims have an unreadable observed_from; "
                                         "rewrite them with tools/xm_btc_probe.py --write-clock")
                return addendum
    module, why = _clock_evidence()
    if module is None:
        addendum["utc_error"] = why
        return addendum
    try:
        evidence = module._load(str(evidence_path or DEFAULT_CLOCK_EVIDENCE))
        built = module.build_intervals(
            evidence,
            now=datetime.fromtimestamp(now, timezone.utc),
            server=server, account_footprint=account_footprint,
            observed_from=(datetime.fromtimestamp(observed_from, timezone.utc)
                           if isinstance(observed_from, (int, float)) else observed_from),
            require_server=True)
    except Exception as exc:                                # noqa: BLE001 — fail closed
        addendum["utc_error"] = f"broker-clock evidence refused: {exc}"
        return addendum
    addendum["clock"] = {
        "current_offset_seconds": built["current_offset_seconds"],
        "current_offset_label": built["current_offset_label"],
        "proven": built["proven"],
        "uncovered_bands_utc": built["uncovered_bands_utc"],
        "stated_rule": built["stated_rule"],
        "last_rule_transition_utc": built["last_rule_transition_utc"],
        "anchor": built["anchor"],
        "provenance": evidence.get("provenance") or {},
    }
    if not result.get("available"):
        addendum["utc_error"] = result.get("error") or "candles unavailable"
        return addendum
    # The offsets are evidence from another repo's collector; the only thing
    # tying them to THIS terminal is the stated claim. Check it against what the
    # publisher stamped, and refuse on a mismatch instead of converting anyway.
    claim = (addendum.get("clock_claims") or {}).get("server")
    location = result.get("location") or {}
    reported = location.get("server")
    if claim and reported and claim.casefold() != reported.casefold():
        addendum["utc_error"] = (
            f"claim/terminal mismatch: the clock claims '{claim}' but this terminal "
            f"reports '{reported}' — re-run tools/xm_btc_probe.py --write-clock with "
            "the server MT5 actually shows")
        addendum["clock_mismatch"] = {"claimed": claim, "reported": reported}
        return addendum
    if claim and not reported:
        addendum["clock_location_unstamped"] = True
    freshness = module.candle_freshness(
        result["bars"], timeframe=tf, now=datetime.fromtimestamp(now, timezone.utc),
        offset_seconds=built["current_offset_seconds"])
    addendum["freshness"] = freshness
    addendum["utc_time_basis"] = (
        f"UTC — broker clock {built['current_offset_label']} removed, from recorded "
        f"evidence {evidence.get('provenance', {}).get('ref') or 'in-repo'} "
        f"(switch instant bounded, not observed)")
    if not freshness["ok"]:
        addendum["utc_error"] = "newest candle failed the UTC freshness check: " + \
            "; ".join(freshness["reasons"])
        return addendum
    if convert:
        try:
            from tools.xm_btc_clock import ClockError, convert_history  # noqa: PLC0415
            intervals = module.extend_newest_interval(
                built["intervals"], now=datetime.fromtimestamp(now, timezone.utc),
                timeframe=tf, offset_seconds=built["current_offset_seconds"])
            view = result
            try:
                converted = convert_history(view, intervals, now=now)
            except ClockError as exc:
                # A long series (1h/4h/1d) can start before the first recorded
                # observation. Trimming is explicit and reported — never silent.
                if "coverage" not in str(exc) and "boundary" not in str(exc):
                    raise
                trimmed = module.trim_to_intervals(
                    result["bars"], intervals, timeframe=tf)
                view = {**result, "bars": trimmed["bars"]}
                converted = convert_history(view, intervals, now=now)
                addendum["trimmed"] = {key: trimmed[key] for key in
                                   ("kept", "dropped", "older", "interior", "gaps",
                                    "proven_from_utc", "proven_to_utc", "note")}
        except Exception as exc:                            # noqa: BLE001 — includes ClockError
            addendum["convert_error"] = str(exc)
            addendum["utc_error"] = f"UTC conversion refused: {exc}"
            return addendum
        if "trimmed" in addendum:
            result["bars"] = list(view["bars"])
        for bar, utc_bar in zip(result["bars"], converted["bars"]):
            bar["utc_time"] = utc_bar["time"]
            bar["utc_epoch"] = utc_bar["utc_epoch"]
        addendum["volume_basis"] = converted["volume_basis"]
    # Hand the (possibly trimmed) converted series back to the caller.
    addendum["bars"] = result["bars"]
    addendum["utc_ready"] = True
    return addendum
