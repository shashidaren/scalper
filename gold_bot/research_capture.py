"""Local, read-only capture of live MT5 quotes and closed M5 bars.

The existing MT5 bridge polls this server periodically with a current bid/ask
quote and up to 1,500 closed M5 bars. This recorder persists only those market
fields to gitignored JSONL files. It never records account details, tokens, or
trading actions. A later export combines each M5 bar with the median of fresh
sampled spreads observed during that five-minute bucket; this is a sampled
spread estimate, not tick-complete history.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = ROOT / "data" / "research_capture"


def _parse_time(value) -> datetime | None:
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _iso(stamp: datetime) -> str:
    return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")


def _bucket(stamp: datetime) -> datetime:
    stamp = stamp.astimezone(timezone.utc)
    return stamp.replace(minute=(stamp.minute // 5) * 5, second=0, microsecond=0)


def _read_jsonl(path: Path):
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(item, dict):
                    yield item
    except OSError:
        return


class ResearchCapture:
    """Append-only market-only capture, called for each accepted bridge POST."""

    def __init__(self, directory: str | Path = DEFAULT_DIR):
        self.directory = Path(directory)
        self.quotes_path = self.directory / "quotes.jsonl"
        self.bars_path = self.directory / "bars.jsonl"
        self.state_path = self.directory / "state.json"
        self._state = self._load_state()
        self._last_quote_key = self._state.get("last_quote_key")
        self._last_bar_time = self._parse_state_time("last_bar_time")
        self._capture_from = self._parse_state_time("capture_from")
        self._last_error: str | None = None

    def _load_state(self) -> dict:
        try:
            obj = json.loads(self.state_path.read_text(encoding="utf-8"))
            return obj if isinstance(obj, dict) else {}
        except (OSError, ValueError):
            return {}

    def _parse_state_time(self, key: str) -> datetime | None:
        return _parse_time(self._state.get(key))

    def _append(self, path: Path, row: dict) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")

    def _save_state(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        state = {
            "capture_from": _iso(self._capture_from) if self._capture_from else None,
            "last_bar_time": _iso(self._last_bar_time) if self._last_bar_time else None,
            "last_quote_key": self._last_quote_key,
        }
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)
        self._state = state

    def record(self, *, symbol: str, received_at: datetime,
               quote_time: datetime, bid: float, ask: float,
               bars: list[dict]) -> dict:
        """Record one accepted snapshot; file failures never block live alerts."""
        self._last_error = None
        received_at = _parse_time(received_at) or datetime.now(timezone.utc)
        quote_time = _parse_time(quote_time)
        if quote_time is None:
            return {"quote_saved": False, "bars_saved": 0, "error": "invalid quote time"}
        try:
            bid, ask = float(bid), float(ask)
            if not (math.isfinite(bid) and math.isfinite(ask) and 0 < bid <= ask):
                raise ValueError("invalid bid/ask")
            spread = ask - bid
            if not math.isfinite(spread) or spread <= 0:
                raise ValueError("non-positive spread")
            age = (received_at - quote_time).total_seconds()
            # Ignore stale/weekend quotes rather than treating them as fresh.
            if age < -5 or age > 120:
                raise ValueError("quote is stale or timestamp is in the future")
            if self._capture_from is None:
                self._capture_from = _bucket(received_at)
            quote_key = f"{_iso(quote_time)}|{bid:.10f}|{ask:.10f}"
            quote_saved = False
            if quote_key != self._last_quote_key:
                self._append(self.quotes_path, {
                    "observed_at_utc": _iso(received_at),
                    "quote_time_utc": _iso(quote_time),
                    "symbol": symbol,
                    "bid": bid,
                    "ask": ask,
                    "spread": spread,
                })
                self._last_quote_key = quote_key
                quote_saved = True
        except (OSError, TypeError, ValueError) as exc:
            self._last_error = f"quote capture: {type(exc).__name__}: {exc}"
            quote_saved = False

        bars_saved = 0
        if self._capture_from is not None:
            try:
                for bar in bars:
                    stamp = _parse_time(bar.get("time"))
                    if stamp is None or _bucket(stamp) != stamp:
                        continue
                    if stamp < self._capture_from:
                        continue
                    if self._last_bar_time is not None and stamp <= self._last_bar_time:
                        continue
                    row = {"time_utc": _iso(stamp), "symbol": symbol}
                    for key in ("open", "high", "low", "close", "volume"):
                        val = float(bar[key])
                        if not math.isfinite(val):
                            raise ValueError(f"invalid {key} in captured bar")
                        row[key] = val
                    if min(row["open"], row["high"], row["low"], row["close"]) <= 0:
                        raise ValueError("non-positive captured OHLC")
                    self._append(self.bars_path, row)
                    self._last_bar_time = stamp
                    bars_saved += 1
            except (KeyError, OSError, TypeError, ValueError) as exc:
                self._last_error = f"bar capture: {type(exc).__name__}: {exc}"

        try:
            self._save_state()
        except OSError as exc:
            self._last_error = f"capture state: {type(exc).__name__}: {exc}"
        return {"quote_saved": quote_saved, "bars_saved": bars_saved,
                "error": self._last_error}

    def status(self) -> dict:
        return {
            "enabled": True,
            "directory": str(self.directory),
            "capture_from_utc": _iso(self._capture_from) if self._capture_from else None,
            "last_bar_utc": _iso(self._last_bar_time) if self._last_bar_time else None,
            "last_error": self._last_error,
        }


def export_canonical(bars_path: str | Path, quotes_path: str | Path,
                     output_path: str | Path) -> dict:
    """Write canonical M5 CSV using median fresh sampled spread per bar.

    Only bars with at least one positive, sampled spread in their M5 interval
    are exported. Missing spread remains missing (never imputed).
    """
    spreads: dict[str, list[float]] = {}
    quote_count = 0
    seen_quotes: set[tuple[str, float, float]] = set()
    for quote in _read_jsonl(Path(quotes_path)):
        observed = _parse_time(quote.get("observed_at_utc"))
        try:
            bid, ask = float(quote["bid"]), float(quote["ask"])
        except (KeyError, TypeError, ValueError):
            continue
        if observed is None or not (math.isfinite(bid) and math.isfinite(ask) and 0 < bid < ask):
            continue
        key = (_iso(observed), bid, ask)
        if key in seen_quotes:
            continue
        seen_quotes.add(key)
        spreads.setdefault(_iso(_bucket(observed)), []).append(ask - bid)
        quote_count += 1

    source_bars = list(_read_jsonl(Path(bars_path)))
    # A crash between append and checkpoint can repeat the last bar on restart;
    # deduplicate by its UTC open time before exporting.
    unique_bars: dict[str, dict] = {}
    for bar in source_bars:
        key = str(bar.get("time_utc") or "")
        if key:
            unique_bars[key] = bar
    source_bars = [unique_bars[k] for k in sorted(unique_bars)]
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    written = skipped = 0
    with output.open("w", encoding="utf-8", newline="") as fh:
        fh.write("time,open,high,low,close,tick_volume,spread\n")
        for bar in source_bars:
            stamp = _parse_time(bar.get("time_utc"))
            if stamp is None:
                skipped += 1
                continue
            group = spreads.get(_iso(_bucket(stamp)), [])
            if not group:
                skipped += 1
                continue
            try:
                o, h, low, close = (float(bar[k]) for k in ("open", "high", "low", "close"))
                volume = float(bar["volume"])
            except (KeyError, TypeError, ValueError):
                skipped += 1
                continue
            spread_cents = statistics.median(group) * 100.0
            if (not all(math.isfinite(x) for x in (o, h, low, close, volume, spread_cents))
                    or min(o, h, low, close) <= 0 or spread_cents <= 0):
                skipped += 1
                continue
            fh.write(f"{stamp.strftime('%Y-%m-%d %H:%M:%S')},{o:.10g},{h:.10g},"
                     f"{low:.10g},{close:.10g},{volume:.10g},{spread_cents:.6f}\n")
            written += 1

    return {"quotes": quote_count, "bars_seen": len(source_bars),
            "bars_written": written, "bars_skipped_no_valid_spread_or_data": skipped,
            "output": str(output)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Export locally captured MT5 data for research.")
    parser.add_argument("--directory", default=str(DEFAULT_DIR),
                        help="capture directory (default: data/research_capture)")
    parser.add_argument("--output", default=str(ROOT / "data" / "GOLD_M5_CAPTURED.csv"),
                        help="canonical CSV path to create")
    args = parser.parse_args(argv)
    directory = Path(args.directory)
    result = export_canonical(directory / "bars.jsonl", directory / "quotes.jsonl", args.output)
    print("Prospective MT5 capture export (sampled spreads; not tick-complete)")
    for key, value in result.items():
        print(f"{key}: {value}")
    if result["bars_written"] == 0:
        print("No bars had a matching valid sampled spread; no performance evaluation is possible yet.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
