from datetime import datetime, timedelta

from gold_bot import consensus


def _bars(n=100):
    start = datetime(2026, 8, 24, 9, 30)
    rows = []
    for i in range(n):
        close = 4000 + i * 0.35
        rows.append({
            "time": start + timedelta(minutes=5 * i),
            "open": close - 0.08, "high": close + 0.18,
            "low": close - 0.20, "close": close,
            "volume": 100 + (i % 5), "spread": 0.30,
        })
    return rows


def test_consensus_needs_warmup_bars():
    result = consensus.analyze(_bars(25), 24)
    assert result["ready"] is False
    assert "Need 60" in result["reason"]


def test_consensus_aggregates_seven_votes_and_emits_three_targets():
    bars = _bars()
    result = consensus.analyze(bars, len(bars) - 1)
    assert result["ready"] is True
    assert len(result["votes"]) == 7
    assert {v["vote"] for v in result["votes"]} <= {"BUY", "SELL", "NEUTRAL"}
    assert result["buy_votes"] + result["sell_votes"] + result["neutral_votes"] == 7
    assert result["majority_required"] == 4
    assert result["indication"] == "BUY"
    assert result["levels"]["side"] == "long"
    assert len(result["levels"]["targets"]) == 3
    assert result["levels"]["stop"] < result["levels"]["entry"]
    assert result["levels"]["targets"] == sorted(result["levels"]["targets"])
    assert result["levels"]["status"] == "consensus"
    assert result["facts"]["ema20"] > result["facts"]["ema50"]
    assert result["facts"]["relative_volume"] > 0


def test_live_quote_is_used_as_directional_entry_reference():
    bars = _bars()
    close = bars[-1]["close"]
    result = consensus.analyze(bars, len(bars) - 1,
                               quote={"bid": close - .02, "ask": close + .02})
    assert result["levels"]["side"] == "long"
    assert result["levels"]["entry"] == round(close + .02, 2)
    assert result["quote"]["ask"] == close + .02


def test_entry_timing_never_opens_window_without_live_data():
    result = {"ready": True, "indication": "BUY", "buy_votes": 5,
              "sell_votes": 1, "atr": 1, "facts": {},
              "last_candle": {}, "quote": {}}
    timing = consensus.entry_timing(result, [],
                                    {"active": False, "connected": False})
    assert timing["status"] == "NO TRADE"


def test_entry_timing_requires_confirmation_spread_and_fresh_feed():
    result = {"ready": True, "indication": "BUY", "buy_votes": 5,
              "sell_votes": 1, "atr": 1,
              "facts": {"vwap": 100, "candle_close_position": .8,
                        "trend_1h": {"bars": 50, "direction": "neutral"}},
              "last_candle": {"open": 99.7, "close": 100},
              "quote": {"bid": 100, "ask": 100.05}}
    live = {"active": True, "connected": True, "quote_fresh": True,
            "market_data_stale": False}
    timing = consensus.entry_timing(result, [], live)
    assert timing["status"] == "WAIT — RISK NOT VERIFIED"
    assert timing["side"] == "BUY"
    assert timing["technical_checks_passed"] is True
    assert "cannot verify your account equity" in timing["reason"]

    result["quote"]["ask"] = 100.5
    timing = consensus.entry_timing(result, [], live)
    assert timing["status"] == "WAIT — SPREAD"

    result["quote"]["ask"] = 100.05
    result["facts"]["candle_close_position"] = .4
    timing = consensus.entry_timing(result, [], live)
    assert timing["status"] == "WAIT — BUY CONFIRMATION"


def test_consensus_is_anchored_to_requested_bar_not_future_data():
    bars = _bars()
    first = consensus.analyze(bars, 75)
    bars[76]["close"] = 9000
    bars[76]["high"] = 9001
    later = consensus.analyze(bars, 75)
    assert first == later


def test_higher_timeframe_excludes_developing_and_incomplete_buckets():
    bars = _bars(42)  # 09:30 to 12:55; 09:00 hour is partial
    full = consensus._aggregate(bars, 60)
    assert [b['time'].hour for b in full] == [10, 11, 12]
    assert full[-1]['close'] == bars[-1]['close']
    # 12:55 constituent is absent: last hour is still forming.
    developing = consensus._aggregate(bars[:-1], 60)
    assert [b['time'].hour for b in developing] == [10, 11]
    # A missing constituent inside a prior hour invalidates that bucket.
    gap = [b for b in bars if b['time'].hour != 11 or b['time'].minute != 25]
    assert [b['time'].hour for b in consensus._aggregate(gap, 60)] == [10, 12]
    assert all(b['time'].minute in (0, 15, 30, 45) for b in consensus._aggregate(bars, 15))


def test_entry_timing_waits_for_reliable_closed_h1():
    result = {'ready': True, 'indication': 'BUY', 'buy_votes': 5, 'sell_votes': 1,
              'atr': 1, 'facts': {'vwap': 100, 'candle_close_position': .8,
                                  'trend_1h': {'bars': 49, 'direction': 'unknown'}},
              'last_candle': {'open': 99.7, 'close': 100},
              'quote': {'bid': 100, 'ask': 100.05}}
    live = {'active': True, 'connected': True, 'quote_fresh': True, 'market_data_stale': False}
    assert consensus.entry_timing(result, [], live)['status'] == 'WAIT — 1H HISTORY'
    result['facts']['trend_1h'] = {'bars': 50, 'direction': 'bearish'}
    assert consensus.entry_timing(result, [], live)['status'] == 'WAIT — 1H CONFLICT'


def test_most_recent_closed_h1_gap_is_not_silently_replaced_by_old_trend():
    bars = _bars(12 * 60)
    trend = consensus._timeframe_trend(bars, 60)
    assert trend['direction'] != 'unknown'
    last_hour = (bars[-1]['time'] + timedelta(minutes=5)).replace(minute=0)
    missing = last_hour - timedelta(minutes=30)
    bars = [b for b in bars if b['time'] != missing]
    trend = consensus._timeframe_trend(bars, 60)
    assert trend['direction'] == 'unknown' and 'incomplete' in trend['reason']


def test_levels_anchor_stop_to_confirmed_structure_swing():
    from gold_bot import engine
    bars = engine.load_bars()
    # Find a bar where the plan uses a structure swing.
    found = None
    for i in range(200, len(bars)):
        result = consensus.analyze(bars, i)
        levels = result.get("levels")
        if not levels:
            continue
        if "structure swing" in levels.get("sl_source", ""):
            found = (i, result)
            break
    assert found, "expected at least one bar where structure swing anchors SL"
    i, result = found
    levels = result["levels"]
    assert "structure swing" in levels["sl_source"]
    assert len(levels["targets"]) == 3
    if levels["side"] == "long":
        assert levels["stop"] < levels["entry"]
        assert levels["targets"] == sorted(levels["targets"])
    else:
        assert levels["stop"] > levels["entry"]
        assert levels["targets"] == sorted(levels["targets"], reverse=True)
    # Structure TP anchoring is used when available (at least one target may be structure).
    assert isinstance(levels.get("tp_sources"), list)
    assert len(levels["tp_sources"]) == 3


def test_levels_fall_back_without_structure_swings():
    # Smooth uptrend: no confirmed swing pivots -> original fallback.
    bars = _bars()
    result = consensus.analyze(bars, len(bars) - 1)
    levels = result["levels"]
    assert levels["sl_source"] == "recent swing"
    assert len(levels["targets"]) == 3
    assert levels["targets"] == sorted(levels["targets"])
