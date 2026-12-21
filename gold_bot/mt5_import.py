"""Parse common MetaTrader 5 bar exports into the bot's canonical CSV format.

MT5 exports are not uniform: date formats, delimiters, broker timezone, and
XAUUSD point size vary. This importer requires those assumptions to be
explicit and reports malformed/duplicate bars instead of guessing silently.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class MT5ImportError(ValueError):
    """An MT5 export cannot be safely normalized."""


# Backwards-compatible alias; prefer MT5ImportError in new code.
ImportError = MT5ImportError


def _header(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lstrip("\ufeff").strip().lower())


def _number(value: str, label: str) -> float:
    try:
        result = float(value.strip().replace(" ", "").replace(",", "."))
    except (ValueError, AttributeError):
        raise ImportError(f"Invalid {label}: {value!r}") from None
    if not (result == result and abs(result) != float("inf")):
        raise ImportError(f"Invalid {label}: {value!r}")
    return result


def _zone(name: str):
    value = (name or "").strip()
    if not value:
        raise ImportError("Specify the timezone used in the MT5 export (UTC, +02:00, or an IANA timezone)")
    if value.upper() in {"UTC", "GMT", "Z"}:
        return timezone.utc
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", value)
    if m:
        hours, minutes = int(m.group(2)), int(m.group(3))
        if hours > 14 or minutes > 59:
            raise ImportError(f"Invalid UTC offset: {value}")
        delta = timedelta(hours=hours, minutes=minutes)
        if m.group(1) == "-":
            delta = -delta
        return timezone(delta)
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ImportError(f"Unknown timezone {value!r}; use UTC, a fixed offset like +02:00, or an IANA name") from None


def _datetime(value: str, zone) -> datetime:
    raw = value.strip().strip('"')
    parsed = None
    iso = raw.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        pass
    if parsed is None:
        for fmt in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M",
                    "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M",
                    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                    "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M",
                    "%Y.%m.%d", "%d.%m.%Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        raise ImportError(f"Unrecognized date/time {raw!r}")
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)

    # For local wall times, fail on DST gaps/folds rather than inventing a UTC
    # instant. Ask the user to export UTC or specify a suitable fixed offset.
    first = parsed.replace(tzinfo=zone, fold=0)
    roundtrip = first.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
    if roundtrip != parsed:
        raise ImportError(f"Local time {raw!r} does not exist in the selected timezone (DST change)")
    second = parsed.replace(tzinfo=zone, fold=1)
    if first.utcoffset() != second.utcoffset():
        raise ImportError(f"Local time {raw!r} is ambiguous in the selected timezone (DST change); export UTC or use an explicit offset")
    return first.astimezone(timezone.utc).replace(tzinfo=None)


def parse_export(text: str, *, timezone_name: str = "", point_size: float = 0.01) -> dict:
    """Return normalized bars, canonical CSV text, and validation metadata.

    `point_size` is the dollar price represented by one MT5 spread point.
    Example: an MT5 spread of 30 points with point_size 0.01 means $0.30.
    The engine's canonical `spread` column stores hundredths of a dollar.
    """
    if not text or not text.strip():
        raise ImportError("The selected file is empty")
    if len(text.encode("utf-8")) > 20 * 1024 * 1024:
        raise ImportError("MT5 export exceeds the 20 MB import limit")
    try:
        point_size = float(point_size)
    except (TypeError, ValueError):
        raise ImportError("Point size must be a positive number") from None
    if not 0 < point_size <= 10:
        raise ImportError("Point size must be greater than zero and no more than 10")
    zone = _zone(timezone_name)
    clean_text = text.lstrip("\ufeff")
    sample = clean_text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    first_row = next(csv.reader(io.StringIO(clean_text), dialect=dialect), None)
    if not first_row:
        raise ImportError("Could not find rows in the MT5 export")
    first_headers = {_header(name) for name in first_row if name}
    headerless = not ({"open", "high", "low", "close"} <= first_headers)
    if headerless:
        # Common MetaTrader history dump without a header line:
        # Date,Time,Open,High,Low,Close,Tick Volume,Spread.
        if len(first_row) != 8:
            raise ImportError("Headerless MT5 CSV must have 8 columns: Date, Time, Open, High, Low, Close, Tick Volume, Spread. Re-export with headers if the column order differs")
        fieldnames = ["Date", "Time", "Open", "High", "Low", "Close", "Tick Volume", "Spread"]
        reader = csv.DictReader(io.StringIO(clean_text), fieldnames=fieldnames, dialect=dialect)
        first_line = 1
    else:
        reader = csv.DictReader(io.StringIO(clean_text), dialect=dialect)
        if not reader.fieldnames:
            raise ImportError("Could not find a header row in the MT5 export")
        first_line = 2
    headers = {_header(name): name for name in reader.fieldnames if name}

    def find(*names):
        for name in names:
            if name in headers:
                return headers[name]
        return None

    date_col = find("date")
    time_col = find("time")
    datetime_col = find("datetime", "timestamp", "datetimeutc", "bartime")
    if date_col and time_col:
        time_fields = (date_col, time_col)
    elif datetime_col:
        time_fields = (datetime_col,)
    elif date_col:
        time_fields = (date_col,)
    elif time_col:
        time_fields = (time_col,)
    else:
        raise ImportError("No date/time columns found. Expected Date + Time or a Timestamp/DateTime column")

    cols = {
        "open": find("open", "openingprice"),
        "high": find("high", "highprice"),
        "low": find("low", "lowprice"),
        "close": find("close", "closeprice"),
        "volume": find("tickvolume", "tickvol", "volume", "vol"),
        "spread": find("spread"),
    }
    missing = [name for name in ("open", "high", "low", "close", "volume") if not cols[name]]
    if missing:
        raise ImportError("Missing required MT5 columns: " + ", ".join(missing) +
                          ". Need OHLC and Tick Volume (or Volume)")

    bars_by_time: dict[datetime, dict] = {}
    raw_spread_points: dict[datetime, float | None] = {}
    source_times: list[datetime] = []
    spread_points_seen = False
    errors: list[str] = []
    data_rows = 0
    for line_no, row in enumerate(reader, start=first_line):
        if not row or not any((v or "").strip() for v in row.values()):
            continue
        data_rows += 1
        try:
            if time_fields == (date_col, time_col):
                stamp_text = f"{row[date_col]} {row[time_col]}"
            else:
                stamp_text = row[time_fields[0]]
            stamp = _datetime(stamp_text, zone)
            values = {name: _number(row[col], name) for name, col in cols.items()
                      if col and name != "spread"}
            o, h, l, c = (values[k] for k in ("open", "high", "low", "close"))
            vol = values["volume"]
            spread_points = _number(row[cols["spread"]], "spread") if cols["spread"] and (row.get(cols["spread"]) or "").strip() else None
            if min(o, h, l, c) <= 0 or h < max(o, c, l) or l > min(o, c, h):
                raise ImportError("OHLC values are inconsistent")
            if vol < 0:
                raise ImportError("Volume cannot be negative")
            if spread_points is not None and spread_points < 0:
                raise ImportError("Spread cannot be negative")
            if stamp.second or stamp.microsecond:
                raise ImportError("Bar timestamp must be on a whole minute")
            if spread_points:
                # Remember whether the file actually carried a spread. A column
                # of zeros is indistinguishable from a missing column after the
                # fallback below, and research must never mistake the engine's
                # $0.30 default for broker-observed cost.
                spread_points_seen = True
            if stamp in bars_by_time:
                raise ImportError(f"Duplicate timestamp {stamp.isoformat(sep=' ')}")
            raw_spread_points[stamp] = spread_points
            bars_by_time[stamp] = {"time": stamp, "open": o, "high": h,
                                   "low": l, "close": c, "volume": vol,
                                   "spread": 0.30}
            source_times.append(stamp)
        except (KeyError, TypeError, ImportError) as exc:
            errors.append(f"row {line_no}: {exc}")
            if len(errors) >= 5:
                break
    if errors:
        extra = " (showing first 5)" if len(errors) >= 5 else ""
        raise ImportError("Could not safely import MT5 export" + extra + ": " + "; ".join(errors))
    if data_rows == 0 or not bars_by_time:
        raise ImportError("No valid bars found in the export")

    for stamp, bar in bars_by_time.items():
        pts = raw_spread_points[stamp]
        if spread_points_seen:
            # Preserve genuine zero-spread quotes on observed-spread exports
            # instead of silently substituting the $0.30 default.
            bar["spread"] = pts * point_size if pts is not None else 0.30
        else:
            bar["spread"] = pts * point_size if pts else 0.30

    bars = [bars_by_time[t] for t in sorted(bars_by_time)]
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["time", "open", "high", "low", "close", "tick_volume", "spread"])
    for b in bars:
        # Engine format uses hundredths of a dollar for spread points.
        if spread_points_seen and raw_spread_points[b["time"]] is not None:
            spread = str(round(b["spread"] * 100))
        else:
            spread = round(b["spread"] * 100) if b["spread"] else ""
        writer.writerow([b["time"].strftime("%Y-%m-%d %H:%M:%S"),
                         f"{b['open']:.8f}", f"{b['high']:.8f}",
                         f"{b['low']:.8f}", f"{b['close']:.8f}",
                         f"{b['volume']:.8f}", spread])
    if len(source_times) < 2 or all(source_times[i] > source_times[i - 1]
                                     for i in range(1, len(source_times))):
        source_order = "chronological"
    elif all(source_times[i] < source_times[i - 1]
             for i in range(1, len(source_times))):
        source_order = "reverse chronological (sorted for replay)"
    else:
        source_order = "mixed order (sorted for replay)"

    interval = 0.0
    if len(bars) >= 3:
        gaps = [(bars[i]["time"] - bars[i - 1]["time"]).total_seconds()
                for i in range(1, len(bars))]
        gaps = [g for g in gaps if g > 0]
        if gaps:
            interval = float(max(set(gaps), key=gaps.count))
    volumes = sorted(b["volume"] for b in bars)
    spreads = sorted(b["spread"] for b in bars)
    def quantile(values: list[float], p: float) -> float:
        return values[min(len(values) - 1, int((len(values) - 1) * p))]

    return {
        "bars": bars, "csv_text": out.getvalue(),
        "report": {"rows": len(bars), "from": bars[0]["time"].isoformat(),
                   "to": bars[-1]["time"].isoformat(),
                   "interval_seconds": interval,
                   "timezone": timezone_name.strip(),
                   "header_mode": ("inferred 8-column MT5 order" if headerless else "named columns"),
                   "point_size": point_size,
                   "spread_column": bool(cols["spread"]),
                   "spread_observed": spread_points_seen,
                   "spread_assumption": (
                       f"spread points × ${point_size:g} per point"
                       if spread_points_seen else
                       ("spread column is present but every value is zero; "
                        "engine default $0.30 used" if cols["spread"] else
                        "no spread column; engine default $0.30 used")),
                   "spread_median_price": quantile(spreads, 0.5),
                   "spread_p99_price": quantile(spreads, 0.99),
                   "spread_max_price": spreads[-1],
                   "volume_median": quantile(volumes, 0.5),
                   "volume_max": volumes[-1],
                   "source_order": source_order,
                   "out_of_order_rows_sorted": sum(
                       1 for i in range(1, len(source_times))
                       if source_times[i] < source_times[i - 1])}
    }
