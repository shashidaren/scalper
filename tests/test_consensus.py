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


def test_consensus_is_anchored_to_requested_bar_not_future_data():
    bars = _bars()
    first = consensus.analyze(bars, 75)
    bars[76]["close"] = 9000
    bars[76]["high"] = 9001
    later = consensus.analyze(bars, 75)
    assert first == later
