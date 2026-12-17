from datetime import datetime, timedelta, timezone

from gold_bot.research_capture import ResearchCapture, export_canonical


def test_capture_persists_only_market_quotes_and_new_bars(tmp_path):
    capture = ResearchCapture(tmp_path / "capture")
    t = datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc)
    bar = {"time": datetime(2026, 12, 17, 5, 20), "open": 100.0,
           "high": 101.0, "low": 99.0, "close": 100.5, "volume": 12.0,
           "spread": 0.0}
    first = capture.record(
        symbol="GOLD", received_at=t, quote_time=t, bid=100.0, ask=100.2,
        bars=[bar])
    assert first["quote_saved"] is True
    assert first["bars_saved"] == 1
    # Poll repeats the same tick and bar; neither is duplicated.
    second = capture.record(
        symbol="GOLD", received_at=t + timedelta(seconds=30), quote_time=t,
        bid=100.0, ask=100.2, bars=[bar])
    assert second["quote_saved"] is False
    assert second["bars_saved"] == 0
    quote_lines = (tmp_path / "capture" / "quotes.jsonl").read_text().splitlines()
    bar_lines = (tmp_path / "capture" / "bars.jsonl").read_text().splitlines()
    assert len(quote_lines) == len(bar_lines) == 1
    assert "token" not in quote_lines[0].lower()
    assert "balance" not in quote_lines[0].lower()


def test_export_uses_median_sampled_spread_and_omits_missing_buckets(tmp_path):
    directory = tmp_path / "capture"
    capture = ResearchCapture(directory)
    start = datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc)
    bar1 = {"time": datetime(2026, 12, 17, 5, 20), "open": 100,
            "high": 101, "low": 99, "close": 100.5, "volume": 22}
    bar2 = {"time": datetime(2026, 12, 17, 5, 25), "open": 100.5,
            "high": 102, "low": 100, "close": 101, "volume": 25}
    for sec, spread in ((5, .20), (30, .40), (55, .30)):
        stamp = start + timedelta(seconds=sec)
        capture.record(symbol="GOLD", received_at=stamp, quote_time=stamp,
                       bid=100.0, ask=100.0 + spread, bars=[bar1, bar2])
    out = tmp_path / "captured.csv"
    report = export_canonical(directory / "bars.jsonl", directory / "quotes.jsonl", out)
    rows = out.read_text().splitlines()
    assert report["quotes"] == 3
    assert report["bars_written"] == 1
    assert report["bars_skipped_no_valid_spread_or_data"] == 1
    assert len(rows) == 2
    # Median spread is $0.30; canonical evaluator format stores cents ($0.30 -> 30).
    assert rows[1].endswith(",30.000000")


def test_stale_quotes_are_not_saved(tmp_path):
    capture = ResearchCapture(tmp_path / "capture")
    now = datetime(2026, 12, 17, 5, 20, tzinfo=timezone.utc)
    result = capture.record(
        symbol="GOLD", received_at=now, quote_time=now - timedelta(minutes=10),
        bid=100.0, ask=100.2, bars=[])
    assert result["quote_saved"] is False
    assert not (tmp_path / "capture" / "quotes.jsonl").exists()
