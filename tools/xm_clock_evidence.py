#!/usr/bin/env python3
"""Build and check the bounded XM broker-clock evidence that `tools/xm_btc_clock.py` needs.

`xm_btc_clock.convert_history()` deliberately refuses to guess an offset: the
caller must hand it non-overlapping `[server_start, server_end)` intervals with
a provenance label. This tool is that caller. It is **stdlib only, offline and
read-only** — it never opens a terminal, a socket or an engine file.

Two things are kept apart on purpose, because conflating them is how a wrong
offset gets baked into a chart:

1. **Recording evidence.** `record` reduces a folder of the *other* Gold
   repository's published quote logs (`shashidaren/gold-trading-bot`,
   `xm_data/quotes-YYYY-MM-DD.csv`, columns `ts_utc`, `srv_offset_s`, `flags`)
   to the runs of observations it actually made, and the switch points between
   them. Only rows with a non-empty `srv_offset_s` and none of `STALE` /
   `NOOFFSET` / `NOQUOTE` / `BADQUOTE` are used; everything else is counted as
   omitted but still bounds the runs.

2. **Building intervals.** `intervals` turns that evidence, plus an explicitly
   stated hypothesis about the server's zone rule, into the bounded intervals
   the converter accepts. Each run is clipped to whole 15-minute broker-clock
   bars *inside* its own observations, so a candle that might still have
   carried the previous offset is never converted. A candle in the unobserved
   band between two runs fails closed.

What the evidence can and cannot say
------------------------------------
* The log observed `srv_offset_s` switching +03:00 → +02:00 somewhere in an
  unobserved band of about three days (Friday 20:59:30 UTC → Sunday 22:00:30
  UTC, 2026-10-23/25). It cannot name the instant inside that band, and it is
  **not** this BTC terminal: account, server name and terminal build are
  unverified on both hosts. It is evidence, not proof.
* XM's London session closes at 23:59 server clock. The Gold `/gold` feed in
  this repo printed its Friday close at `2026-11-27 22:00` broker clock — that
  is 23:59 on the +03:00 plate and 21:59 on the +02:00 plate, so it agrees with
  the winter plate the log had already switched to, and it is recorded here as
  an anchor, never as a second source of offsets.
* The log covers 2026-10-13 → 2026-12-06 only. Earlier years, and every switch
  before 2026-10, are unknown; no historical DST is inferred from the zone rule
  alone. Any candle outside a run stays unconvertible by design.

    python3 tools/xm_clock_evidence.py record --csv-dir <dir> --out <evidence.json>
    python3 tools/xm_clock_evidence.py explain   --evidence <evidence.json> --now 2026-12-06T23:00:00Z
    python3 tools/xm_clock_evidence.py intervals --evidence <evidence.json> --now 2026-12-06T23:00:00Z \\
        --server "XMGlobal-MT5 17" --account-footprint <sha256>
    python3 tools/xm_clock_evidence.py --self-test
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

EXCLUDED_FLAGS = ("STALE", "NOOFFSET", "NOQUOTE", "BADQUOTE")
QUANTUM = 900                      # every real zone offset and every broker bar is 15-min aligned
PLATES = (7200, 10800)             # XM's two server-clock plates: +02:00 winter, +03:00 summer
STATED_RULE = "Europe/Athens"      # EET/EEST: XM's server clock follows this rule
FRIDAY_SERVER_CLOSE = (23, 59)     # London close, server clock (observed as 22:00 on +02:00 winter)
MAX_EVIDENCE_AGE = timedelta(days=14)


class EvidenceError(ValueError):
    """The evidence cannot support a bounded, unambiguous interval."""


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def utc_now(text: str | None = None) -> datetime:
    """Parse `YYYY-MM-DDTHH:MM:SSZ` / `YYYY-MM-DD HH:MM[:SS]` as UTC."""
    if text is None:
        return datetime.now(timezone.utc)
    cleaned = str(text).strip().replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise EvidenceError(f"not a UTC timestamp: {text!r}")


def _iso(stamp: datetime) -> str:
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(stamp: datetime) -> int:
    return int(stamp.timestamp())


def _quantum_down(epoch: int) -> int:
    return epoch // QUANTUM * QUANTUM


def _quantum_up(epoch: int) -> int:
    return _quantum_down(epoch + QUANTUM - 1)


def _label(seconds: int) -> str:
    sign = "+" if seconds >= 0 else "-"
    return f"{sign}{abs(seconds) // 3600:02d}:{abs(seconds) % 3600 // 60:02d}"


def last_transition(now: datetime, rule: str = STATED_RULE) -> datetime | None:
    """The most recent UTC instant the stated zone rule changed offset.

    Uses the host tz database (stdlib `zoneinfo`), which is a *hypothesis about
    the server*, not an observation of it: the caller states the rule and this
    only says when that rule would have switched, so that evidence recorded
    before a switch can be refused. Returns `None` when the zone or its future
    transitions are unavailable — then no guard is possible and the caller must
    say so.
    """
    try:
        from zoneinfo import ZoneInfo
    except ImportError:                                   # pragma: no cover — Py3.9+
        return None
    try:
        zone = ZoneInfo(rule)
        probe = now.astimezone(zone)
        if probe.utcoffset() is None:
            return None
    except Exception:                                     # noqa: BLE001 — no tz database
        return None
    def offset(stamp: datetime) -> timedelta | None:
        return stamp.astimezone(zone).utcoffset()
    step = timedelta(hours=6)
    later = now
    earlier = now - step
    for _ in range(4 * 400):                              # bounded: 400 days of 6 h steps
        if offset(earlier) != offset(later):
            # Refine inside the 6 h window at 1-minute resolution.
            low, high = earlier, later
            while high - low > timedelta(minutes=1):
                middle = low + (high - low) / 2
                if offset(middle) == offset(low):
                    low = middle
                else:
                    high = middle
            return high.astimezone(timezone.utc).replace(second=0, microsecond=0)
        later, earlier = earlier, earlier - step
    return None


# --------------------------------------------------------------------------- #
# 1. recording evidence from the published quote logs
# --------------------------------------------------------------------------- #
def _read_rows(path: Path) -> tuple[list[dict], int]:
    """Valid `(ts, offset)` observations in one CSV, plus the row count."""
    out, total = [], 0
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not {"ts_utc", "srv_offset_s", "flags"} <= set(reader.fieldnames):
            raise EvidenceError(f"{path.name}: expected ts_utc, srv_offset_s and flags columns")
        for line, row in enumerate(reader, start=2):
            total += 1
            flags = {part.strip() for part in str(row.get("flags") or "").split(";") if part.strip()}
            if flags & set(EXCLUDED_FLAGS):
                continue
            raw_offset = str(row.get("srv_offset_s") or "").strip()
            if not raw_offset:
                continue
            try:
                offset = int(raw_offset)
            except ValueError:
                raise EvidenceError(f"{path.name}:{line}: srv_offset_s is not an integer") from None
            if offset % QUANTUM or abs(offset) > 14 * 3600:
                raise EvidenceError(f"{path.name}:{line}: offset {offset} is not a real zone offset")
            out.append({"ts": utc_now(row.get("ts_utc")), "offset": offset})
    return out, total


def record(paths, *, provenance: dict | None = None) -> dict:
    """Reduce quote CSVs to observed offset runs and the bands between them."""
    observations: list[dict] = []
    files: list[dict] = []
    for path in sorted((Path(p) for p in paths), key=lambda p: p.name):
        rows, total = _read_rows(path)
        observations.extend(rows)
        files.append({"name": path.name, "rows_total": total, "rows_used": len(rows)})
    if not observations:
        raise EvidenceError("no usable observations in the supplied files")
    observations.sort(key=lambda r: r["ts"])

    # A re-run writes a second copy of a day; identical stamps must agree.
    deduped: list[dict] = []
    for row in observations:
        if deduped and row["ts"] == deduped[-1]["ts"]:
            if row["offset"] != deduped[-1]["offset"]:
                raise EvidenceError(f"contradictory offsets at {_iso(row['ts'])}")
            continue
        deduped.append(row)

    runs: list[dict] = []
    for row in deduped:
        if runs and runs[-1]["offset_seconds"] == row["offset"]:
            runs[-1]["last_observation_utc"] = _iso(row["ts"])
            runs[-1]["observations"] += 1
        else:
            runs.append({"offset_seconds": row["offset"],
                         "first_observation_utc": _iso(row["ts"]),
                         "last_observation_utc": _iso(row["ts"]),
                         "observed_last_utc": _iso(row["ts"]),
                         "observations": 1})
    changes = []
    for left, right in zip(runs, runs[1:]):
        gap = utc_now(right["first_observation_utc"]) - utc_now(left["last_observation_utc"])
        changes.append({
            "from_offset_seconds": left["offset_seconds"],
            "to_offset_seconds": right["offset_seconds"],
            "last_observation_utc": left["last_observation_utc"],
            "first_observation_utc": right["first_observation_utc"],
            "gap_seconds": int(gap.total_seconds()),
            "gap_is_weekend": utc_now(left["last_observation_utc"]).weekday() >= 4
                              and gap > timedelta(hours=12),
        })
    return {
        "schema": 1,
        "kind": "xm-broker-clock-evidence",
        "provenance": provenance or {},
        "capture": {
            "generated_at_utc": _iso(datetime.now(timezone.utc)),
            "files": files,
            "first_observation_utc": _iso(deduped[0]["ts"]),
            "last_observation_utc": _iso(deduped[-1]["ts"]),
            "observations": len(deduped),
        },
        "runs": runs,
        "changes": changes,
        "note": ("Observed offsets and the runs they were observed in. A change is "
                 "bounded by the last observation before it and the first after it; "
                 "the instant inside that band is NOT observed. Server/account "
                 "identity is not established by this file — verify it on the host "
                 "before converting anything."),
    }


# --------------------------------------------------------------------------- #
# 2. building intervals for the converter
# --------------------------------------------------------------------------- #
def weekly_close_anchor(evidence: dict) -> dict | None:
    """The one server-clock instant this repo observed directly, as an anchor."""
    if not any(change.get("gap_is_weekend") for change in evidence.get("changes") or []):
        return None
    return {
        "server_clock_close": "2026-11-27T22:00:00",
        "server_offset_seconds": 7200,
        "why": ("Gold /gold MT5 feed: the Friday close printed at 22:00 broker clock "
                "(STATUS.md, 2026-12-01). 22:00 + 02:00 = 23:59 server-clock London "
                "close, in the winter plate the quote log had already switched to. "
                "Consistent, not proof: the switch instant stays bounded."),
    }


def current_plate(evidence: dict, now: datetime, *, rule: str = STATED_RULE) -> dict:
    """The plate in force at `now`, and the proof that it is still in force."""
    runs = evidence.get("runs")
    if not isinstance(runs, list) or not runs:
        raise EvidenceError("evidence has no observation runs; re-record it")
    for run in runs:
        if int(run.get("offset_seconds", 0)) not in PLATES:
            raise EvidenceError(f"unexpected server offset {run.get('offset_seconds')} — not an XM plate")
    last = runs[-1]
    observed_to = utc_now(last["last_observation_utc"])
    if observed_to > now:
        raise EvidenceError(f"evidence is from the future ({_iso(observed_to)} > {_iso(now)})")
    if now - observed_to > MAX_EVIDENCE_AGE:
        raise EvidenceError(
            f"the newest observation is {now - observed_to} old; the plate cannot be "
            "assumed to still hold — re-record the evidence")
    switch = last_transition(now, rule)
    if switch is not None and observed_to < switch:
        raise EvidenceError(
            f"the stated rule ({rule}) changed offset at {_iso(switch)} and the evidence "
            f"was last observed at {_iso(observed_to)}, before it — the current plate is "
            "unproven; re-record the evidence")
    return {
        "offset_seconds": int(last["offset_seconds"]),
        "observed_from_utc": utc_now(last["first_observation_utc"]),
        "observed_to_utc": observed_to,
        "stated_rule": rule,
        "last_rule_transition_utc": switch,
        "switch_lower_utc": utc_now(runs[-2]["last_observation_utc"]) if len(runs) > 1 else None,
    }


def build_intervals(evidence: dict, *, now: datetime, observed_from: datetime | None = None,
                    server: str | None = None, account_footprint: str | None = None,
                    require_server: bool = True, rule: str = STATED_RULE) -> dict:
    """`validate_intervals`-shaped intervals plus the honesty fields around them.

    One interval per observed run. A run's interval starts at the first whole
    15-minute broker-clock bar after its first observation and ends at the last
    whole bar at or before its last observation (the newest run ends at `now`).
    Nothing in a band between runs is covered, so a candle there raises
    `ClockError` instead of being silently assigned the wrong offset.
    """
    if require_server and not (server and str(server).strip()):
        raise EvidenceError(
            "the server name must be stated: these offsets are the other repository's "
            "Gold collector, and this terminal's server/account is unverified")
    plate = current_plate(evidence, now, rule=rule)
    if observed_from is not None and observed_from.tzinfo is None:
        observed_from = observed_from.replace(tzinfo=timezone.utc)
    intervals, skipped = [], []
    for index, run in enumerate(evidence["runs"]):
        offset = int(run["offset_seconds"])
        # `server_time` epochs are a UTC-epoch encoding of the broker clock
        # label, so a bound expressed in UTC observation time converts to a
        # server-epoch bound by adding the offset.
        low = _epoch(utc_now(run["first_observation_utc"])) + offset
        if index == len(evidence["runs"]) - 1:
            high = _epoch(now) + offset
        else:
            high = _epoch(utc_now(run["last_observation_utc"])) + offset
        if observed_from is not None:
            low = max(low, _epoch(observed_from) + offset)
        start, end = _quantum_up(low), _quantum_down(high)
        if end - start < QUANTUM:
            skipped.append({"offset_seconds": offset, "why": "no whole 15-minute bar inside "
                            f"{run['first_observation_utc']}..{run['last_observation_utc']}"})
            continue
        source = (f"observed {'; '.join(sorted({str(f['name']) for f in []})) or 'quote-log'} run "
                  f"{run['first_observation_utc']}..{run['last_observation_utc']}")
        if index < len(evidence["runs"]) - 1:
            source += " (clipped to its own observations — the switch instant is unobserved)"
        if server:
            source += f"; server claimed {str(server).strip()}"
        if account_footprint:
            source += f"; account footprint {str(account_footprint).strip()[:16]}"
        intervals.append({"server_start": start, "server_end": end,
                          "offset_seconds": offset, "source": source})
    if not intervals:
        raise EvidenceError("no interval fits inside the observed runs")
    bands = [{"between_utc": [left["last_observation_utc"], right["first_observation_utc"]],
              "why": "offset unobserved — candles here are refused"} for left, right in
             zip(evidence["runs"], evidence["runs"][1:])]
    newest = intervals[-1]
    return {
        "schema": 1,
        "intervals": intervals,
        "current_offset_seconds": plate["offset_seconds"],
        "current_offset_label": _label(plate["offset_seconds"]),
        "uncovered_bands_utc": bands,
        "skipped_runs": skipped,
        "proven": [{"offset_seconds": item["offset_seconds"],
                    "from_utc": _iso(datetime.fromtimestamp(item["server_start"] - item["offset_seconds"],
                                                            timezone.utc)),
                    "to_utc": _iso(datetime.fromtimestamp(item["server_end"] - item["offset_seconds"],
                                                          timezone.utc))}
                   for item in intervals],
        "safe_candle_start_utc": _iso(datetime.fromtimestamp(
            newest["server_start"] - newest["offset_seconds"], timezone.utc)),
        "anchor": weekly_close_anchor(evidence),
        "stated_rule": rule,
        "last_rule_transition_utc": _iso(plate["last_rule_transition_utc"])
                                    if plate["last_rule_transition_utc"] else None,
        "caveats": [
            "Offsets come from the other Gold repository's quote collector, not this terminal.",
            "A switch instant is bounded by observations, never observed; candles in the band fail closed.",
            "No coverage before the first observation: earlier years and switch instants are unknown.",
            "Publisher freshness is not proof that the candles themselves are current or closed.",
        ],
    }


def extend_newest_interval(intervals, *, now: datetime, timeframe: str,
                           offset_seconds: int) -> list[dict]:
    """Cover the live right edge: the bar that is forming right now.

    `build_intervals()` clips every run to whole bars at or before `now`, so the
    newest bar — which *starts* on that boundary and is still forming — falls
    outside `[start, end)` and `convert_history()` refuses it. For the live
    edge only, the final interval's end may grow to the next whole bar boundary
    of the requested timeframe: that admits the forming bar and nothing that
    ends after it. The interval's start, offset and provenance are untouched,
    and a stale snapshot still fails the freshness check — this does not make
    an old candle look current.
    """
    span = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}.get(timeframe)
    if span is None:
        raise EvidenceError(f"unsupported timeframe {timeframe!r}")
    if not isinstance(intervals, (list, tuple)) or not intervals:
        raise EvidenceError("no intervals to extend")
    out = [dict(item) for item in intervals]
    last = out[-1]
    if int(last["offset_seconds"]) != int(offset_seconds):
        raise EvidenceError("the newest interval does not use the current plate's offset")
    if last.get("live_edge"):
        raise EvidenceError("these intervals were already extended at the live edge")
    edge = _quantum_down(_epoch(now) + int(offset_seconds))
    if int(last["server_end"]) != edge:
        raise EvidenceError("the newest interval does not end at now — rebuild the intervals")
    # Coverage is quantised to 15 minutes, while the forming bar ends on the
    # timeframe's own boundary — and the edge can lag `now` by up to 15 minutes,
    # so aligning from the edge would refuse a bar that has already started.
    # Take the end of the bar that *contains* `now`: that admits the forming
    # bar and nothing after it.
    #
    # The alignment must happen ON THE BROKER CLOCK, because that is the clock
    # the bars and `server_end` live on. Flooring UTC and then adding the offset
    # back is only equivalent when the offset divides the span, which holds for
    # 5m/15m/1h but not for 4h or 1d: with +02:00 a 4h bar opening at broker
    # 04:00 ends at broker 08:00, while the old formula stopped at 06:00 and
    # refused the frame until the next bar opened — half of every day on 4h.
    offset = int(offset_seconds)
    broker_now = _epoch(now) + offset
    end = (broker_now - broker_now % span) + span
    if end <= int(last["server_end"]):
        raise EvidenceError("the newest interval already reaches the forming bar")
    last["server_end"] = end
    last["live_edge"] = True
    return out


def _offset_at(stamp: int, periods: list[dict]) -> int:
    """The offset in force at `stamp`, so a gap is described in real UTC hours."""
    for item in periods:
        if int(item["server_start"]) <= stamp < int(item["server_end"]):
            return int(item["offset_seconds"])
    return int(periods[-1]["offset_seconds"])


def trim_to_intervals(bars, intervals, *, timeframe: str, minimum: int = 2) -> dict:
    """Keep only the candles that fall entirely inside proven coverage.

    The converter refuses a snapshot that contains *any* uncovered candle, which
    is right for evidence but unusable for a long daily series that starts
    before the first observation. This helper makes the trim explicit instead of
    loosening the converter: every dropped bar is counted and the caller is
    expected to say so on the page. It never trims the newest bar — a right edge
    outside coverage is a refusal, not a shorter chart.

    Dropping is not always a *left* trim. Coverage is split by the October DST
    switch, so a series that straddles it loses a block in the middle: on the
    box that is 14 consecutive 4h bars (56 hours) and 4 of the 249 daily bars
    (96 hours) sitting between two kept bars. Those are holes, not short
    history, and calling them "older" is a false statement about the data —
    every affected window is also computed across the hole, so a "30 × 1D"
    move would silently span 34 days. Each contiguous run is therefore
    returned separately as `gaps`, with its UTC edges and bar count.
    """
    span = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}.get(timeframe)
    if span is None:
        raise EvidenceError(f"unsupported timeframe {timeframe!r}")
    periods = [dict(item) for item in intervals or [] if isinstance(item, dict)]
    if not periods:
        raise EvidenceError("no intervals to trim against")
    kept, dropped = [], []
    for bar in bars or []:
        stamp = (bar or {}).get("server_time")
        if isinstance(stamp, bool) or not isinstance(stamp, int):
            raise EvidenceError("bar without an integer server_time")
        if any(int(p["server_start"]) <= stamp and stamp + span <= int(p["server_end"])
               for p in periods):
            kept.append(bar)
        else:
            dropped.append(stamp)
    if not bars:
        raise EvidenceError("no candles to trim")
    newest = bars[-1].get("server_time")
    if not kept or kept[-1].get("server_time") != newest:
        # The right edge is never trimmed: a newest bar the evidence cannot cover
        # means the broker's data is ahead of the proven window, and hiding it
        # would answer a question nobody asked. Name both ends so the gap is
        # visible instead of mysterious.
        offset = _offset_at(newest, periods)
        limit = int(periods[-1]["server_end"])
        try:
            showed = _iso(datetime.fromtimestamp(newest - offset, timezone.utc))
            covered = _iso(datetime.fromtimestamp(limit - int(periods[-1]["offset_seconds"]),
                                                  timezone.utc))
        except (OSError, ValueError, OverflowError):
            showed, covered = str(newest), str(limit)
        raise EvidenceError(
            f"the newest {timeframe} candle (opens {showed} UTC) ends beyond the proven "
            f"clock coverage, which stops at {covered} UTC — the right edge is never "
            f"trimmed, so this frame cannot be converted")
    if len(kept) < minimum:
        raise EvidenceError(f"only {len(kept)} candle(s) fall inside the proven clock coverage; "
                            f"{minimum} are needed to show {timeframe}")
    first_kept = kept[0]["server_time"]
    last_kept = kept[-1]["server_time"]
    dropped.sort()
    older = [s for s in dropped if s < first_kept]
    # Contiguous runs strictly between two kept bars are holes in the series.
    gaps, run = [], []
    for stamp in [s for s in dropped if first_kept < s < last_kept]:
        if run and stamp - run[-1] != span:
            gaps.append(run)
            run = []
        run.append(stamp)
    if run:
        gaps.append(run)
    described = []
    for run in gaps:
        start = run[0]
        end = start + span * len(run)
        offset = _offset_at(start, periods)
        described.append({
            "bars": len(run),
            "hours": round(len(run) * span / 3600, 2),
            "from_utc": _iso(datetime.fromtimestamp(start - offset, timezone.utc)),
            "to_utc": _iso(datetime.fromtimestamp(end - offset, timezone.utc)),
            "server_from": start, "server_to": end,
        })
    interior = sum(item["bars"] for item in described)
    if described:
        hole = max(described, key=lambda item: item["bars"])
        note = (f"{len(kept)} of {len(bars)} {timeframe} candles fall inside the proven clock "
                f"window; {len(older)} older bar(s) dropped, and {interior} bar(s) missing "
                f"MID-SERIES ({hole['from_utc']} → {hole['to_utc']} UTC, "
                f"{hole['hours']:g}h) where the broker clock changed — the series is not "
                "continuous across that hole and any window spanning it does not cover the "
                "time it appears to")
    elif older:
        note = (f"{len(kept)} of {len(bars)} {timeframe} candles fall inside the proven clock "
                f"window; the {len(older)} older bar(s) are not convertible and are not shown")
    else:
        note = f"all {len(kept)} {timeframe} candles fall inside the proven clock window"
    return {"bars": kept, "kept": len(kept), "dropped": len(dropped),
            "older": len(older), "interior": interior, "gaps": described,
            "proven_from_utc": _iso(datetime.fromtimestamp(
                first_kept - int(periods[-1]["offset_seconds"]), timezone.utc)),
            "proven_to_utc": _iso(datetime.fromtimestamp(
                last_kept - int(periods[-1]["offset_seconds"]), timezone.utc)),
            "note": note}


def candle_freshness(bars, *, timeframe: str, now: datetime, offset_seconds: int,
                     future_tolerance_seconds: int = 300) -> dict:
    """Per-candle proof that the newest bar is closed and current in UTC.

    `bars` are `xm_quotes.read_btc_history()` rows (`server_time` int epochs).
    Nothing is repaired: a bar off the broker-clock grid, in the future, or too
    old turns the whole answer into `ok: False` with the reasons.
    """
    span = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}.get(timeframe)
    if span is None:
        raise EvidenceError(f"unsupported timeframe {timeframe!r}")
    stamps, reasons = [], []
    for bar in bars or []:
        stamp = (bar or {}).get("server_time")
        if isinstance(stamp, bool) or not isinstance(stamp, int):
            reasons.append("bar without an integer server_time")
            continue
        if stamp % span:
            reasons.append(f"bar {stamp} is not aligned to the {timeframe} grid on the broker clock")
        stamps.append(stamp)
    if len(stamps) < 2:
        reasons.append("fewer than two candles")
    if not any(a < b for a, b in zip(stamps, stamps[1:])):
        reasons.append("candles are not increasing")
    if not stamps:
        return {"ok": False, "timeframe": timeframe, "reasons": reasons or ["no candles"]}
    newest_utc = stamps[-1] - offset_seconds
    age = _epoch(now) - newest_utc
    if age < -future_tolerance_seconds:
        reasons.append(f"newest candle is {(-age) // 60} min in the future after the "
                       f"{offset_seconds} s correction (host or broker clock disagrees)")
    elif age > 2 * span:
        reasons.append(f"newest candle is {age // 60} min old ({age // span} × {timeframe}); "
                       "the history is delayed or the market is shut")
    return {
        "ok": not reasons,
        "timeframe": timeframe,
        "offset_seconds": offset_seconds,
        "newest_server_time": stamps[-1],
        "newest_utc": _iso(datetime.fromtimestamp(newest_utc, timezone.utc)),
        "age_seconds": age,
        "newest_looks_forming": -future_tolerance_seconds <= age < span,
        "candles": len(stamps),
        "reasons": reasons,
    }


# --------------------------------------------------------------------------- #
# 3. self-test (hermetic; also proves the converter consumes the output)
# --------------------------------------------------------------------------- #
def _synthetic_evidence() -> dict:
    summer = {"offset_seconds": 10800, "first_observation_utc": "2026-10-13T15:48:30Z",
              "last_observation_utc": "2026-10-23T20:59:30Z", "observations": 864}
    winter = {"offset_seconds": 7200, "first_observation_utc": "2026-10-25T22:00:30Z",
              "last_observation_utc": "2026-12-06T23:00:00Z", "observations": 1}
    return {"schema": 1, "kind": "xm-broker-clock-evidence", "provenance": {"test": True},
            "capture": {"files": [], "first_observation_utc": summer["first_observation_utc"],
                        "last_observation_utc": winter["last_observation_utc"],
                        "observations": 865},
            "runs": [summer, winter],
            "changes": [{"from_offset_seconds": 10800, "to_offset_seconds": 7200,
                         "last_observation_utc": summer["last_observation_utc"],
                         "first_observation_utc": winter["first_observation_utc"],
                         "gap_seconds": 176478, "gap_is_weekend": True}]}


def self_test() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.xm_btc_clock import ClockError, convert_history, validate_intervals

    checks = []

    def check(name, ok, detail=""):
        checks.append(bool(ok))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")

    def bar(stamp, price=100.0):
        return {"server_time": stamp, "open": price, "high": price + 1,
                "low": price - 1, "close": price, "tick_volume": 3}

    def snapshot(tf, stamps):
        return {"available": True, "source": "XM MT5", "symbol": "BTCUSD", "tf": tf,
                "published_at": _epoch(now), "bars": [bar(s) for s in stamps]}

    now = utc_now("2026-12-06T23:00:00Z")
    evidence = _synthetic_evidence()

    built = build_intervals(evidence, now=now, server="XMGlobal-MT5 17",
                            account_footprint="a" * 64)
    summer, winter = built["intervals"]
    check("two observed runs → two intervals", len(built["intervals"]) == 2)
    check("summer interval is clipped to its own observations",
          summer["offset_seconds"] == 10800
          and summer["server_end"] - 10800 <= _epoch(utc_now("2026-10-23T20:59:30Z")))
    check("winter interval starts after its first own observation",
          winter["offset_seconds"] == 7200 and winter["server_start"] % 900 == 0
          and winter["server_start"] - 7200 > _epoch(utc_now("2026-10-25T22:00:30Z")))
    check("the unobserved band is reported as uncovered",
          built["uncovered_bands_utc"][0]["between_utc"] == ["2026-10-23T20:59:30Z",
                                                             "2026-10-25T22:00:30Z"])
    validate_intervals(built["intervals"])
    check("the converter accepts the built intervals", True)

    # A candle inside the summer run converts with +03:00 …
    summer_stamp = _epoch(utc_now("2026-10-20T12:00:00Z")) + 10800
    out = convert_history(snapshot("1h", [summer_stamp, summer_stamp + 3600]), built["intervals"], now=_epoch(now))
    check("a summer-run candle converts with +03:00",
          out["bars"][0]["utc_epoch"] == summer_stamp - 10800)
    # … a candle in the unobserved band is refused, not guessed.
    band_stamp = _epoch(utc_now("2026-10-24T12:00:00Z")) + 7200
    try:
        convert_history(snapshot("1h", [band_stamp, band_stamp + 3600]), built["intervals"], now=_epoch(now))
    except ClockError:
        check("a candle in the unobserved band is refused", True)
    else:
        check("a candle in the unobserved band is refused", False)

    try:
        build_intervals(evidence, now=now)
    except EvidenceError:
        check("an unstated server is refused", True)
    else:
        check("an unstated server is refused", False)

    # Fresh-enough evidence that still predates a rule transition proves nothing:
    # the rule switches at the end of March, so a run last seen on 2027-03-25
    # cannot describe 2027-04-02 even though it is only eight days old.
    aged = _synthetic_evidence()
    aged["runs"][-1]["last_observation_utc"] = "2027-03-25T23:00:00Z"
    try:
        build_intervals(aged, now=utc_now("2027-04-02T00:00:00Z"), server="s")
    except EvidenceError as exc:
        check("evidence older than a rule transition is refused", "changed offset" in str(exc),
              str(exc)[:70])
    else:
        check("evidence older than a rule transition is refused", False)
    try:
        build_intervals(evidence, now=utc_now("2027-03-31T00:00:00Z"), server="s")
    except EvidenceError:
        check("month-old evidence is refused even across a rule switch", True)
    else:
        check("month-old evidence is refused even across a rule switch", False)

    try:
        build_intervals(_synthetic_evidence() | {"runs": [
            {**evidence["runs"][0], "offset_seconds": 5400}, evidence["runs"][1]]},
            now=now, server="s")
    except EvidenceError:
        check("a non-XM plate is refused", True)
    else:
        check("a non-XM plate is refused", False)

    historical = [bar(_quantum_down(_epoch(utc_now("2026-10-01T00:00:00Z")) ) + 10800),
                  bar(_quantum_down(_epoch(utc_now("2026-10-20T00:00:00Z")) ) + 10800),
                  bar(_quantum_down(_epoch(now) + 7200) - 86400)]
    trimmed = trim_to_intervals(historical, built["intervals"], timeframe="1d")
    check("trim drops bars before the proven window and keeps the newest",
          trimmed["kept"] == 2 and trimmed["dropped"] == 1
          and "not shown" in trimmed["note"])
    try:
        trim_to_intervals([bar(_quantum_down(_epoch(now) + 7200) + 86400)],
                          built["intervals"], timeframe="1d")
    except EvidenceError:
        check("trim refuses a newest bar outside coverage", True)
    else:
        check("trim refuses a newest bar outside coverage", False)

    live = extend_newest_interval(built["intervals"], now=now, timeframe="5m", offset_seconds=7200)
    live_convert = convert_history(
        snapshot("5m", [_quantum_down(_epoch(now) + 7200) - 300,
                        _quantum_down(_epoch(now) + 7200)]), live, now=_epoch(now))
    check("the forming bar converts once the live edge is extended",
          live_convert["bars"][-1]["time"] == _iso(datetime.fromtimestamp(
              _quantum_down(_epoch(now)), timezone.utc))[:16].replace("T", " "))
    try:
        extend_newest_interval(built["intervals"], now=now + timedelta(hours=2),
                               timeframe="5m", offset_seconds=7200)
    except EvidenceError:
        check("extending a stale interval set is refused", True)
    else:
        check("extending a stale interval set is refused", False)
    try:
        extend_newest_interval(live, now=now, timeframe="5m", offset_seconds=7200)
    except EvidenceError:
        check("extending an already-extended set is refused", True)
    else:
        check("extending an already-extended set is refused", False)
    try:
        convert_history(snapshot("5m", [_quantum_down(_epoch(now) + 7200) + 600,
                                       _quantum_down(_epoch(now) + 7200) + 900]),
                       live, now=_epoch(now))
    except ClockError:
        check("a bar beyond the forming one is still refused", True)
    else:
        check("a bar beyond the forming one is still refused", False)

    stamps = [_quantum_down(_epoch(now) + 7200) - 300, _quantum_down(_epoch(now) + 7200)]
    fresh = candle_freshness([bar(s) for s in stamps], timeframe="5m", now=now, offset_seconds=7200)
    check("a closed, current candle set passes", fresh["ok"], json.dumps(fresh["reasons"]))
    shifted = [bar(_quantum_down(_epoch(now) + 7200) - 300 - 7200)]
    check("a four-hour-old candle set fails",
          not candle_freshness(shifted, timeframe="5m", now=now, offset_seconds=7200)["ok"])
    check("a future candle fails", not candle_freshness(
        [bar(s + 3 * 3600) for s in stamps], timeframe="5m", now=now,
        offset_seconds=7200)["ok"])
    check("an off-grid candle fails", not candle_freshness(
        [bar(s + 120) for s in stamps], timeframe="5m", now=now, offset_seconds=7200)["ok"])

    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "quotes-2026-10-25.csv"
        path.write_text("ts_utc,bid,ask,srv_offset_s,flags\n"
                        "2026-10-25 21:59:30,1,2,10800,\n"
                        "2026-10-25 22:00:00,1,2,10800,STALE\n"
                        "2026-10-25 22:00:30,1,2,7200,\n", encoding="utf-8")
        recorded = record([path])
        check("record keeps valid rows and counts the omitted ones",
              recorded["capture"]["observations"] == 2
              and recorded["changes"][0]["to_offset_seconds"] == 7200
              and recorded["capture"]["files"][0]["rows_total"] == 3)

    passed = sum(1 for c in checks if c)
    print(f"XM CLOCK EVIDENCE SELF-TEST: {passed}/{len(checks)} passed")
    return 0 if passed == len(checks) else 1


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _load(path: str) -> dict:
    with Path(path).open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("kind") != "xm-broker-clock-evidence":
        raise EvidenceError(f"{path}: not an XM clock evidence file")
    return data


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--self-test", action="store_true")
    sub = parser.add_subparsers(dest="command")

    rec = sub.add_parser("record", help="reduce quote CSVs to observed offset runs")
    rec.add_argument("--csv-dir", required=True)
    rec.add_argument("--out", required=True)
    rec.add_argument("--source-repo", default="shashidaren/gold-trading-bot")
    rec.add_argument("--source-ref", default="")

    exp = sub.add_parser("explain", help="print what the evidence can and cannot prove")
    exp.add_argument("--evidence", required=True)
    exp.add_argument("--now", default=None)
    exp.add_argument("--rule", default=STATED_RULE)

    itv = sub.add_parser("intervals", help="emit converter intervals as JSON")
    itv.add_argument("--evidence", required=True)
    itv.add_argument("--now", default=None)
    itv.add_argument("--server", default=None)
    itv.add_argument("--account-footprint", default=None,
                     help="sha256 of a non-secret host fingerprint (account/server name never logged)")
    itv.add_argument("--observed-from", default=None,
                     help="earliest candle UTC this host actually saw. Omit it unless "
                          "you want a deliberately narrow window: a value only a day or "
                          "two old leaves fewer than the two daily candles the 1D frame "
                          "needs, and the page withholds it (fail closed).")
    itv.add_argument("--rule", default=STATED_RULE)
    itv.add_argument("--allow-unstated-server", action="store_true",
                     help="local reproduction only; never for a cutover")
    itv.add_argument("--explain", action="store_true")

    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.command is None:
        parser.print_help()
        return 2
    try:
        if args.command == "record":
            folder = Path(args.csv_dir)
            paths = sorted(folder.glob("quotes-*.csv"))
            if not paths:
                raise EvidenceError(f"no quotes-*.csv under {folder}")
            data = record(paths, provenance={"repository": args.source_repo,
                                             "ref": args.source_ref or "(working tree)",
                                             "usage": "read-only; the CSVs are not committed"})
            Path(args.out).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
            print(f"wrote {args.out}: {len(data['runs'])} run(s), {len(data['changes'])} change(s), "
                  f"{data['capture']['observations']} observations "
                  f"{data['capture']['first_observation_utc']}..{data['capture']['last_observation_utc']}")
            return 0
        evidence = _load(args.evidence)
        now = utc_now(args.now)
        if args.command == "explain":
            built = build_intervals(evidence, now=now, server="(unstated)",
                                    require_server=False, rule=args.rule)
            print(json.dumps({key: built[key] for key in
                              ("current_offset_label", "proven", "uncovered_bands_utc",
                               "safe_candle_start_utc", "anchor", "stated_rule",
                               "last_rule_transition_utc", "caveats")}, indent=1))
            return 0
        built = build_intervals(
            evidence, now=now, server=args.server, account_footprint=args.account_footprint,
            observed_from=utc_now(args.observed_from) if args.observed_from else None,
            require_server=not args.allow_unstated_server, rule=args.rule)
        print(json.dumps(built, indent=1))
        return 0
    except EvidenceError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
