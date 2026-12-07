#!/usr/bin/env python3
"""Read-only host check: are the XM BTCUSD candles *current* and on a known clock?

Run on `scalping` (the box that has the Wine MT5 terminal and its snapshots):

    mt5env/bin/python tools/xm_btc_probe.py --now --convert
    mt5env/bin/python tools/xm_btc_probe.py --now --convert --server "XMGlobal-MT5 17"
    mt5env/bin/python tools/xm_btc_probe.py --now --server "XMGlobal-MT5 17" --json /tmp/xm-probe.json
    # one-time: record the claims this terminal must be judged against
    mt5env/bin/python tools/xm_btc_probe.py --write-clock --from-snapshot \
        --observed-from 2026-12-06T16:00:00Z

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


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def probe(frames=FRAMES, *, now, evidence_path=DEFAULT_EVIDENCE, server=None,
          account_footprint=None, observed_from=None, convert=False,
          history_path=None, quotes_path=None, claims_path=None,
          rule=evidence_lib.STATED_RULE) -> dict:
    """Build the report. Every failure is reported, never repaired."""
    report = {"generated_at_utc": _stamp(now), "source": "XM MT5",
              "symbol": "BTCUSD", "frames": {},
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
        snapshot = xm_quotes.read_btc_history(tf, path=history_path, now=now.timestamp())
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
        snapshot = xm_quotes.read_btc_history(tf, path=history_path, now=now.timestamp())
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
                # Same two steps the dashboard path uses, so the probe cannot
                # report a refusal the view would not make: (1) cover the bar
                # that is forming right now, (2) trim long 4h/1d series to the
                # proven window and count what was dropped. Converting with the
                # raw intervals refused EVERY timeframe at the right edge.
                try:
                    intervals = evidence_lib.extend_newest_interval(
                        built["intervals"], now=now, timeframe=tf,
                        offset_seconds=offset)
                    view = snapshot
                    trimmed = None
                    try:
                        converted = xm_btc_clock.convert_history(
                            view, intervals, now=now.timestamp())
                    except xm_btc_clock.ClockError as exc:
                        if "coverage" not in str(exc) and "boundary" not in str(exc):
                            raise
                        trimmed = evidence_lib.trim_to_intervals(
                            bars, intervals, timeframe=tf)
                        view = {**snapshot, "bars": trimmed["bars"]}
                        converted = xm_btc_clock.convert_history(
                            view, intervals, now=now.timestamp())
                except (xm_btc_clock.ClockError, evidence_lib.EvidenceError) as exc:
                    # A refusal is a result, not a crash. The trim raises its own
                    # EvidenceError, which used to escape this handler — the run
                    # died with a traceback and no report at all.
                    row["convert"] = {"ok": False, "error": str(exc)}
                    row["ok"] = False
                    row["reasons"] = [f"cannot convert to UTC: {exc}"]
                else:
                    first, last = converted["bars"][0], converted["bars"][-1]
                    row["convert"] = {"ok": True, "first_utc": first["time"],
                                      "last_utc": last["time"],
                                      "oldest_age_hours": round(
                                          (now.timestamp() - first["utc_epoch"]) / 3600, 1)}
                    if trimmed is not None:
                        row["convert"].update(
                            kept=trimmed["kept"], dropped=trimmed["dropped"],
                            older=trimmed.get("older"), interior=trimmed.get("interior"),
                            gaps=trimmed.get("gaps") or [],
                            proven_from_utc=trimmed["proven_from_utc"],
                            proven_to_utc=trimmed["proven_to_utc"])
                    if not row["ok"]:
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
    lines = [f"XM BTCUSD probe — {report['generated_at_utc']}"]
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
    parser.add_argument("--tf", action="append", choices=FRAMES, default=None,
                        help="timeframe(s) to probe; default all five")
    parser.add_argument("--now", nargs="?", const="default", default=None,
                        help="judge freshness against the host clock now, or against this "
                             "UTC instant (e.g. 2026-12-06T23:00:00Z)")
    parser.add_argument("--evidence", default=str(DEFAULT_EVIDENCE))
    parser.add_argument("--server", default=None,
                        help='the server this terminal is connected to, e.g. "XMGlobal-MT5 17"')
    parser.add_argument("--account-footprint", default=None,
                        help="sha256 of a non-secret host fingerprint (never the login)")
    parser.add_argument("--observed-from", default=None,
                        help="earliest candle UTC this host actually saw")
    parser.add_argument("--rule", default=evidence_lib.STATED_RULE)
    parser.add_argument("--convert", action="store_true",
                        help="also run the broker-clock → UTC conversion and print its edges")
    parser.add_argument("--history-file", default=None,
                        help="override the candle snapshot path (default: the reader's)")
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
            for tf in FRAMES:
                snapshot = xm_quotes.read_btc_history(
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
        if args.observed_from:
            claims["observed_from"] = evidence_lib.utc_now(args.observed_from).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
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
        tuple(args.tf or FRAMES), now=now,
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
