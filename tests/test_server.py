import json
import threading
import urllib.error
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


def _post(url, payload, headers=None):
    data = json.dumps(payload).encode()
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    request = urllib.request.Request(url, data=data, headers=request_headers)
    with urllib.request.urlopen(request, timeout=10) as r:
        return r.status, json.loads(r.read().decode())


def _mt5_export(n=65):
    from datetime import datetime, timedelta
    start = datetime(2025, 1, 2, 9, 30)
    rows = ["Date,Time,Open,High,Low,Close,Tick Volume,Spread"]
    for i in range(n):
        t = start + timedelta(minutes=5 * i)
        close = 2650 + i * 0.1
        rows.append(f"{t:%Y.%m.%d},{t:%H:%M},{close:.2f},{close + .2:.2f},"
                    f"{close - .2:.2f},{close:.2f},100,30")
    return "\n".join(rows) + "\n"


def _live_mt5_payload(n=80, offset_minutes=120):
    from datetime import datetime, timedelta, timezone
    start = datetime(2025, 1, 2, 9, 30, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        stamp = start + timedelta(minutes=5 * i)
        server_epoch = int((stamp + timedelta(minutes=offset_minutes)).timestamp())
        close = 4000 + i * .2
        rows.append({"time_server_epoch": server_epoch, "open": close - .05,
                     "high": close + .25, "low": close - .2, "close": close,
                     "tick_volume": 100 + i, "spread_points": 15})
    now = datetime.now(timezone.utc)
    quote_server_epoch = int((now + timedelta(minutes=offset_minutes)).timestamp())
    return {"symbol": "GOLD", "timeframe": "M5", "point_size": .01,
            "utc_offset_minutes": offset_minutes,
            "quote_server_epoch": quote_server_epoch,
            "bid": close - .1, "ask": close + .1, "bars": rows}


def test_health_and_changelog_endpoints(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        code, ctype, body = _get(base + "/health")
        h = json.loads(body)
        assert code == 200 and h["ok"] is True
        assert "commit" in h["build"] and "live_mt5" in h
        assert "bars" not in h  # no replay state is exposed as live health
        code, ctype, body = _get(base + "/api/changelog")
        assert code == 200 and "markdown" in ctype and body.startswith("# ")
    finally:
        httpd.shutdown()


def test_consensus_page_and_endpoint(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        code, ctype, body = _get(base + "/api/consensus")
        result = json.loads(body)
        assert code == 200 and "application/json" in ctype
        assert result["ready"] is False and result["feed"]["kind"] == "live_mt5"
        code, ctype, body = _get(base + "/consensus")
        assert code == 200 and "text/html" in ctype
        assert "Entry timing &amp; risk guide" in body
    finally:
        httpd.shutdown()


def test_legacy_scalping_routes_are_not_exposed(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        for path in ("/api/state", "/api/guide", "/api/alerts", "/api/export"):
            try:
                urllib.request.urlopen(base + path, timeout=5)
                assert False, f"{path} should not be exposed"
            except urllib.error.HTTPError as error:
                assert error.code == 404
        for path in ("/api/order", "/api/control", "/api/mt5/import", "/api/mt5/preview"):
            request = urllib.request.Request(base + path, data=b"{}",
                                             headers={"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(request, timeout=5)
                assert False, f"{path} should not be exposed"
            except urllib.error.HTTPError as error:
                assert error.code == 404
    finally:
        httpd.shutdown()


def test_consensus_is_live_only_until_mt5_snapshot_arrives(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        code, _, body = _get(base + "/api/consensus")
        result = json.loads(body)
        assert code == 200
        assert result["ready"] is False
        assert result["feed"]["kind"] == "live_mt5"
        assert result["timing"]["status"] == "NO TRADE"
        assert "Replay data is disabled" in result["reason"]
    finally:
        httpd.shutdown()


def test_live_mt5_ingest_is_authenticated_and_drives_consensus(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "test-token-" + "x" * 40)
    monkeypatch.setenv("GOLD_MT5_SYMBOL", "GOLD")
    httpd, base = _serve(tmp_path, autorun=False)
    payload = _live_mt5_payload()
    try:
        request = urllib.request.Request(
            base + "/api/mt5/ingest", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer wrong-token"})
        try:
            urllib.request.urlopen(request, timeout=5)
            assert False, "unauthorized ingest should be rejected"
        except urllib.error.HTTPError as e:
            assert e.code == 401

        code, result = _post(base + "/api/mt5/ingest", payload,
                             {"Authorization": "Bearer test-token-" + "x" * 40})
        assert code == 200 and result["ok"] is True
        assert result["bars"] == 80
        code, _, body = _get(base + "/api/consensus")
        consensus_result = json.loads(body)
        assert code == 200
        assert consensus_result["feed"]["kind"] == "live_mt5"
        assert consensus_result["price"] == payload["bars"][-1]["close"]
        code, _, body = _get(base + "/api/mt5/status")
        status = json.loads(body)
        assert code == 200 and status["connected"] is True
        assert status["symbol"] == "GOLD" and status["utc_offset_minutes"] == 120
    finally:
        httpd.shutdown()


def test_live_mt5_ingest_rejects_wrong_symbol_and_unclosed_bars(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "test-token-" + "x" * 40)
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        payload = _live_mt5_payload()
        payload["symbol"] = "XAUUSD"
        code, result = _post(base + "/api/mt5/ingest", payload,
                             {"Authorization": "Bearer test-token-" + "x" * 40})
        assert code == 200 and "expects 'GOLD'" in result["error"]

        payload = _live_mt5_payload()
        now_epoch = int(__import__("time").time() // 300 * 300)
        payload["bars"][-1]["time_server_epoch"] = now_epoch + 3 * 3600
        code, result = _post(base + "/api/mt5/ingest", payload,
                             {"Authorization": "Bearer test-token-" + "x" * 40})
        assert code == 200 and "still forming" in result["error"]
    finally:
        httpd.shutdown()


def test_csv_import_routes_are_not_available_to_live_dashboard(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    payload = {"csv": _mt5_export(), "symbol": "GOLD",
               "timezone": "UTC", "point_size": 0.01}
    try:
        for path in ("/api/mt5/preview", "/api/mt5/import", "/api/mt5/restore"):
            request = urllib.request.Request(base + path, data=json.dumps(payload).encode(),
                                             headers={"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(request, timeout=5)
                assert False, f"{path} should not be exposed"
            except urllib.error.HTTPError as error:
                assert error.code == 404
    finally:
        httpd.shutdown()


def test_autorun_replays_whole_dataset_without_clicks(tmp_path):
    import time
    httpd, base = _serve(tmp_path, autorun=True)
    try:
        for _ in range(50):
            desk = server.Handler.desk
            if not desk.backtesting and desk.broker.i == len(desk.bars) - 1:
                break
            time.sleep(0.1)
        assert desk.broker.i == len(desk.bars) - 1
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
