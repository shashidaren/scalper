from datetime import datetime

from gold_bot import engine


def _bars(spec, start=None):
    """spec: list of (o, h, l, c) -> bar dicts, 5 minutes apart from 09:30."""
    start = start or datetime(2026, 8, 24, 9, 30)   # a Monday
    out = []
    for i, (o, h, l, c) in enumerate(spec):
        from datetime import timedelta
        out.append({
            "time": start + timedelta(minutes=5 * i),
            "open": o, "high": h, "low": l, "close": c,
            "volume": 100.0, "spread": 0.30,
        })
    return out


def _flatish(n=30, price=4000.0):
    return [(price, price + 1, price - 1, price) for _ in range(n)]


def test_default_balance_is_200_dummy():
    bars = _bars(_flatish(5))
    br = engine.Broker(bars)
    assert br.balance0 == 200.0 and br.balance == 200.0
    assert br.auto is True and br.threshold == 70 and br.risk_pct == 1.0


def test_market_fill_pays_spread():
    bars = _bars(_flatish(5))
    br = engine.Broker(bars)
    br.step(1)
    ev = br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    assert ev[0]["kind"] == "open"
    assert br.position.entry == 4000.15          # close + spread/2


def test_stop_hit_realizes_planned_loss():
    bars = _bars([(4000, 4001, 3999, 4000),
                  (4000, 4001, 3999, 4000),
                  (4000, 4001, 3990, 3991)])
    br = engine.Broker(bars, risk_pct=1.0)
    br.step(1)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    br.step(1)                                   # flat bar
    br.step(1)                                   # crash bar -> stop
    assert br.position is None
    t = br.trades[-1]
    assert t.how == "stop" and t.pnl < 0 and t.r < 0 and t.r > -1.5
    assert abs(t.pnl - (t.exit - t.entry) * t.qty) < 0.01


def test_partial_at_t1_then_breakeven_then_t2_is_one_trade():
    """Partials are legs of ONE position -> one W/L record."""
    bars = _bars([(4000, 4001, 3999, 4000),
                  (4000, 4008, 3999, 4007),       # through t1
                  (4007, 4014, 4006, 4013)])      # through t2
    br = engine.Broker(bars)
    br.step(1)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    qty0 = br.position.qty
    br.step(1)
    p = br.position
    assert p is not None and p.took_t1 and p.qty < qty0
    assert p.stop == p.entry                     # breakeven on runner
    assert br.trades == []                       # not closed yet
    br.step(1)
    assert br.position is None
    assert len(br.trades) == 1                   # ONE trade, two legs
    t = br.trades[-1]
    assert t.how == "t2" and t.legs == 2 and t.took_t1
    s = br.stats()
    assert s["trades"] == 1 and s["wins"] == 1 and s["win_rate"] == 100.0


def test_t1_then_breakeven_stop_is_a_win_not_a_loss():
    bars = _bars([(4000, 4001, 3999, 4000),
                  (4000, 4008, 3999, 4007),       # t1 hit
                  (4007, 4008, 3999, 4000)])      # back to entry -> BE stop
    br = engine.Broker(bars)
    br.step(1)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    br.step(2)
    assert br.position is None
    t = br.trades[-1]
    assert t.pnl > 0                             # banked T1, scratched runner
    assert br.stats()["wins"] == 1 and br.stats()["losses"] == 0


def test_manual_close_and_stats():
    bars = _bars([(4000, 4001, 3999, 4000)] * 5)
    br = engine.Broker(bars)
    br.step(1)
    br.open("short", stop=4005.0, targets=[3992.5, 3987.5])
    br.step(2)
    br.close()
    t = br.trades[-1]
    assert t.how == "manual"
    s = br.stats()
    assert s["trades"] == 1
    assert s["balance"] == round(200.0 + t.pnl, 2)
    assert s["equity"] == s["balance"]


def test_gap_through_stop_fills_at_open():
    bars = _bars([(4000, 4001, 3999, 4000),
                  (3990, 3991, 3988, 3989)])
    br = engine.Broker(bars)
    br.step(1)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    br.step(1)
    t = br.trades[-1]
    assert t.how == "stop" and t.exit < 3995.0


def test_weekend_flat_closes_position_friday_evening():
    # Friday 2026-08-28 19:55 -> next bar 20:00 UTC: bot must be flat
    bars = _bars([(4000, 4001, 3999, 4000)] * 4,
                 start=datetime(2026, 8, 28, 19, 45))
    br = engine.Broker(bars)
    br.step(1)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    br.step(3)                                   # crosses 20:00 Friday
    assert br.position is None
    assert br.trades[-1].how == "weekend"
    assert engine.weekend_blocked(datetime(2026, 8, 28, 20, 0))
    assert engine.weekend_blocked(datetime(2026, 8, 29, 12, 0))   # Sat
    assert not engine.weekend_blocked(datetime(2026, 8, 31, 9, 0))  # Mon


def test_daily_loss_limit_blocks_entries():
    bars = _bars(_flatish(10))
    br = engine.Broker(bars)
    br.step(1)
    br._day_pnl["2026-08-24"] = -7.0             # -3.5% of $200
    assert br.blocked_reason() is not None
    assert "daily loss limit" in br.blocked_reason()


def test_reset_returns_to_start():
    bars = _bars(_flatish(6))
    br = engine.Broker(bars)
    br.step(3)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    br.step(2)
    br.reset()
    assert br.i == -1 and br.position is None
    assert br.trades == [] and br.balance == 200.0
    assert br.equity_curve == []


def test_double_open_is_rejected():
    bars = _bars(_flatish(4))
    br = engine.Broker(bars)
    br.step(1)
    br.open("long", stop=3995.0)
    ev = br.open("short", stop=4005.0)
    assert ev[0]["kind"] == "error"


def test_short_side_stop_distance_and_size():
    bars = _bars([(4000, 4001, 3999, 4000)] * 6)
    br = engine.Broker(bars)
    br.step(1)
    br.open("short", stop=4005.0, targets=[3992.5, 3987.5])
    p = br.position
    dist = p.stop0 - p.entry
    assert 4 < dist < 6, dist
    assert p.qty == engine.size_ounces(200.0, 1.0, dist)
    assert p.entry > p.t1 > p.t2


def test_bad_stop_is_surfaced_as_error():
    bars = _bars(_flatish(4))
    br = engine.Broker(bars)
    br.step(1)
    ev = br.open("long", stop=4100.0)
    assert ev[0]["kind"] == "error"
    assert br.position is None


def test_state_serializes_with_open_trade(tmp_path):
    from gold_bot.server import Desk
    from datetime import timedelta
    base = datetime(2026, 8, 24, 9, 30)
    csv = tmp_path / "g.csv"
    csv.write_text(
        "time,open,high,low,close,tick_volume,spread\n" +
        "".join(f"{base + timedelta(minutes=5 * i):%Y-%m-%d %H:%M:%S},"
                f"4000,4001,3999,4000,100,30\n" for i in range(8)))
    desk = Desk(str(csv), balance=200.0, risk_pct=1.0)
    desk.control({"action": "step", "value": 2})
    desk.order({"side": "buy", "stop": 3995.0, "targets": [4007.5, 4012.5]})
    desk.control({"action": "step", "value": 4})
    desk.order({"action": "close"})
    st = desk.state()
    assert st["trades"], "a closed trade must appear in the payload"
    assert {"side", "pnl", "r", "how"} <= set(st["trades"][0])
    assert st["stats"]["trades"] == 1
    assert st["cfg"]["balance0"] == 200.0
