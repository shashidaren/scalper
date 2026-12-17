from datetime import datetime, timedelta

from gold_bot import consensus_eval


def bar(i, *, high, low, close=None):
    close = close if close is not None else (high + low) / 2
    return {"time": datetime(2026, 1, 1) + timedelta(minutes=5 * i),
            "open": close, "high": high, "low": low, "close": close,
            "volume": 100, "spread": 20}


def test_fvg_context_uses_direction_and_current_index_only(monkeypatch):
    monkeypatch.setattr(consensus_eval, "_atr", lambda bars: 1.0)
    # Bar 0 high 101, bar 2 low 103 => bullish gap [101, 103].
    bars = [bar(0, high=101, low=99), bar(1, high=104, low=100),
            bar(2, high=105, low=103)]
    assert consensus_eval.fvg_confluence_at(bars, 2, "long") is True
    assert consensus_eval.fvg_confluence_at(bars, 2, "short") is False
    # A later bar fully fills the gap; it cannot influence the as-of index 2,
    # but the gap is correctly absent when evaluating index 3.
    bars.append(bar(3, high=104, low=100))
    assert consensus_eval.fvg_confluence_at(bars, 2, "long") is True
    assert consensus_eval.fvg_confluence_at(bars, 3, "long") is False


def test_fvg_context_detects_bearish_touch(monkeypatch):
    monkeypatch.setattr(consensus_eval, "_atr", lambda bars: 1.0)
    # Bar 0 low 99 and bar 2 high 97 => bearish gap [97, 99].
    bars = [bar(0, high=101, low=99), bar(1, high=100, low=96),
            bar(2, high=97, low=95)]
    assert consensus_eval.fvg_confluence_at(bars, 2, "short") is True
    assert consensus_eval.fvg_confluence_at(bars, 2, "long") is False
