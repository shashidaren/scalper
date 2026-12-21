from datetime import datetime

import pytest

from gold_bot import mt5_import


def test_parses_headerless_reverse_order_metaquotes_layout():
    text = """2025-01-02,12:10,2651.50,2652.50,2651.00,2652.00,150,15
2025-01-02,12:05,2650.50,2652.00,2650.00,2651.50,140,15
2025-01-02,12:00,2650.00,2651.00,2649.50,2650.50,123,15
"""
    result = mt5_import.parse_export(text, timezone_name="UTC", point_size=0.01)
    assert result["report"]["header_mode"] == "inferred 8-column MT5 order"
    assert result["report"]["out_of_order_rows_sorted"] == 2
    assert result["report"]["source_order"] == "reverse chronological (sorted for replay)"
    assert result["bars"][0]["time"] == datetime(2025, 1, 2, 12, 0)
    assert result["bars"][-1]["time"] == datetime(2025, 1, 2, 12, 10)
    assert result["bars"][0]["volume"] == 123
    assert result["bars"][0]["spread"] == pytest.approx(0.15)
    assert result["report"]["spread_median_price"] == pytest.approx(0.15)
    assert result["report"]["volume_median"] == 140


def test_parses_common_mt5_date_time_export_and_normalizes_timezone():
    text = """Date,Time,Open,High,Low,Close,Tick Volume,Spread
2025.01.02,12:00,2650.00,2651.00,2649.50,2650.50,123,30
2025.01.02,12:05,2650.50,2652.00,2650.00,2651.50,140,32
2025.01.02,12:10,2651.50,2652.50,2651.00,2652.00,150,31
"""
    result = mt5_import.parse_export(text, timezone_name="+02:00", point_size=0.01)
    assert result["report"]["rows"] == 3
    assert result["bars"][0]["time"] == datetime(2025, 1, 2, 10, 0)
    assert result["bars"][0]["spread"] == pytest.approx(0.30)
    assert "2025-01-02 10:00:00" in result["csv_text"]
    assert result["report"]["interval_seconds"] == 300


def test_parses_semicolon_decimal_comma_and_defaults_missing_spread():
    text = """DATE;TIME;OPEN;HIGH;LOW;CLOSE;TICK VOLUME
02.01.2025;12:00;2650,00;2651,00;2649,50;2650,50;123
02.01.2025;12:05;2650,50;2652,00;2650,00;2651,50;140
02.01.2025;12:10;2651,50;2652,50;2651,00;2652,00;150
"""
    result = mt5_import.parse_export(text, timezone_name="UTC")
    assert result["bars"][0]["close"] == pytest.approx(2650.5)
    assert result["bars"][0]["spread"] == pytest.approx(0.30)
    assert result["report"]["spread_column"] is False


def test_requires_explicit_timezone_and_rejects_duplicate_timestamps():
    text = "Time,Open,High,Low,Close,Volume\n2025-01-02 12:00,1,2,0.5,1.5,10\n"
    with pytest.raises(mt5_import.ImportError, match="Specify the timezone"):
        mt5_import.parse_export(text)
    duplicate = """Time,Open,High,Low,Close,Volume
2025-01-02 12:00,2650,2651,2649,2650.5,10
2025-01-02 12:00,2650,2651,2649,2650.5,10
"""
    with pytest.raises(mt5_import.ImportError, match="Duplicate timestamp"):
        mt5_import.parse_export(duplicate, timezone_name="UTC")


def test_rejects_ambiguous_dst_wall_time():
    text = """Time,Open,High,Low,Close,Volume
2025-10-26 02:30,2650,2651,2649,2650.5,10
"""
    with pytest.raises(mt5_import.ImportError, match="ambiguous"):
        mt5_import.parse_export(text, timezone_name="Europe/Berlin")


def test_preserves_genuine_zero_spread_when_export_has_observed_spreads():
    text = """Date,Time,Open,High,Low,Close,Tick Volume,Spread
2025.01.02,12:00,2650.00,2651.00,2649.50,2650.50,123,20
2025.01.02,12:05,2650.50,2652.00,2650.00,2651.50,140,0
2025.01.02,12:10,2651.50,2652.50,2651.00,2652.00,150,25
"""
    result = mt5_import.parse_export(text, timezone_name="UTC", point_size=0.01)
    assert result["report"]["spread_observed"] is True
    assert result["bars"][1]["spread"] == 0.0
    assert "2025-01-02 12:05:00,2650.50000000,2652.00000000,2650.00000000,2651.50000000,140.00000000,0" in result["csv_text"]
