"""Tests for higher-timeframe points of interest (POIs)."""
from datetime import datetime, timedelta

from gold_bot import poi


def _m5(start: datetime, closes: list[float]) -> list[dict]:
    rows = []
    previous = closes[0]
    for i, close in enumerate(closes):
        rows.append({"time": start + timedelta(minutes=5 * i),
                     "open": previous, "high": max(previous, close) + 0.5,
                     "low": min(previous, close) - 0.5, "close": close,
                     "volume": 100.0, "spread": 0.3})
        previous = close
    return rows


def _ramp(start: float, end: float, bars: int) -> list[float]:
    return [start + (end - start) * (i + 1) / bars for i in range(bars)]


def _gap_series(hours: int = 45) -> list[dict]:
    """Flat hour, then a rally that leaves an unfilled H1 imbalance.

    H1 bucket 09:00 closes around 4000 (high 4000.50); bucket 11:00 stays above
    4009.50, so the three-candle imbalance is [4000.50, 4009.50]. Price then
    keeps rising, so the gap is never filled.
    """
    start = datetime(2026, 1, 15, 9, 0)
    closes = [4000.0] * 12 + _ramp(4000, 4010, 12) + _ramp(4010, 4020, 12)
    closes += _ramp(4020, 4035, hours * 12 - len(closes))
    return _m5(start, closes)


# ------------------------------------------------------------- availability

def test_h1_is_reported_unavailable_rather_than_faked():
    start = datetime(2026, 1, 15, 9, 0)
    bars = _m5(start, [4000.0] * 100)          # 8 complete hours, 33 M15 buckets
    out = poi.build(bars, len(bars) - 1)
    missing = {row["tf"] for row in out["unavailable"]}
    assert "H1" in missing and "M15" not in missing
    assert "H1" not in out["atr"] or out["atr"]["H1"] is None
    assert out["ready"] is True                # M15 still works


def test_no_higher_timeframe_means_not_ready_with_a_reason():
    start = datetime(2026, 1, 15, 9, 0)
    bars = _m5(start, [4000.0] * 40)
    out = poi.build(bars, len(bars) - 1)
    assert out["ready"] is False and out["reason"]
    assert out["pois"] == []


# -------------------------------------------------------------------- POIs

def test_h1_imbalance_becomes_an_unmitigated_poi():
    bars = _gap_series()
    out = poi.build(bars, len(bars) - 1)
    gaps = [p for p in out["pois"]
            if p["tf"] == "H1" and p["kind"] == "fvg" and p["side"] == "bullish"]
    assert gaps, "expected the unfilled H1 imbalance to be a POI"
    gap = min(gaps, key=lambda p: p["lo"])
    assert gap["lo"] == 4000.5 and gap["hi"] == 4009.5
    assert gap["mitigation"] == "intact"
    assert gap["priority"] > 1 and gap["distance_atr"] is not None


def test_completed_sessions_and_prior_day_become_levels():
    bars = _gap_series()
    out = poi.build(bars, len(bars) - 1)
    kinds = {p["kind"] for p in out["pois"]}
    assert "session" in kinds
    assert out["levels"]["prior_day_low"] is not None
    assert out["levels"]["session_highs"]


def test_final_incomplete_bucket_never_shifts_the_h1_poi_set():
    bars = _gap_series()
    boundary = len(bars) - (len(bars) % 12)    # last complete hour
    before = poi.build(bars[:boundary], boundary - 1)
    # Three violent bars inside the *next*, still-unfinished H1 bucket.
    extra = _m5(bars[boundary - 1]["time"] + timedelta(minutes=5),
                [3900.0, 3950.0, 3980.0])
    after = poi.build(bars[:boundary] + extra, boundary + len(extra) - 1)
    h1_before = sorted(p["id"] for p in before["pois"] if p["tf"] == "H1")
    h1_after = sorted(p["id"] for p in after["pois"] if p["tf"] == "H1")
    assert h1_before == h1_after and h1_before


def test_poi_read_is_anchored_to_the_requested_index():
    bars = _gap_series()
    index = len(bars) - 20
    first = poi.build(bars, index)
    for bar in bars[index + 1:]:
        bar["high"], bar["low"], bar["close"] = 9999.0, 1.0, 9999.0
    assert poi.build(bars, index) == first


# ---------------------------------------------------------------- selection

def _fake(pid, side, lo, hi, mitigation="intact", priority=3, distance=0.0, age=0):
    return {"id": pid, "tf": "H1", "kind": "fvg", "side": side, "lo": lo, "hi": hi,
            "level": (lo + hi) / 2, "mitigation": mitigation, "priority": priority,
            "distance_atr": distance, "age_bars": age, "formed_at": "x"}


def test_best_picks_one_poi_per_side_and_skips_consumed_ones():
    pois = [_fake("far", "bullish", 1, 2, distance=2.0),
            _fake("near", "bullish", 3, 4, distance=0.2),
            _fake("gone", "bullish", 5, 6, mitigation="consumed", distance=0.0),
            _fake("bear", "bearish", 7, 8, distance=0.1)]
    assert poi.best(pois, "bullish", 100.0, 2.0)["id"] == "near"
    assert poi.best(pois, "bearish", 100.0, 2.0)["id"] == "bear"
    assert poi.best(pois, "bullish", 100.0, 2.0, max_distance_atr=0.1) is None


def test_best_returns_nothing_instead_of_inventing_a_location():
    assert poi.best([], "bullish", 100.0, 2.0) is None


def test_consumed_session_and_prior_day_levels_are_excluded_from_pois():
    bars = _gap_series()
    # Close strongly above all prior session highs on the last bar.
    bars[-1]["high"] = 4200.0
    bars[-1]["close"] = 4195.0
    out = poi.build(bars, len(bars) - 1)
    bearish_levels = [p for p in out["pois"]
                      if p["kind"] in ("session", "prior_day") and p["side"] == "bearish"]
    assert bearish_levels == []
    # Flat liquidity reference list stays intact.
    assert out["levels"]["session_highs"]


def test_truncation_keeps_newest_pois_not_oldest(monkeypatch):
    bars = _gap_series(hours=45)
    fake_gaps = [
        {"side": "bullish", "lo": 4000.0 + k, "hi": 4001.0 + k,
         "index": k, "time": datetime(2026, 1, 15, 0, 0) + timedelta(hours=k)}
        for k in range(12)
    ]
    monkeypatch.setattr(poi.structure, "fvgs", lambda *a, **kw: list(fake_gaps))
    monkeypatch.setattr(poi.structure, "order_blocks", lambda *a, **kw: [])
    monkeypatch.setattr(poi, "_zone_state", lambda *a, **kw: ("intact", None))
    out = poi.build(bars, len(bars) - 1, timeframes=(("H1", 60),))
    h1_fvgs = [p for p in out["pois"] if p["tf"] == "H1" and p["kind"] == "fvg"]
    assert len(h1_fvgs) == poi.MAX_POIS_PER_TF
    # Newest gaps have higher formed index (smaller age_bars).
    oldest_kept = max(p["age_bars"] for p in h1_fvgs)
    all_ages = sorted((len(poi.consensus.aggregate_closed(bars, 60)) - 1 - g["index"])
                      for g in fake_gaps)
    assert oldest_kept == all_ages[poi.MAX_POIS_PER_TF - 1]
