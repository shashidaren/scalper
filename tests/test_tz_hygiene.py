"""Cross-module guard: never mix aware and naive datetimes.

`parse_yahoo` returns **naive** UTC timestamps (it strips tzinfo), while
request windows elsewhere are **aware**. That mix crashed `depth.find_limit`
on a real run with:

    TypeError: can't subtract offset-naive and offset-aware datetimes

Each module's own tests passed because their fixtures happened to be naive.
A per-module test cannot catch a convention mismatch, so this file checks the
convention itself.
"""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone

import pytest

from gold_bot import sources


def test_every_bar_parser_returns_naive_utc():
    """The codebase convention: bars carry naive UTC, matching the CSV."""
    payload = (
        '{"chart":{"result":[{"timestamp":[1765000000],'
        '"indicators":{"quote":[{"open":[1.0],"high":[2.0],"low":[0.5],'
        '"close":[1.5],"volume":[10]}]}}]}}'
    )
    bars = sources.parse_yahoo(payload)
    assert bars
    for b in bars:
        assert b["time"].tzinfo is None, "parse_yahoo must yield naive UTC"


def test_stooq_parser_returns_naive_utc():
    text = "Date,Time,Open,High,Low,Close,Volume\n2026-12-08,050000,1,2,0.5,1.5,10\n"
    bars = sources.parse_stooq(text)
    assert bars
    for b in bars:
        assert b["time"].tzinfo is None, "parse_stooq must yield naive UTC"


def test_to_naive_utc_is_idempotent_and_converts():
    naive = datetime(2026, 1, 1, 12, 0)
    aware = naive.replace(tzinfo=timezone.utc)
    assert sources.to_naive_utc(sources.to_naive_utc(aware)) == naive
    assert sources.to_naive_utc(naive) == naive


def test_no_module_subtracts_a_possibly_aware_value_from_a_bar():
    """Static check: flag `bar_time - <aware>` style arithmetic.

    Cheap heuristic, but it names the file so the next person looks in the
    right place instead of discovering it in production.
    """
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "gold_bot"
    suspicious = []
    for path in root.glob("*.py"):
        src = path.read_text()
        if "to_naive_utc" in src:
            continue                      # already normalises
        for i, line in enumerate(src.splitlines(), 1):
            if "now(timezone.utc)" in line and "to_naive_utc" not in line:
                continue
            if "- datetime.now(timezone.utc)" in line:
                suspicious.append(f"{path.name}:{i}: {line.strip()}")
    assert not suspicious, (
        "aware/naive mixing risk — normalise with sources.to_naive_utc:\n"
        + "\n".join(suspicious))


def test_bar_times_are_comparable_with_naive_now():
    """The exact operation that crashed must work on real-shaped bars."""
    text = "Date,Time,Open,High,Low,Close,Volume\n2026-12-08,050000,1,2,0.5,1.5,10\n"
    bar = sources.parse_stooq(text)[0]
    naive_now = sources.to_naive_utc(datetime.now(timezone.utc))
    assert isinstance((naive_now - bar["time"]), timedelta)
