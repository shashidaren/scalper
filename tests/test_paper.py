from datetime import datetime

from paper_trading import engine


def _bars(spec):
    """spec: list of (o, h, l, c) -> bar dicts, 5 minutes apart from 09:30."""
    out = []
    for i, (o, h, l, c) in enumerate(spec):
        mins = 30 + i * 5
        out.append({
            "time": datetime(2026, 8, 24, 9 + mins // 60, mins % 60),
            "open": o, "high": h, "low": l, "close": c,
            "volume": 100.0, "spread": 0.30,
        })
    return out


def _flatish(n=30, price=4000.0):
    return [(price, price + 1, price - 1, price) for _ in range(n)]


def test_market_fill_pays_spread():
    bars = _bars(_flatish(5))
    br = engine.Broker(bars, balance=10_000)
    br.step(1)
    ev = br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    assert ev[0]["kind"] == "open"
    assert br.position.entry == 4000.15          # close + spread/2


def test_stop_hit_realizes_planned_loss():
    # bar 2 crashes through the stop
    bars = _bars([(4000, 4001, 3999, 4000),
                  (4000, 4001, 3999, 4000),
                  (4000, 4001, 3990, 3991)])
    br = engine.Broker(bars, balance=10_000, risk_pct=1.0)
    br.step(1)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    qty = br.position.qty                     # $100 / $5.15-ish risk
    br.step(1)                                # flat bar, nothing happens
    br.step(1)                                # crash bar -> stop
    assert br.position is None
    t = br.trades[-1]
    assert t.how == "stop"
    assert t.pnl < 0
    assert abs(t.pnl - (t.exit - t.entry) * t.qty) < 0.01
    assert t.r < 0 and t.r > -1.5              # slippage only, not a disaster
    assert qty >= 0.1


def test_partial_at_t1_then_breakeven_then_t2():
    bars = _bars([
        (4000, 4001, 3999, 4000),   # 0: open here
        (4000, 4008, 3999, 4007),   # 1: blasts through t1
        (4007, 4014, 4006, 4013),   # 2: reaches t2
    ])
    br = engine.Broker(bars, balance=10_000, risk_pct=1.0)
    br.step(1)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    qty0 = br.position.qty
    br.step(1)
    p = br.position
    assert p is not None and p.took_t1
    assert p.qty < qty0                        # half came off
    assert p.stop == p.entry                   # stop moved to breakeven
    assert len(br.trades) == 1 and br.trades[0].how == "t1"
    br.step(1)
    assert br.position is None
    assert br.trades[-1].how == "t2"
    assert br.stats()["trades"] == 2
    assert br.stats()["wins"] >= 1


def test_manual_close_and_stats():
    bars = _bars([(4000, 4001, 3999, 4000)] * 5)
    br = engine.Broker(bars, balance=10_000)
    br.step(1)
    br.open("short", stop=4005.0, targets=[3992.5, 3987.5])
    br.step(2)
    br.close()
    t = br.trades[-1]
    assert t.how == "manual"
    s = br.stats()
    assert s["trades"] == 1
    assert s["balance"] == round(10_000 + t.pnl, 2)
    assert s["equity"] == s["balance"]
    assert s["max_dd_pct"] >= 0


def test_gap_through_stop_fills_at_open():
    bars = _bars([(4000, 4001, 3999, 4000),
                  (3990, 3991, 3988, 3989)])    # opens below the stop
    br = engine.Broker(bars, balance=10_000)
    br.step(1)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    br.step(1)
    t = br.trades[-1]
    assert t.how == "stop"
    assert t.exit < 3995.0                     # gap: filled at the open, worse


def test_reset_returns_to_start():
    bars = _bars(_flatish(6))
    br = engine.Broker(bars)
    br.step(3)
    br.open("long", stop=3995.0, targets=[4007.5, 4012.5])
    br.step(2)
    br.reset()
    assert br.i == -1 and br.position is None
    assert br.trades == [] and br.balance == 10_000
    assert br.equity_curve == []


def test_double_open_is_rejected():
    bars = _bars(_flatish(4))
    br = engine.Broker(bars)
    br.step(1)
    br.open("long", stop=3995.0)
    ev = br.open("short", stop=4005.0)
    assert ev[0]["kind"] == "error"


def test_state_serializes_with_open_trade(tmp_path):
    """Regression: server payload must work once dataclass trades exist."""
    from paper_trading.server import Desk
    csv = tmp_path / "g.csv"
    csv.write_text(
        "time,open,high,low,close,tick_volume,spread\n" +
        "".join(f"2026-08-24 09:{30 + i * 5 // 60:02d}:{i * 5 % 60:02d},"
                f"4000,4001,3999,4000,100,30\n" for i in range(8)))
    desk = Desk(str(csv), balance=10_000, risk_pct=1.0)
    desk.control({"action": "step", "value": 2})
    desk.order({"side": "buy", "stop": 3995.0, "targets": [4007.5, 4012.5]})
    desk.control({"action": "step", "value": 4})
    desk.order({"action": "close"})
    st = desk.state()
    assert st["trades"], "a closed trade must appear in the payload"
    assert {"side", "pnl", "r", "how"} <= set(st["trades"][0])
    assert st["stats"]["trades"] == 1


def test_short_side_stop_distance_and_size():
    """Shorts must size on (stop - entry), not (entry + stop)."""
    bars = _bars([(4000, 4001, 3999, 4000)] * 6)
    br = engine.Broker(bars, balance=10_000, risk_pct=1.0)
    br.step(1)
    br.open("short", stop=4005.0, targets=[3992.5, 3987.5])
    p = br.position
    dist = p.stop0 - p.entry                       # 4005 - 3999.85 = 5.15
    assert 4 < dist < 6, dist
    assert p.qty == engine.size_ounces(10_000, 1.0, dist)
    assert p.qty > 1.0, "short must not collapse to the 0.1 oz minimum"
    assert p.entry > p.t1 > p.t2                   # targets on the profit side


def test_bad_stop_is_surfaced_as_error():
    bars = _bars(_flatish(4))
    br = engine.Broker(bars)
    br.step(1)
    ev = br.open("long", stop=4100.0)              # stop above a long entry
    assert ev[0]["kind"] == "error"
    assert br.position is None
