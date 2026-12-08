import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from functools import partial

from gold_bot import engine, server


def _serve(tmp_path, autorun):
    p = tmp_path / "bars.csv"
    rows = ["time,open,high,low,close,tick_volume,spread"]
    from datetime import datetime, timedelta
    t0 = datetime(2026, 8, 24, 9, 30)
    for i in range(60):
        t = t0 + timedelta(minutes=5 * i)
        rows.append(f"{t:%Y-%m-%d %H:%M:%S},4000,4001,3999,4000,100,30")
    p.write_text("\n".join(rows) + "\n")
    server.Handler.desk = server.Desk(str(p), 200.0, 1.0, autorun=autorun)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0),
                                partial(server.Handler, directory=str(server.STATIC)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}"


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.headers.get("Content-Type"), r.read().decode()


def test_health_and_changelog_endpoints(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        code, ctype, body = _get(base + "/health")
        h = json.loads(body)
        assert code == 200 and h["ok"] is True and h["bars"] == 60
        assert "commit" in h["build"]
        code, ctype, body = _get(base + "/api/changelog")
        assert code == 200 and "markdown" in ctype and body.startswith("# ")
        code, _, body = _get(base + "/api/state")
        s = json.loads(body)
        assert s["build"]["commit"] and s["cfg"]["autorun"] is False
    finally:
        httpd.shutdown()


def test_consensus_page_and_endpoint(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        server.Handler.desk.broker.i = 59
        code, ctype, body = _get(base + "/api/consensus")
        result = json.loads(body)
        assert code == 200 and "application/json" in ctype
        assert result["ready"] is True and len(result["votes"]) == 7
        assert result["majority_required"] == 4
        code, ctype, body = _get(base + "/consensus")
        assert code == 200 and "text/html" in ctype
        assert "Gold consensus &amp; voting" in body
    finally:
        httpd.shutdown()


def test_autorun_replays_whole_dataset_without_clicks(tmp_path):
    import time
    httpd, base = _serve(tmp_path, autorun=True)
    try:
        for _ in range(50):
            h = json.loads(_get(base + "/health")[2])
            if not h["backtesting"] and h["idx"] == h["bars"] - 1:
                break
            time.sleep(0.1)
        assert h["idx"] == h["bars"] - 1
    finally:
        httpd.shutdown()


def _csv(path, n, start_min=0):
    from datetime import datetime, timedelta
    t0 = datetime(2026, 8, 24, 9, 30)
    rows = [] if path.exists() else ["time,open,high,low,close,tick_volume,spread"]
    for i in range(start_min, start_min + n):
        t = t0 + timedelta(minutes=5 * i)
        rows.append(f"{t:%Y-%m-%d %H:%M:%S},4000,4001,3999,4000,100,30")
    with open(path, "a") as f:
        f.write("\n".join(rows) + "\n")


def test_hot_load_appends_new_bars_and_keeps_trading(tmp_path):
    import time
    p = tmp_path / "bars.csv"
    _csv(p, 60)
    desk = server.Desk(str(p), 200.0, 1.0, autorun=False)
    desk.control({"action": "backtest"})
    for _ in range(50):
        if not desk.backtesting:
            break
        time.sleep(0.05)
    assert desk.broker.i == 59
    desk.broker.balance = 123.0            # ledger must survive the reload
    _csv(p, 10, start_min=60)              # data refresh appended 10 bars
    r = desk.reload_bars()
    assert r["added"] == 10 and len(desk.bars) == 70
    assert desk.broker.bars is desk.bars and desk.broker.balance == 123.0
    desk.broker.step(100)
    assert desk.broker.i == 69
    assert desk.data["reloads"] == 1 and desk.data["warning"] is None


def test_hot_load_refuses_rewritten_history(tmp_path):
    p = tmp_path / "bars.csv"
    _csv(p, 20)
    desk = server.Desk(str(p), 200.0, 1.0, autorun=False)
    p.unlink()
    _csv(p, 25, start_min=3)               # different first bar
    r = desk.reload_bars()
    assert r["added"] == 0 and "history changed" in r["warning"]
    assert len(desk.bars) == 20


# ---------------------------------------------- 2026-12-08: forming-candle guard
def test_hot_load_never_trades_the_forming_candle(tmp_path):
    """The live path: refresh writes a CSV whose last row is the candle still
    forming (an old refresh did exactly that). Loading/hot-loading it must
    not make the bot decide on an unfinished bar. Anchored to the wall clock,
    because "forming" is a statement about now."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0, tzinfo=None)
    this_bar = now - timedelta(minutes=now.minute % 5)   # the candle open now
    p = tmp_path / "bars.csv"
    rows = ["time,open,high,low,close,tick_volume,spread"]
    for k in range(6, 0, -1):                            # 6 closed bars before it
        t = this_bar - timedelta(minutes=5 * k)
        rows.append(f"{t:%Y-%m-%d %H:%M:%S},4000,4001,3999,4000,100,30")
    p.write_text("\n".join(rows) + "\n")
    desk = server.Desk(str(p), 200.0, 1.0, autorun=False)
    assert len(desk.bars) == 6 and desk.bars[-1]["time"] == this_bar - timedelta(minutes=5)
    with open(p, "a") as f:                               # the forming candle
        f.write(f"{this_bar:%Y-%m-%d %H:%M:%S},4000,4001,3999,4000,10,30\n")
    r = desk.reload_bars()
    assert r["added"] == 0 and len(desk.bars) == 6
    assert desk.bars[-1]["time"] == this_bar - timedelta(minutes=5)
