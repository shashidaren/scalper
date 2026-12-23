"""The Scalp range tab and its test must agree, and neither may see the future."""
import json
import math
import random
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from gold_bot import range_eval as E, scalp_range as R, server
from gold_bot.rule_eval import Market
from tests.test_server import _fresh_snapshot, _get, _post, _serve

READY = {"ready": True}


def _wave(n=90, half=5.0, start=datetime(2026, 12, 22, 9), period=20):
    """Price swinging between 4000 - half and 4000 + half."""
    p = [4000 + half * math.sin(2 * math.pi * i / period) for i in range(n + 1)]
    return [{"time": start + timedelta(minutes=i), "open": a, "close": b, "volume": 9.0,
             "high": max(a, b), "low": min(a, b), "spread": 0.5}
            for i, (a, b) in enumerate(zip(p, p[1:]))]


def _quote(bid, age=5):
    return {"bid": bid, "ask": bid + 0.5, "quote_age_seconds": age}


@pytest.mark.parametrize("bid, state", [
    (3995.5, "near_bottom"), (4000, "middle"), (4004.5, "near_top"),
    (4006, "broken"), (3994, "broken")])
def test_position_in_the_range(bid, state):
    out = R.read(_wave(), _quote(bid), READY)
    assert out["state"] == state
    assert bool(out["plans"]) == (state != "broken")


def test_levels_and_costs_add_up():
    out = R.read(_wave(), _quote(4000), READY, (3995, 4005))
    buy, sell = out["plans"]
    assert (buy["from"], buy["to"], buy["stop"], buy["target"]) == (3995, 3997, 3993, 4000)
    assert (sell["from"], sell["to"], sell["stop"], sell["target"]) == (4003, 4005, 4007, 4000)
    assert out["range"]["cost"] == pytest.approx(0.6)
    assert (buy["win"], buy["lose"]) == (pytest.approx(3.4), pytest.approx(3.6))
    assert buy["break_even"] == pytest.approx(3.6 / 7)
    # `needed` is the width at which the verdict changes.
    assert out["range"]["needed"] == pytest.approx(7.5)
    assert R.wide_enough(7.51, 0.5) and not R.wide_enough(7.49, 0.5)


def test_reasons_to_skip():
    assert R.read(_wave(half=2), _quote(4000), READY)["state"] == "too_narrow"
    trend = [{**b, **{k: b[k] + i for k in ("open", "high", "low", "close")}}
             for i, b in enumerate(_wave())]
    out = R.read(trend, _quote(trend[-1]["close"]), READY)
    assert out["state"] == "no_range" and not out["plans"]


def test_no_price_without_a_current_feed():
    for status, m1, bars in ((_quote(4000, age=46), READY, _wave()),
                             ({}, {"ready": False, "reason": "stale"}, [])):
        out = R.read(bars, status, m1, (3995, 4005))
        assert out["state"] == "waiting" and out["reason"]
        assert out["bid"] is None and out["range"] is None and not out["plans"]
    gap = _wave()
    for b in gap[:60]:
        b["time"] -= timedelta(hours=1)
    assert R.read(gap, _quote(4000), READY)["state"] == "waiting"
    assert R.read(_wave(30), _quote(4000), READY)["state"] == "waiting"


def test_own_range_is_checked():
    assert R.parse_range("", " ") is None
    assert R.parse_range("3,995", "4005.5") == (3995, 4005.5)
    for lo, hi in (("4005", "3995"), ("3995", ""), ("x", "4"), ("nan", "4"), ("1", "inf")):
        with pytest.raises(ValueError):
            R.parse_range(lo, hi)


def _walk(n=6000, pull=0.02):
    rng, p, out = random.Random(4), 4000.0, []
    for i in range(n):
        o, p = p, p + rng.gauss(0, 1.5) + (4000 - p) * pull
        out.append({"time": datetime(2026, 3, 2) + timedelta(minutes=i % 5000 + i // 5000 * 10080),
                    "open": o, "close": p, "high": max(o, p) + .3, "low": min(o, p) - .3,
                    "volume": 1.0, "spread": 0.5})
    return out


def test_entries_do_not_change_when_the_future_does():
    bars, cut = _walk(), 3000
    changed = bars[:cut] + [{**b, **{k: b[k] + 40 for k in ("open", "high", "low", "close")}}
                            for b in bars[cut:]]
    for window in E.WINDOWS:
        a, b = E.find(Market(bars), window), E.find(Market(changed), window)
        for step in E.STEPS:
            kept = [s for s in a[step] if s.i < cut]
            assert kept and kept == [s for s in b[step] if s.i < cut]


def test_the_page_would_show_every_tested_price_entry():
    bars = _walk()
    found = E.find(Market(bars), 60)["price"]
    assert {s.long for s in found} == {True, False}
    for s in found[::10]:
        out = R.read(bars[:s.i], _quote(bars[s.i]["close"]), READY)
        assert out["state"] == ("near_bottom" if s.long else "near_top")
        plan = out["plans"][0 if s.long else 1]
        assert (plan["stop"], plan["target"]) == (s.stop, s.target)


def test_tab_is_served_and_reads_live_candles(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "x" * 40)
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    httpd, base = _serve(tmp_path, autorun=False)
    api = lambda q="": json.loads(_get(base + "/api/scalp-range" + q)[2])
    try:
        body = _get(base + "/range")[2]
        assert "Not an entry signal" in body and "range.js" in body
        for page in ("/", "/chart", "/zones", "/today", "/simple", "/compare"):
            assert 'href="/range"' in _get(base + page)[2]
            assert f'href="{page}"' in body
        assert api()["state"] == "waiting"

        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        payload = _fresh_snapshot(80)
        payload["m1_bars"] = [
            {"time_server_epoch": int(b["time"].replace(tzinfo=timezone.utc).timestamp()),
             **{k: b[k] for k in ("open", "high", "low", "close")},
             "tick_volume": 9, "spread_points": 50}
            for b in _wave(start=(now - timedelta(minutes=90)).replace(tzinfo=None))]
        payload.update(bid=4000.0, ask=4000.5)
        assert _post(base + "/api/mt5/ingest", payload,
                     {"Authorization": "Bearer " + "x" * 40})[0] == 200
        out = api()
        assert out["state"] == "middle" and len(out["bars"]) == 90 and not out["own"]
        out = api("?lo=3999&hi=4001")
        assert out["state"] == "too_narrow" and out["own"]
        with pytest.raises(urllib.error.HTTPError) as bad:
            api("?lo=4001&hi=3999")
        assert bad.value.code == 400
    finally:
        httpd.shutdown()
