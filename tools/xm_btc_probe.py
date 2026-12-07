#!/usr/bin/env python3
"""Read-only host check: are the XM BTCUSD candles *current* and on a known clock?

Run on `scalping` (the box that has the Wine MT5 terminal and its snapshots):

    mt5env/bin/python tools/xm_btc_probe.py --now --convert
    mt5env/bin/python tools/xm_btc_probe.py --now --convert --server "XMGlobal-MT5 17"
    mt5env/bin/python tools/xm_btc_probe.py --now --server "XMGlobal-MT5 17" --json /tmp/xm-probe.json
    # one-time: record the claims this terminal must be judged against
    mt5env/bin/python tools/xm_btc_probe.py --write-clock --from-snapshot

`--observed-from` narrows the convertible window to what this host can vouch
for, and it is easy to set it to "today" — which strands the daily frame,
because a 1D candle counts only once it falls entirely inside the window. So
`--write-clock` now defaults it to the oldest candle in the snapshot, refuses a
value in the future or one that leaves less than three days of history, and
warns whenever the claim disagrees with the snapshot it just read.

`--write-clock --from-snapshot` takes the server name from the publisher's own
stamp (`location.server`, read from MT5's `account_info().server`), so the claim
cannot disagree with the terminal. Typing the name by hand is still allowed, but
a claim that disagrees with the reported server is **refused** rather than
recorded, and a green probe now reports the comparison explicitly. `hostname`
(SCALPING) is *not* the server name: the server is a broker-side property like
"XMGlobal-MT5 17", not the Linux host.

It reads **only** the two private snapshots the publishers already write
(`/var/lib/scalper-mt5/xm-btc-history.json` and `xm-quotes.json`) through the
same fail-closed reader the dashboard uses (`xm_quotes`). It never opens MT5,
never starts or stops a service, never sends a request to a broker or the
network, and never writes engine state — `--json` is opt-in and belongs outside
the repository (the box's autosync treats a dirty tracked file as a deploy
freeze).

What it answers, one line per timeframe:

* **freshness** — the newest candle's UTC age once the stated offset is
  removed: closed and current, still forming, delayed, or impossible (future).
  Publisher freshness alone says nothing about the candle tape; this checks the
  tape.
* **clock** — the bounded offset intervals built by `tools/xm_clock_evidence.py`
  from observed quote-log runs, clipped to this host's own observations. With
  `--convert` it runs `tools/xm_btc_clock.convert_history()` and prints the
  first/last UTC label, which is the same conversion the staged view now shows.

Exit codes: 0 = every requested timeframe passed, 1 = a check failed, 2 = the
snapshot or the evidence is missing/unusable (nothing was guessed).

Nothing here is a signal, a consensus input or a trading decision, and no
number it prints belongs in a strategy or in `STATUS.md`'s performance claims.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import xm_quotes  # noqa: E402 — the dashboard's own reader
from tools import mt5_location as _location_lib  # noqa: E402
from tools import xm_btc_clock  # noqa: E402
from tools import xm_clock_evidence as evidence_lib  # noqa: E402

DEFAULT_EVIDENCE = ROOT / "docs" / "xm_clock_evidence_2026-12-06.json"
FRAMES = ("5m", "15m", "1h", "4h", "1d")
GOLD_FRAMES = ("1m", "5m", "15m", "1h", "1d")
ALL_FRAMES = tuple(dict.fromkeys(GOLD_FRAMES + FRAMES))


def _history_reader(symbol):
    return xm_quotes.read_gold_history if symbol == "GOLD" else xm_quotes.read_btc_history


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# How much of the daily frame a claim may strand before it is worth refusing.
# `observed_from` narrows the convertible window, and a daily bar only counts
# once it is *entirely* inside it — so a value only a day or two old leaves
# fewer than the two daily candles the frame needs, and the page silently
# withholds 1D (it is exactly the 2026-12-07 box incident).
MIN_OBSERVED_FROM_AGE = 3 * 86400


def _oldest_candle_utc(symbol, frames, *, history_file, now_ts, evidence_path=None,
                       rule=evidence_lib.STATED_RULE):
    """`(oldest_utc, why_not)` — the earliest candle the snapshot really holds.

    The bars carry the broker's clock, so removing the recorded offset gives
    the UTC instant. Returns `(None, reason)` rather than guessing when the
    snapshot, the clock evidence or the claim is unusable: the caller then has
    to ask for an explicit date instead of inventing one.
    """
    try:
        evidence = evidence_lib._load(str(evidence_path or DEFAULT_EVIDENCE))
        plate = evidence_lib.current_plate(
            evidence, datetime.fromtimestamp(float(now_ts), timezone.utc), rule=rule)
        offset = int(plate["offset_seconds"])
    except Exception as exc:                                 # noqa: BLE001
        return None, f"the broker clock cannot be established ({exc})"
    oldest = None
    for tf in frames:
        try:
            snapshot = _history_reader(symbol)(tf, path=history_file, now=now_ts)
        except Exception:                                    # noqa: BLE001
            continue
        bars = snapshot.get("bars") or []
        if not bars:
            continue
        try:
            stamp = datetime.fromtimestamp(int(bars[0]["server_time"]) - offset,
                                           timezone.utc)
        except (OSError, ValueError, OverflowError):
            continue
        # The OLDEST bar across every frame — not the first frame's. The 5m
        # series only reaches back a day; taking it would silently narrow the
        # window to 25 hours and strand the daily frame all over again.
        if oldest is None or stamp < oldest:
            oldest = stamp
    if oldest is None:
        return None, "the snapshot carries no candles for the frames this probe reads"
    return oldest, None


def _resolve_observed_from(requested, oldest, *, now):
    """`(value, warnings, refusal)` for `--observed-from`.

    The old code wrote whatever it was given, so the documented example
    (`--observed-from 2026-12-06T16:00:00Z`, i.e. "today") became a claim that
    the host had seen no candle before today. That is provably false — the
    snapshot in hand holds older bars — and it strands the daily frame, because
    a 1d bar counts only when it falls entirely inside the narrowed window.
    """
    warnings, refusal = [], None
    value = oldest if requested is None else evidence_lib.utc_now(requested)
    if requested is None:
        if oldest is None:
            return None, warnings, ("--write-clock cannot infer --observed-from: no "
                                    "snapshot candle is readable. Pass an explicit UTC "
                                    "date, or omit the key entirely.")
        warnings.append(
            f"observed_from defaulted to the oldest candle in the snapshot "
            f"({_stamp(value)}) — the host has candles at least this old, so this is "
            "the widest provable window. Pass --observed-from explicitly to narrow it.")
    if value > now:
        # Checked FIRST: a future date also fails the age test below, and
        # reporting "less than 3 days of history" for a future claim would send
        # the operator looking in the wrong place.
        return value, warnings, (
            f"REFUSED: --observed-from {_stamp(value)} is in the future "
            f"(now is {_stamp(now)}); the claim would be false.")
    if oldest is not None and value < oldest:
        warnings.append(
            f"observed_from {_stamp(value)} is OLDER than the oldest candle in the "
            f"snapshot ({_stamp(oldest)}) — harmless, but it claims more than this "
            "terminal has actually read.")
    elif oldest is not None and value > oldest:
        warnings.append(
            f"observed_from {_stamp(value)} is NEWER than the oldest candle in the "
            f"snapshot ({_stamp(oldest)}) — the claim is provably false and it "
            "discards convertible history.")
    if value is not None and (now - value).total_seconds() < MIN_OBSERVED_FROM_AGE:
        refusal = (
            f"REFUSED: --observed-from {_stamp(value)} leaves less than "
            f"{MIN_OBSERVED_FROM_AGE // 86400} days of provable history. A daily candle "
            "counts only once it falls entirely inside that window, so the 1D frame "
            "needs at least two whole days and would be withheld (fail closed) on "
            "/gold and /btc. Omit --observed-from to keep the widest window, or pass "
            "an earlier UTC date.")
    return value, warnings, refusal


def _convert_frame(snapshot, bars, base_intervals, *, tf, now, offset,
                   evidence=evidence_lib, converter=xm_btc_clock):
    """Convert one frame to UTC exactly as the dashboard does, or refuse.

    (1) cover the bar forming right now, (2) trim a long 4h/1d series to the
    proven window and count what was dropped. Converting with the raw intervals
    refused EVERY timeframe at the right edge.

    A refusal is a RESULT, not a crash: the trim raises its own `EvidenceError`,
    which once escaped a handler that only caught `ClockError`, so one
    unconvertible frame killed the whole report with a traceback. Both classes
    are caught here. `evidence` and `converter` are parameters so this contract
    can be tested directly rather than by patching module globals.
    """
    trimmed = None
    try:
        intervals = evidence.extend_newest_interval(
            base_intervals, now=now, timeframe=tf, offset_seconds=offset)
        try:
            converted = converter.convert_history(snapshot, intervals, now=now.timestamp())
        except converter.ClockError as exc:
            if "coverage" not in str(exc) and "boundary" not in str(exc):
                raise
            trimmed = evidence.trim_to_intervals(bars, intervals, timeframe=tf)
            converted = converter.convert_history(
                {**snapshot, "bars": trimmed["bars"]}, intervals, now=now.timestamp())
    except (converter.ClockError, evidence.EvidenceError) as exc:
        return {"ok": False, "error": str(exc)}
    first, last = converted["bars"][0], converted["bars"][-1]
    result = {"ok": True, "first_utc": first["time"], "last_utc": last["time"],
              "oldest_age_hours": round((now.timestamp() - first["utc_epoch"]) / 3600, 1)}
    if trimmed is not None:
        result.update(kept=trimmed["kept"], dropped=trimmed["dropped"],
                      older=trimmed.get("older"), interior=trimmed.get("interior"),
                      gaps=trimmed.get("gaps") or [],
                      proven_from_utc=trimmed["proven_from_utc"],
                      proven_to_utc=trimmed["proven_to_utc"])
    return result


def probe(frames=FRAMES, *, now, evidence_path=DEFAULT_EVIDENCE, server=None,
          account_footprint=None, observed_from=None, convert=False,
          history_path=None, quotes_path=None, claims_path=None,
          rule=evidence_lib.STATED_RULE, symbol="BTCUSD") -> dict:
    """Build the report. Every failure is reported, never repaired."""
    reader = _history_reader(symbol)
    report = {"generated_at_utc": _stamp(now), "source": "XM MT5",
              "symbol": symbol, "frames": {},
              "problems": [], "note": ("read-only snapshot probe; not a signal, not a "
                                       "strategy input, and publisher freshness is not "
                                       "proof that candles are current")}
    claims, claims_error = xm_quotes.read_clock_claims(claims_path)
    if claims_error and server is None:
        report["claims"] = {"ok": False, "error": claims_error}
        report["problems"].append(claims_error)
    elif claims:
        report["claims"] = {"ok": True, **claims}
    server = server or claims.get("server")
    account_footprint = account_footprint or claims.get("account_footprint")
    report["server_stated"] = server
    try:
        evidence = evidence_lib._load(str(evidence_path))
        built = evidence_lib.build_intervals(
            evidence, now=now, server=server, account_footprint=account_footprint,
            observed_from=observed_from, require_server=bool(server), rule=rule)
    except (evidence_lib.EvidenceError, OSError, ValueError) as exc:
        report["clock"] = {"ok": False, "error": str(exc)}
        report["problems"].append(f"clock evidence: {exc}")
        built = None
    else:
        report["clock"] = {
            "ok": True,
            "current_offset_seconds": built["current_offset_seconds"],
            "current_offset_label": built["current_offset_label"],
            "proven": built["proven"],
            "uncovered_bands_utc": built["uncovered_bands_utc"],
            "stated_rule": built["stated_rule"],
            "last_rule_transition_utc": built["last_rule_transition_utc"],
            "provenance": evidence.get("provenance") or {},
        }

    # Identity: compare the stated claim with what the snapshot's publisher
    # stamped. A name that disagrees is reported as a problem — a green
    # freshness row must never be read as "this is the server I claimed".
    stated = (claims or {}).get("server") or (server if server and claims else None)
    reported, unavailable = {}, []
    for tf in frames:
        snapshot = reader(tf, path=history_path, now=now.timestamp())
        if snapshot.get("location"):
            reported = snapshot["location"]
            break
        if not snapshot.get("available"):
            unavailable.append(snapshot.get("error") or "XM candle snapshot unavailable")
    # A dead publisher is not an identity finding. If nothing could be read, the
    # snapshot is stale/missing and "no location" says nothing about which
    # server is connected — reporting that as MISMATCH sent the operator to
    # restart a process that had simply been stopped.
    if unavailable and not reported and stated:
        report["identity"] = {
            "ok": False, "status": "UNKNOWN", "stated": stated,
            "reported": None, "path": None,
            "reason": (f"cannot be checked — {unavailable[0]}. The snapshot cannot be read, "
                       "so the connected server is unknown; this is NOT a mismatch and not "
                       "a claim about the publisher's code. Start tools/mt5_xm_btc_history.py "
                       "and re-run."),
            "publisher_down": True}
        report["problems"].append(f"identity: UNKNOWN — {unavailable[0]}")
    elif stated and reported:
        ok, why = _location_lib.compare({"server": stated}, reported)
        report["identity"] = {"ok": ok, "stated": stated,
                              "reported": reported.get("server") or None,
                              "path": reported.get("path") or None,
                              "reason": why}
        if not ok:
            report["problems"].append(f"identity: {why}")
    elif reported:
        report["identity"] = {"ok": False, "stated": None,
                              "reported": reported.get("server") or None,
                              "path": reported.get("path") or None,
                              "reason": "no claim recorded — run --write-clock --from-snapshot"}
    elif stated:
        report["identity"] = {"ok": False, "stated": stated, "reported": None, "path": None,
                              "reason": ("the snapshot carries no server location — restart "
                                         "the publishers from the current checkout")}

    for tf in frames:
        # Judge the publisher age against the SAME instant as the candles, so a
        # replayed report is honest instead of silently using the host clock.
        snapshot = reader(tf, path=history_path, now=now.timestamp())
        row = {"available": bool(snapshot.get("available")),
               "error": snapshot.get("error"),
               "publisher_age_seconds": snapshot.get("publisher_age_seconds"),
               # True when the file has no stamp key at all (pre-stamp publisher).
               "stale_publisher_code": snapshot.get("stale_publisher_code")}
        if not snapshot.get("available"):
            row["ok"] = False
            row["reasons"] = [snapshot.get("error") or "candles unavailable"]
            report["frames"][tf] = row
            report["problems"].append(f"{tf}: {row['reasons'][0]}")
            continue
        bars = snapshot["bars"]
        row["newest_broker_label"] = bars[-1].get("broker_time")
        row["oldest_broker_label"] = bars[0].get("broker_time")
        row["candles"] = len(bars)
        if built is None:
            row["ok"] = False
            row["reasons"] = ["no clock intervals — freshness cannot be judged"]
        else:
            offset = built["current_offset_seconds"]
            check = evidence_lib.candle_freshness(
                bars, timeframe=tf, now=now, offset_seconds=offset)
            row.update({"ok": check["ok"], "reasons": check["reasons"],
                        "newest_utc": check["newest_utc"],
                        "age_seconds": check["age_seconds"],
                        "newest_looks_forming": check["newest_looks_forming"]})
            if convert:
                row["convert"] = _convert_frame(
                    snapshot, bars, built["intervals"], tf=tf, now=now, offset=offset)
                if not row["convert"]["ok"]:
                    row["ok"] = False
                    row["reasons"] = [f"cannot convert to UTC: {row['convert']['error']}"]
                elif not row["ok"]:
                    row["convert"]["note"] = ("converted, but the newest candle failed "
                                              "the freshness check above")
        if not row["ok"]:
            report["problems"].append(f"{tf}: " + "; ".join(row.get("reasons") or
                                                           [(row.get("convert") or {}).get("error", "failed")]))
        report["frames"][tf] = row

    quotes = xm_quotes.read_snapshot(path=quotes_path, now=now.timestamp())
    report["quote_feed"] = {"connected": quotes.get("connected"),
                            "error": quotes.get("error"),
                            "btcusd": (quotes.get("quotes") or {}).get("BTCUSD")}
    report["ok"] = not report["problems"]
    return report


def _summary(report: dict) -> str:
    lines = [f"XM {report.get('symbol') or 'BTCUSD'} probe — {report['generated_at_utc']}"]
    clock = report.get("clock") or {}
    if clock.get("ok"):
        lines.append(f"clock: {clock['current_offset_label']} "
                     f"(rule {clock['stated_rule']}, last switch "
                     f"{clock['last_rule_transition_utc']}); "
                     f"converted coverage {len(clock['proven'])} interval(s)")
    else:
        lines.append(f"clock: REFUSED — {clock.get('error')}")
    for tf, row in report["frames"].items():
        if not row.get("available"):
            lines.append(f"  {tf:>3}: unavailable — {row.get('error')}")
            continue
        verdict = "OK" if row.get("ok") else "FAIL"
        detail = (f"newest broker {row['newest_broker_label']} → "
                  f"{row.get('newest_utc') or '?'} "
                  f"(age {int(row['age_seconds']) // 60} min)")
        if row.get("newest_looks_forming"):
            detail += " [still forming]"
        if "convert" in row:
            conv = row["convert"]
            if conv.get("ok"):
                detail += f" · converted {conv.get('first_utc')}..{conv.get('last_utc')}"
                if conv.get("dropped"):
                    older = conv.get("older")
                    interior = conv.get("interior") or 0
                    if older is None:      # an older report: say only what is known
                        detail += (f" ({conv['kept']} kept, {conv['dropped']} dropped "
                                   "outside the proven clock window)")
                    else:
                        detail += f" ({conv['kept']} kept, {conv['dropped']} dropped"
                        if older:
                            detail += f": {older} older"
                        if interior:
                            detail += f"{', ' if older else ': '}{interior} mid-series gap"
                        detail += ")"
                    for gap in conv.get("gaps") or []:
                        detail += (f"\n        ! {gap['bars']} {tf} bars missing between "
                                   f"{gap['from_utc']} and {gap['to_utc']} "
                                   f"({gap['hours']:g}h) — the series is not continuous there")
            else:
                detail += f" · convert REFUSED: {conv.get('error')}"
        lines.append(f"  {tf:>3}: {verdict} {detail}")
        for reason in row.get("reasons") or []:
            lines.append(f"        - {reason}")
    identity = report.get("identity") or {}
    if identity:
        mark = "MATCH" if identity.get("ok") else identity.get("status") or "MISMATCH"
        if identity.get("publisher_down"):
            mark = "UNKNOWN (publisher down)"
        lines.append(f"identity: {mark} — {identity.get('reason')}")
        if identity.get("reported"):
            lines.append(f"  terminal reports server '{identity['reported']}'"
                         + (f", path {identity['path']}" if identity.get("path") else ""))
    else:
        lines.append("identity: NOT CHECKED — no claim and no stamped location")
    if any(row.get("stale_publisher_code") for row in report["frames"].values()):
        lines.append("  the publisher writing this file predates the identity stamp "
                     "— restart tools/mt5_xm_btc_history.py from /root/scalper")
    quote = report.get("quote_feed") or {}
    lines.append(f"quote feed: connected={quote.get('connected')} "
                 f"BTCUSD={quote.get('btcusd')}")
    if report["problems"]:
        lines.append("PROBLEMS:")
        lines.extend(f"  - {item}" for item in report["problems"])
    lines.append("READ-ONLY: no order, no service change, no engine state, no network.")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gold", action="store_true",
                        help="probe the GOLD candle snapshot (1m/5m/15m/1h/1d) instead of BTCUSD")
    parser.add_argument("--tf", action="append", choices=ALL_FRAMES, default=None,
                        help="timeframe(s) to probe; default all frames for the chosen symbol")
    parser.add_argument("--now", nargs="?", const="default", default=None,
                        help="judge freshness against the host clock now, or against this "
                             "UTC instant (e.g. 2026-12-06T23:00:00Z)")
    parser.add_argument("--evidence", default=str(DEFAULT_EVIDENCE))
    parser.add_argument("--server", default=None,
                        help='the server this terminal is connected to, e.g. "XMGlobal-MT5 17"')
    parser.add_argument("--account-footprint", default=None,
                        help="sha256 of a non-secret host fingerprint (never the login)")
    parser.add_argument("--observed-from", default=None,
                        help="earliest candle UTC this host actually saw; with "
                             "--write-clock it defaults to the oldest candle in the "
                             "snapshot, and a value newer than 3 days is refused "
                             "because it strands the 1D frame")
    parser.add_argument("--rule", default=evidence_lib.STATED_RULE)
    parser.add_argument("--convert", action="store_true",
                        help="also run the broker-clock → UTC conversion and print its edges")
    parser.add_argument("--history-file", default=None,
                        help="override the candle snapshot path (default: the reader's; "
                             "XM_GOLD_HISTORY_FILE for --gold, XM_BTC_HISTORY_FILE otherwise)")
    parser.add_argument("--quotes-file", default=None,
                        help="override the quote snapshot path (default: the reader's)")
    parser.add_argument("--json", default=None, help="write the JSON report here (keep it out of the repo)")
    parser.add_argument("--write-clock", action="store_true",
                        help="record the server/observed-from in the private claims file and exit")
    parser.add_argument("--from-snapshot", action="store_true",
                        help="with --write-clock: take the server name from the publisher's "
                             "own terminal stamp instead of a typed value")
    parser.add_argument("--claims-file", default=None,
                        help="claims file to read or write (default: XM_BTC_CLOCK_FILE)")
    parser.add_argument("--account-fingerprint", default=None,
                        help="non-secret text to hash into the account footprint (never the login)")
    args = parser.parse_args(argv)
    now = evidence_lib.utc_now(None if args.now in (None, "default") else args.now)

    if args.write_clock:
        target = Path(args.claims_file or os.environ.get(
            "XM_BTC_CLOCK_FILE", xm_quotes.DEFAULT_CLOCK_CLAIMS_PATH))
        location = {}
        if args.from_snapshot:
            # The claim is only worth something if it matches the terminal, so
            # read the server the publishers stamped instead of believing a
            # typed string (a Linux hostname is not a broker server name).
            symbol = "GOLD" if args.gold else "BTCUSD"
            for tf in (GOLD_FRAMES if args.gold else FRAMES):
                snapshot = _history_reader(symbol)(
                    tf, path=args.history_file, now=now.timestamp())
                if snapshot.get("location"):
                    location = snapshot["location"]
                    break
            if not location.get("server"):
                print("REFUSED: the candle snapshot carries no server location — restart "
                      "tools/mt5_xm_btc_history.py from the current checkout, or state "
                      '--server "<exact server name>" after reading it off MT5.',
                      file=sys.stderr)
                return 2
            if args.server and args.server.strip().casefold() != location["server"].casefold():
                print(f"REFUSED: --server says '{args.server.strip()}' but this terminal "
                      f"reports '{location['server']}' — the terminal wins; re-run with "
                      "--from-snapshot and no --server, or correct the name.",
                      file=sys.stderr)
                return 2
        if not args.server and not location.get("server"):
            print('REFUSED: --write-clock needs --from-snapshot or '
                  '--server "<exact server name from MT5>"', file=sys.stderr)
            return 2
        claims = {"server": (location.get("server") or args.server.strip())}
        if location.get("path"):
            claims["path"] = location["path"]
        if location.get("company"):
            claims["company"] = location["company"]
        frames = GOLD_FRAMES if args.gold else FRAMES
        oldest, why_not = (None, None)
        if args.from_snapshot:
            oldest, why_not = _oldest_candle_utc(
                "GOLD" if args.gold else "BTCUSD", frames,
                history_file=args.history_file, now_ts=now.timestamp(),
                evidence_path=args.evidence, rule=args.rule)
            if why_not:
                print(f"note: {why_not}", file=sys.stderr)
        observed, warnings, refusal = _resolve_observed_from(
            args.observed_from, oldest, now=now)
        for warning in warnings:
            print(f"WARNING: {warning}", file=sys.stderr)
        if refusal:
            print(refusal, file=sys.stderr)
            print("Nothing was written; the previous claims file is unchanged.",
                  file=sys.stderr)
            return 2
        if observed is not None:
            claims["observed_from"] = _stamp(observed)
        if args.account_fingerprint:
            claims["account_footprint"] = hashlib.sha256(
                args.account_fingerprint.strip().encode()).hexdigest()
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(json.dumps(claims, indent=1) + "\n", encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, target)
        print(f"wrote {target} (mode 0600, no credential stored): {json.dumps(claims)}")
        print("The staged BTCUSD UTC view turns on once the publishers are running and "
              "this server name matches the connected terminal.")
        return 0

    report = probe(
        tuple(args.tf or (GOLD_FRAMES if args.gold else FRAMES)), now=now,
        symbol="GOLD" if args.gold else "BTCUSD",
        evidence_path=Path(args.evidence),
        server=args.server, account_footprint=args.account_footprint,
        observed_from=evidence_lib.utc_now(args.observed_from) if args.observed_from else None,
        convert=bool(args.convert), rule=args.rule,
        history_path=args.history_file, quotes_path=args.quotes_file,
        claims_path=args.claims_file)
    print(_summary(report))
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(f"\nJSON report: {args.json}")
    if report.get("clock", {}).get("ok") is False:
        return 2
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
