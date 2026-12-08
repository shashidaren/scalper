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
              "facts": {"vwap": 100, "candle_close_position": .8},
              "last_candle": {"open": 99.7, "close": 100},
              "quote": {"bid": 100, "ask": 100.05}}
    live = {"active": True, "connected": True, "quote_fresh": True,
            "market_data_stale": False}
    timing = consensus.entry_timing(result, [], live)
    assert timing["status"] == "BUY ENTRY WINDOW"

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
