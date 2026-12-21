"""python -m gold_bot.tick_import TICKS.csv [MORE.csv ...] --output data/GOLD_M5_TICKS.csv

Build canonical M5 bars, with a genuinely observed spread, from the EA's tick
exports.

Why this exists
---------------
The MT5 history export path (`gold_bot.mt5_research_import`) needs broker bars
with a stored spread, and MT5 usually stores zeros. The terminal's
`Common/Files` folder, however, already contains **tick** files written by the
read-only EA: `time`, `bid`, `ask`. Ticks are the better source — the spread is
observed per tick instead of inferred — and they only need aggregating.

What it does
------------
* Reads every file given, in any of the layouts this EA has written:
  - `time_msc_minus_server_offset` (+`server_offset_minutes_at_export`) — UTC, preferred;
  - `time_msc_raw` + `server_offset_minutes_at_export` — UTC = raw − offset;
  - `time_msc_utc` — **ambiguous**: this folder's `gold_alert_ticks.csv` carries
    *server* time under that name (its first row equals `gold_alert_ticks_v101`'s
    `time_msc_raw`), so it is treated as server time unless told otherwise
    (`--legacy-utc-column utc`). No timezone is ever guessed from the clock.
* De-duplicates identical (timestamp, bid, ask) ticks across files, so
  overlapping exports can simply be listed together.
* Buckets ticks into closed 5-minute UTC bars: OHLC from **bid** (what MT5
  charts XAUUSD from), `tick_volume` = tick count, `spread` = **median
  ask − bid** inside the bucket, written in hundredths of a dollar like every
  other canonical file.
* Drops buckets whose median spread is <= 0 (stale quotes) and counts them,
  rather than writing a zero cost the evaluator would reject one row later.

It does not filter, smooth or impute. A bucket built from a handful of ticks at
a file boundary keeps its honest tick count, and the evaluator's volume audit is
free to complain about it.

Exit codes: 0 wrote bars · 2 bad usage/input · 3 the ticks cannot support an
estimate (no usable rows, no positive spread, or under 500 bars) · 4 the
`--cross-check` comparison disagreed with the terminal's own bars.
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "data" / "GOLD_M5_TICKS.csv"
BUCKET_SECONDS = 300
MIN_BARS = 500
LEGACY_UTC_COLUMN_CHOICES = ("server", "utc")


def _header(row: list[str]) -> list[str]:
    return [cell.lstrip("\ufeff").strip().lower() for cell in row]


def _number(value, label: str, line: int) -> float:
    try:
        result = float(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"line {line}: {label} is not a number: {value!r}") from None
    if not result == result or result in (float("inf"), float("-inf")):
        raise ValueError(f"line {line}: {label} is not finite")
    return result


def _ticks(path: Path, *, server_offset_minutes: int | None,
           legacy_utc_column: str, start_ms: int | None,
           end_ms: int | None) -> tuple[list[tuple[int, float, float]], dict]:
    """Yield (utc_ms, bid, ask) for one file, plus what we assumed about it."""
    meta = {"rows": 0, "used": 0, "skipped_time": 0, "skipped_quote": 0,
            "time_source": None}
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        reader = csv.reader(handle)
        try:
            fields = _header(next(reader))
        except StopIteration:
            return [], meta
        index = {name: i for i, name in enumerate(fields)}
        offset_col = index.get("server_offset_minutes_at_export")
        if "time_msc_minus_server_offset" in index:
            time_col, meta["time_source"] = index["time_msc_minus_server_offset"], "utc column"
            offset_for_row = 0
        elif "time_msc_raw" in index:
            time_col, meta["time_source"] = index["time_msc_raw"], "raw minus server offset"
            if offset_col is None and server_offset_minutes is None:
                raise ValueError(
                    f"{path.name}: has time_msc_raw but no server offset column; "
                    "pass --server-offset-minutes (e.g. 120)")
            offset_for_row = None
        elif "time_msc_utc" in index:
            time_col = index["time_msc_utc"]
            if legacy_utc_column == "utc":
                meta["time_source"] = "time_msc_utc taken as UTC (--legacy-utc-column utc)"
                offset_for_row = 0
            else:
                meta["time_source"] = "time_msc_utc treated as server time (legacy naming)"
                if offset_col is None and server_offset_minutes is None:
                    raise ValueError(
                        f"{path.name}: has time_msc_utc but no server offset column; "
                        "pass --server-offset-minutes (e.g. 120)")
                offset_for_row = None
        else:
            raise ValueError(f"{path.name}: no time_msc_* column")
        if "bid" not in index or "ask" not in index:
            raise ValueError(f"{path.name}: needs bid and ask columns")
        bid_col, ask_col = index["bid"], index["ask"]
        ticks: list[tuple[int, float, float]] = []
        for line, row in enumerate(reader, 2):
            if not row or len(row) <= max(time_col, bid_col, ask_col):
                continue
            meta["rows"] += 1
            try:
                raw_ms = int(_number(row[time_col], "time", line))
            except ValueError:
                meta["skipped_time"] += 1
                continue
            if offset_for_row is None:
                offset = (int(_number(row[offset_col], "server offset", line))
                          if offset_col is not None else int(server_offset_minutes))
            else:
                offset = offset_for_row
            utc_ms = raw_ms - offset * 60_000
            try:
                bid = _number(row[bid_col], "bid", line)
                ask = _number(row[ask_col], "ask", line)
            except ValueError:
                meta["skipped_quote"] += 1
                continue
            if not (0 < bid < ask):
                meta["skipped_quote"] += 1
                continue
            if start_ms is not None and utc_ms < start_ms:
                continue
            if end_ms is not None and utc_ms > end_ms:
                continue
            ticks.append((utc_ms, bid, ask))
            meta["used"] += 1
    return ticks, meta


def build_bars(ticks: list[tuple[int, float, float]]) -> tuple[list[dict], dict]:
    """Aggregate de-duplicated ticks into closed M5 bars (bid OHLC, median spread)."""
    buckets: dict[int, dict] = {}
    seen: set[tuple[int, float, float]] = set()
    duplicates = 0
    for utc_ms, bid, ask in ticks:
        key = (utc_ms, bid, ask)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        start_ms = utc_ms - (utc_ms % (BUCKET_SECONDS * 1000))
        bucket = buckets.get(start_ms)
        if bucket is None:
            buckets[start_ms] = {"open": bid, "high": bid, "low": bid, "close": bid,
                                 "ticks": 1, "spreads": [ask - bid]}
        else:
            bucket["high"] = max(bucket["high"], bid)
            bucket["low"] = min(bucket["low"], bid)
            bucket["close"] = bid
            bucket["ticks"] += 1
            bucket["spreads"].append(ask - bid)
    bars: list[dict] = []
    zero_spread = 0
    for start_ms in sorted(buckets):
        bucket = buckets[start_ms]
        spreads = sorted(bucket["spreads"])
        median = spreads[len(spreads) // 2]
        if median <= 0:
            zero_spread += 1
            continue
        bars.append({
            "time": datetime.fromtimestamp(start_ms / 1000, timezone.utc).replace(tzinfo=None),
            "open": bucket["open"], "high": bucket["high"],
            "low": bucket["low"], "close": bucket["close"],
            "volume": float(bucket["ticks"]),
            "spread": median,
        })
    return bars, {"duplicates": duplicates, "zero_spread_bars": zero_spread,
                  "buckets": len(buckets)}


def to_csv_text(bars: list[dict]) -> str:
    lines = ["time,open,high,low,close,tick_volume,spread"]
    for bar in bars:
        lines.append(",".join([
            bar["time"].strftime("%Y-%m-%d %H:%M:%S"),
            f"{bar['open']:.2f}", f"{bar['high']:.2f}", f"{bar['low']:.2f}",
            f"{bar['close']:.2f}", f"{bar['volume']:.0f}",
            f"{round(bar['spread'] * 100)}"]))
    return "\n".join(lines) + "\n"


def load_diag_bars(path: Path, *, point_size: float = 0.01) -> dict[datetime, dict]:
    """Read the EA's own `gold_m5_diag.csv` (bar_utc_epoch + OHLC + spread_points)."""
    out: dict[datetime, dict] = {}
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        reader = csv.reader(handle)
        try:
            fields = _header(next(reader))
        except StopIteration:
            return out
        index = {name: i for i, name in enumerate(fields)}
        required = ("bar_utc_epoch", "open", "high", "low", "close")
        missing = [name for name in required if name not in index]
        if missing:
            raise ValueError(f"{path.name}: not an EA bar log (missing {', '.join(missing)})")
        spread_col = index.get("spread_points")
        for line, row in enumerate(reader, 2):
            if not row or len(row) <= max(index[name] for name in required):
                continue
            try:
                stamp = datetime.fromtimestamp(
                    int(_number(row[index["bar_utc_epoch"]], "bar_utc_epoch", line)),
                    timezone.utc).replace(tzinfo=None)
                o, h, l, c = (_number(row[index[name]], name, line)
                              for name in ("open", "high", "low", "close"))
            except ValueError:
                continue
            spread = None
            if spread_col is not None and len(row) > spread_col:
                try:
                    spread = _number(row[spread_col], "spread_points", line) * point_size
                except ValueError:
                    spread = None
            out[stamp] = {"time": stamp, "open": o, "high": h, "low": l, "close": c,
                          "spread": spread}
    return out


def cross_check(bars: list[dict], diag: dict[datetime, dict]) -> dict:
    """Compare tick-derived bars with the terminal's own bars on their overlap."""
    shared = sorted(set(bar["time"] for bar in bars) & set(diag))
    result = {"diag_bars": len(diag), "bars": len(bars), "overlap": len(shared),
              "close": [], "high": [], "low": [], "spread": [],
              "worst": []}
    by_time = {bar["time"]: bar for bar in bars}
    for stamp in shared:
        mine, theirs = by_time[stamp], diag[stamp]
        for field in ("close", "high", "low"):
            result[field].append(abs(mine[field] - theirs[field]))
        if mine["spread"] is not None and theirs["spread"] is not None:
            result["spread"].append(abs(mine["spread"] - theirs["spread"]))
        result["worst"].append((abs(mine["close"] - theirs["close"]), stamp,
                                mine["close"], theirs["close"]))
    result["worst"].sort(reverse=True)
    return result


def _report_cross_check(result: dict) -> bool | None:
    """True = agrees, False = differs, None = nothing to compare."""
    print("\nCROSS-CHECK vs the EA's own bars")
    print(f"  terminal bars   {result['diag_bars']} · tick bars {result['bars']} · "
          f"overlap {result['overlap']}")
    if not result["overlap"]:
        print("  no overlap: the two sources cover different times, so nothing is "
              "verified (this is not a failure, just no evidence)")
        return None
    def p50(values):
        values = sorted(values)
        return values[len(values) // 2] if values else 0.0
    ok = True
    for field in ("close", "high", "low"):
        values = result[field]
        worst = max(values) if values else 0.0
        print(f"  {field:<6} delta   median {p50(values):.3f} · max {worst:.3f}")
        if worst > 0.50:
            ok = False
    if result["spread"]:
        print(f"  spread delta   median {p50(result['spread']):.3f} · "
              f"max {max(result['spread']):.3f}")
        if max(result["spread"]) > 0.30:
            ok = False
    if not ok:
        print("  worst closes:")
        for delta, stamp, mine, theirs in result["worst"][:5]:
            print(f"    {stamp.isoformat(sep=' ')} UTC  mine {mine:.2f}  "
                  f"terminal {theirs:.2f}  (Δ {delta:.2f})")
    print("  VERDICT: " + ("PASS — tick-derived bars reproduce the terminal's own "
                           "bars to within a fraction of a dollar"
                           if ok else
                           "DIFFERS — do not treat tick-derived results as the "
                           "dashboard's market until this is explained"))
    return ok


def _largest_gap_hours(bars: list[dict]) -> float:
    return max(((bars[i]["time"] - bars[i - 1]["time"]).total_seconds() / 3600.0
                for i in range(1, len(bars))), default=0.0)


def _iso_to_utc_ms(value: str) -> int:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return int(parsed.timestamp() * 1000)


def convert(paths: list[Path], output: Path, *, server_offset_minutes: int | None = None,
            legacy_utc_column: str = "server", start: str | None = None,
            end: str | None = None, force: bool = False,
            cross_check_path: Path | None = None,
            accept_mismatch: bool = False,
            point_size: float = 0.01) -> int:
    start_ms = end_ms = None
    try:
        if start:
            start_ms = _iso_to_utc_ms(start)
        if end:
            end_ms = _iso_to_utc_ms(end)
    except ValueError:
        print("STOP: --from/--to must be ISO UTC dates or timestamps", file=sys.stderr)
        return 2

    ticks: list[tuple[int, float, float]] = []
    for path in paths:
        if not path.exists():
            print(f"Cannot read {path}: not found", file=sys.stderr)
            return 2
        try:
            found, meta = _ticks(path, server_offset_minutes=server_offset_minutes,
                                 legacy_utc_column=legacy_utc_column,
                                 start_ms=start_ms, end_ms=end_ms)
        except ValueError as exc:
            print(f"STOP: {exc}", file=sys.stderr)
            return 2
        print(f"{path.name}: {meta['used']}/{meta['rows']} ticks used "
              f"({meta['time_source']}"
              + (f", {meta['skipped_quote']} bad quotes" if meta["skipped_quote"] else "")
              + ")")
        if meta["time_source"].startswith("time_msc_utc treated as server"):
            print("  note: `time_msc_utc` in this layout is server time in this "
                  "folder (its first row equals the v101 raw timestamp), so the "
                  "server offset was subtracted. Pass --legacy-utc-column utc only "
                  "if you know the file really is UTC.")
        ticks.extend(found)

    if not ticks:
        print("STOP: no usable ticks (need time_msc_* and positive bid/ask)", file=sys.stderr)
        return 3
    bars, stats = build_bars(ticks)
    if stats["zero_spread_bars"]:
        print(f"dropped {stats['zero_spread_bars']} buckets whose median spread was "
              "zero (stale quotes)")
    if not bars:
        print("STOP: every bucket had a zero median spread — these ticks cannot "
              "carry a cost estimate.", file=sys.stderr)
        return 3

    span_days = (bars[-1]["time"] - bars[0]["time"]).total_seconds() / 86400.0
    print(f"bars            {len(bars)} ({bars[0]['time'].isoformat(sep=' ')} → "
          f"{bars[-1]['time'].isoformat(sep=' ')} UTC)")
    print(f"span            {span_days:.1f} days")
    print(f"largest gap     {_largest_gap_hours(bars):.1f} h")
    print(f"duplicate ticks {stats['duplicates']}")
    spreads = sorted(bar["spread"] for bar in bars)
    print(f"spread median   {spreads[len(spreads) // 2]:.2f} "
          f"(p99 {spreads[min(len(spreads) - 1, int(len(spreads) * 0.99))]:.2f})")
    if cross_check_path is not None:
        try:
            diag = load_diag_bars(cross_check_path, point_size=point_size)
        except (OSError, ValueError) as exc:
            print(f"\nSTOP: cannot read the cross-check file: {exc}", file=sys.stderr)
            return 2
        agreed = _report_cross_check(cross_check(bars, diag))
        if agreed is False and not accept_mismatch:
            print("\nSTOP: the tick-derived bars disagree with the terminal's own "
                  "bars, so this file would describe a market the dashboard never "
                  "showed. Nothing written. Explain the difference first, or pass "
                  "--accept-mismatch to write it anyway and label it clearly.",
                  file=sys.stderr)
            return 4

    if len(bars) < MIN_BARS:
        print(f"\nSTOP: {len(bars)} bars is under the {MIN_BARS}-bar floor; the "
              "evaluator needs far more than this anyway. Nothing written.",
              file=sys.stderr)
        return 3
    if output.exists() and not force:
        print(f"\nSTOP: {output} exists; pass --force to replace it", file=sys.stderr)
        return 2
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_suffix(".tmp.csv")
    tmp.write_text(to_csv_text(bars))

    # The evaluator's loader is the last word on the file it will read.
    from .consensus_eval import load_research_bars
    try:
        checked = load_research_bars(tmp)
    except (OSError, ValueError) as exc:
        tmp.unlink(missing_ok=True)
        print(f"STOP: the file does not pass the evaluator's loader: {exc}",
              file=sys.stderr)
        return 3
    tmp.replace(output)
    print(f"\nwrote {output}")
    print(f"loader check    {len(checked)} bars accepted, spread observed on every row")
    if span_days < 40:
        print("\nNOTE: the CHoCH screen needs 20 days of warm-up plus 20 days of "
              "holdout, so this file cannot produce a verdict — it is enough for a "
              "fire-rate check only. Keep the capture running.")
    print(f"\nNext: python3 -m gold_bot.choch_eval --csv "
          f"{output.relative_to(ROOT) if output.is_relative_to(ROOT) else output} "
          "--provenance \"<feed, range, export date>\" --holdout-start <date>")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m gold_bot.tick_import",
        description="Aggregate MT5 tick exports (bid/ask) into canonical M5 bars "
                    "with an observed spread.")
    ap.add_argument("ticks", nargs="+", help="tick CSV files (any order, overlaps allowed)")
    ap.add_argument("--output", default=str(DEFAULT_OUTPUT),
                    help=f"canonical CSV to write (default {DEFAULT_OUTPUT})")
    ap.add_argument("--server-offset-minutes", type=int, default=None,
                    help="broker server offset from UTC, e.g. 120; only needed when "
                         "the file has no server-offset column")
    ap.add_argument("--legacy-utc-column", choices=LEGACY_UTC_COLUMN_CHOICES,
                    default="server",
                    help="how to read a bare `time_msc_utc` column (default: server, "
                         "because this folder's legacy exports are server time)")
    ap.add_argument("--from", dest="start", help="only ticks at/after this ISO UTC time")
    ap.add_argument("--to", dest="end", help="only ticks at/before this ISO UTC time")
    ap.add_argument("--cross-check", metavar="DIAG_CSV", default=None,
                    help="EA bar log (gold_m5_diag.csv) to compare the tick-derived "
                         "bars against; reports per-field deltas on the overlap")
    ap.add_argument("--accept-mismatch", action="store_true",
                    help="write the file even when --cross-check disagrees; the "
                         "result is then not evidence of the dashboard's market")
    ap.add_argument("--point-size", type=float, default=0.01,
                    help="dollars per spread_points unit in --cross-check EA logs "
                         "(default 0.01 for XAUUSD)")
    ap.add_argument("--force", action="store_true", help="overwrite --output")
    a = ap.parse_args(argv)
    if a.server_offset_minutes is not None and not -1440 < a.server_offset_minutes < 1440:
        print("STOP: --server-offset-minutes must be a plausible offset", file=sys.stderr)
        return 2
    if not 0 < a.point_size <= 10:
        print("STOP: --point-size must be greater than zero and no more than 10", file=sys.stderr)
        return 2
    try:
        return convert([Path(p) for p in a.ticks], Path(a.output),
                       server_offset_minutes=a.server_offset_minutes,
                       legacy_utc_column=a.legacy_utc_column,
                       start=a.start, end=a.end, force=a.force,
                       cross_check_path=(Path(a.cross_check) if a.cross_check else None),
                       accept_mismatch=a.accept_mismatch,
                       point_size=a.point_size)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
