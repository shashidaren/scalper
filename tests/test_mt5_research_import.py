"""Tests for the MT5 export -> research CSV converter (the gate before choch_eval)."""
from datetime import datetime, timedelta

import pytest

from gold_bot import mt5_import, mt5_research_import

START = datetime(2026, 5, 4, 0, 0)          # a Monday
HEADER = "Date,Time,Open,High,Low,Close,Tick Volume,Spread"


def _export(minutes=5, days=3, spread=30, spread_column=True, start=START):
    rows = days * (24 * 60 // minutes)
    lines = [HEADER]
    for i in range(rows):
        stamp = start + timedelta(minutes=minutes * i)
        o = 4000 + (i % 7) * 0.3
        values = [f"{stamp:%Y.%m.%d}", f"{stamp:%H:%M}", f"{o:.2f}",
                  f"{o + 0.4:.2f}", f"{o - 0.4:.2f}", f"{o + 0.1:.2f}", "100"]
        if spread_column:
            values.append(str(spread))
        lines.append(",".join(values))
    return "\n".join(lines) + "\n"


def _write(tmp_path, text, name="export.csv"):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_a_real_spread_column_is_required_and_a_zero_column_is_refused(tmp_path, capsys):
    path = _write(tmp_path, _export(spread=0))
    out = tmp_path / "canonical.csv"
    code = mt5_research_import.prepare(path, out, timezone_name="UTC")
    assert code == 3
    assert not out.exists()
    assert "no observed spread" in capsys.readouterr().err


def test_a_missing_spread_column_is_refused(tmp_path, capsys):
    path = _write(tmp_path, _export(spread_column=False))
    out = tmp_path / "canonical.csv"
    assert mt5_research_import.prepare(path, out, timezone_name="UTC") == 3
    assert not out.exists()
    assert "no observed spread" in capsys.readouterr().err


def test_a_good_export_converts_and_loads_in_the_evaluator(tmp_path, capsys):
    path = _write(tmp_path, _export(days=45))
    out = tmp_path / "canonical.csv"
    code = mt5_research_import.prepare(path, out, timezone_name="UTC",
                                       holdout_start="2026-05-25")
    assert code == 0
    assert out.exists()
    bars = mt5_research_import.load_research_bars(out)
    assert len(bars) == 45 * 288
    # 30 points at $0.01 = $0.30, stored canonically as 30
    assert bars[0]["spread"] == pytest.approx(0.30)
    printed = capsys.readouterr().out
    assert "wrote" in printed and "choch_eval --csv" in printed
    assert "history before holdout 21 days" in printed


def test_non_m5_exports_are_refused(tmp_path, capsys):
    path = _write(tmp_path, _export(minutes=1))
    out = tmp_path / "canonical.csv"
    assert mt5_research_import.prepare(path, out, timezone_name="UTC") == 3
    assert not out.exists()
    assert "M5-only" in capsys.readouterr().err


def test_a_holdout_outside_the_range_is_refused(tmp_path, capsys):
    path = _write(tmp_path, _export())
    out = tmp_path / "canonical.csv"
    # the file spans ~3 days, so no date can satisfy a 20-day warm-up
    assert mt5_research_import.prepare(path, out, timezone_name="UTC",
                                       holdout_start="2026-05-05") == 4
    assert not out.exists()
    assert "warm-up" in capsys.readouterr().err


def test_existing_output_is_not_overwritten_without_force(tmp_path, capsys):
    path = _write(tmp_path, _export())
    out = tmp_path / "canonical.csv"
    out.write_text("precious\n")
    assert mt5_research_import.prepare(path, out, timezone_name="UTC") == 2
    assert out.read_text() == "precious\n"
    assert mt5_research_import.prepare(path, out, timezone_name="UTC", force=True) == 0
    assert out.read_text().startswith("time,open")


def test_missing_file_is_a_usage_error(tmp_path, capsys):
    assert mt5_research_import.prepare(tmp_path / "nope.csv", tmp_path / "o.csv",
                                       timezone_name="UTC") == 2
    assert "Cannot read" in capsys.readouterr().err


def test_timezone_is_required_by_the_cli(tmp_path):
    path = _write(tmp_path, _export())
    with pytest.raises(SystemExit):
        mt5_research_import.main([str(path)])


def test_parser_reports_synthesised_spreads_mt5_import():
    """The parser must say when it invented $0.30, even though it still writes it."""
    text = _export(spread=0)
    report = mt5_import.parse_export(text, timezone_name="UTC")["report"]
    assert report["spread_column"] is True
    assert report["spread_observed"] is False
    assert "every value is zero" in report["spread_assumption"]

    real = mt5_import.parse_export(_export(), timezone_name="UTC")["report"]
    assert real["spread_observed"] is True
    assert real["spread_median_price"] == pytest.approx(0.30)


def test_tz_aware_holdout_start_is_normalized_to_utc(tmp_path):
    src = _write(tmp_path, _export(days=3))
    out = tmp_path / "out.csv"
    code = mt5_research_import.prepare(
        src, out, timezone_name="UTC", holdout_start="2026-01-01T00:00:00Z")
    assert code == 4  # refused honestly for short span, never crashes with TypeError
