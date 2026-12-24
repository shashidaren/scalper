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
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    request = urllib.request.Request(url, data=data, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = {"raw": body}
        return exc.code, parsed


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
        # Legacy /guide.html used to serve a retired replay-backed page that
        # polled the removed /api/guide route. Keep it on the live-only view.
        code, ctype, legacy = _get(base + "/guide.html")
        assert code == 200 and "text/html" in ctype
        assert "Entry timing &amp; risk guide" in legacy
        assert "consensus.js" in legacy and "guide.js" not in legacy
    finally:
        httpd.shutdown()


def test_trade_chart_tab_is_served_and_linked_from_the_guide(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        code, ctype, body = _get(base + "/chart")
        assert code == 200 and "text/html" in ctype
        assert "Live trade chart" in body
        assert "trade_chart_helpers.js" in body
        assert "trade_chart.js" in body
        assert 'id="trade-chart"' in body
        # The guide page links to the new tab and back.
        code, ctype, guide = _get(base + "/")
        assert code == 200 and "text/html" in ctype
        assert 'href="/chart"' in guide and 'href="/"' in guide
        # Static assets for the tab are served.
        for asset in ("trade_chart.js", "trade_chart_helpers.js"):
            code, _, script = _get(base + "/" + asset)
            assert code == 200 and "TradeChart" in script
    finally:
        httpd.shutdown()


def test_zone_calls_tab_is_served_and_linked_from_all_tabs(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        code, ctype, body = _get(base + "/zones")
        assert code == 200 and "text/html" in ctype
        assert "Buy / sell zone calls" in body
        assert "zone_calls.js" in body and "zone_visuals.js" in body
        assert 'id="zc-headline"' in body and 'id="zc-chart"' in body
        assert "PAY ATTENTION" in body and "BUY NOW" in body
        # Every existing tab links to the new one.
        for page in ("/", "/chart", "/today"):
            code, _, linked = _get(base + page)
            assert code == 200 and 'href="/zones"' in linked
        code, _, script = _get(base + "/zone_calls.js")
        assert code == 200 and "zoneCallModel" in script
        # With no live MT5 feed the payload block fails closed, never
        # substituting replay/CSV history.
        result = json.loads(_get(base + "/api/consensus")[2])
        zc = result["zone_calls"]
        assert zc["ready"] is False and zc["primary"] is None
        assert zc["candidates"] == [] and zc["call_text"] == ""
    finally:
        httpd.shutdown()


def test_consensus_payload_carries_zone_calls_block_with_live_feed(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "x" * 40)
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        headers = {"Authorization": "Bearer " + "x" * 40}
        code, resp = _post(base + "/api/mt5/ingest", _live_mt5_payload(n=200), headers)
        assert code == 200
        result = json.loads(_get(base + "/api/consensus")[2])
        zc = result["zone_calls"]
        assert zc["state"] in ("IDLE", "WATCHING", "IN_ZONE", "CONFIRMED",
                               "INVALIDATED", "EXPIRED", "GAP_RESET", "STALE")
        assert isinstance(zc["candidates"], list)
        assert "headline" in zc and "hint" in zc
        # Existing blocks are untouched by the additive zone_calls block.
        assert "london_zone" in result and "zone_guide" in result
        assert "structure" in result and "timing" in result
    finally:
        httpd.shutdown()


def test_trade_chart_wide_series_is_live_only_and_additive(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "x" * 40)
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        empty = json.loads(_get(base + "/api/consensus")[2])
        assert empty["ready"] is False
        assert empty["chart"] == [] and empty["chart_wide"] == [] and empty["chart_m1"] == []
        assert empty["chart_flow"] == [] and empty["chart_m1_flow"] == []
        headers = {"Authorization": "Bearer " + "x" * 40}
        p = _fresh_snapshot()
        _post(base + "/api/mt5/ingest", p, headers)
        result = json.loads(_get(base + "/api/consensus")[2])
        assert len(result["chart"]) == 90
        assert len(result["chart_wide"]) == 240
        assert result["chart_wide"][-90:] == result["chart"]
        assert set(result["chart_wide"][0]) == {"time", "open", "high", "low", "close"}
        assert len(result["chart_flow"]) == 240
        assert [r["time"] for r in result["chart_flow"]] == [r["time"] for r in result["chart_wide"]]
        assert set(result["chart_flow"][0]) == {"time", "volume", "spread"}
        assert result["chart_flow"][-1]["volume"] == p["bars"][-1]["tick_volume"]
        assert result["chart_flow"][-1]["spread"] == round(p["bars"][-1]["spread_points"] * p["point_size"], 6)
        assert result["chart_m1_flow"] == []
        # Optional M1 flow rides alongside M1 candles without touching M5.
        p["m1_bars"] = _m1_rows()
        _post(base + "/api/mt5/ingest", p, headers)
        with_m1 = json.loads(_get(base + "/api/consensus")[2])
        assert len(with_m1["chart_m1_flow"]) == 90
        assert [r["time"] for r in with_m1["chart_m1_flow"]] == [r["time"] for r in with_m1["chart_m1"]]
        assert with_m1["chart_m1_flow"][-1]["volume"] == 42
        assert with_m1["chart_m1_flow"][-1]["spread"] == 0.2
        # The wide series does not change the established consensus payload.
        assert result["total_votes"] == 7
        assert result["timing"] == json.loads(_get(base + "/api/consensus")[2])["timing"]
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
        assert result["choch"]["state"] == "IDLE"
        assert result["liquidity"]["level"] == "withheld"
        assert result["liquidity"]["alerts"]["enabled"] is False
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
        # The structure read rides along but must not change the vote count
        # or the entry timing gate.
        assert consensus_result["total_votes"] == 7
        assert "structure" in consensus_result
        assert consensus_result["structure"]["ready"] in (True, False)
        # The CHoCH lifecycle rides along, is read-only, and is off by default.
        assert consensus_result["choch"]["state"] in (
            "IDLE", "POI_TOUCHED", "SWEPT", "CHOCH_CONFIRMED", "RETEST_ZONE",
            "INVALIDATED", "EXPIRED")
        assert consensus_result["choch"]["alerts"]["enabled"] is False
        # The liquidity-proxy block rides along too: the worker's last
        # bar-close state (withheld until it processes a bar), pushes off.
        assert consensus_result["liquidity"]["level"] in ("ok", "watch", "high", "withheld")
        assert consensus_result["liquidity"]["alerts"]["enabled"] is False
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
        assert code == 400 and "expects 'GOLD'" in result["error"]

        payload = _live_mt5_payload()
        now_epoch = int(__import__("time").time() // 300 * 300)
        payload["bars"][-1]["time_server_epoch"] = now_epoch + 3 * 3600
        code, result = _post(base + "/api/mt5/ingest", payload,
                             {"Authorization": "Bearer test-token-" + "x" * 40})
        assert code == 400 and "still forming" in result["error"]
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


def _fresh_snapshot(n=1200):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    end = now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 5 + 5)
    p = _live_mt5_payload(n=n, offset_minutes=0)
    for i, row in enumerate(p['bars']):
        row['time_server_epoch'] = int((end - timedelta(minutes=5 * (n - i - 1))).timestamp())
        # Keep ranges realistic and volume nonzero across several RTH sessions.
        close = 4000 + (i % 80) * .05
        row.update(open=close, high=close + .4, low=close - .4, close=close)
    return p


def test_live_zone_guide_is_gated_and_uses_only_mt5(tmp_path, monkeypatch):
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        code, _, body = _get(base + '/api/consensus')
        assert not json.loads(body)['ready']
        p = _fresh_snapshot()
        _post(base + '/api/mt5/ingest', p, {'Authorization': 'Bearer ' + 'x' * 40})
        result = json.loads(_get(base + '/api/consensus')[2])
        g = result['zone_guide']
        assert g['ok'], g
        assert g['price'] == p['bars'][-1]['close']
        assert g['time'] == result['live_status']['last_bar_utc']
        assert all('guidance_state' in z for z in g['zones'])
        assert g['risk_verified'] is False
        assert g['risk_model']['planning_balance_usd'] == 200
        assert all(z['size_oz'] is None and z['risk_usd'] is None for z in g['zones'])
        assert json.loads(_get(base + '/api/live-alerts')[2])['telegram_opt_in'] is False
        # Losing freshness immediately withholds zones rather than using CSV.
        server.Handler.desk.live_meta['quote_time_utc'] = '2020-01-01T00:00:00'
        stale = json.loads(_get(base + '/api/consensus')[2])
        assert not stale['zone_guide']['ok'] and 'stale' in stale['zone_guide']['reason']
        assert 'zones' not in stale['zone_guide']
    finally:
        httpd.shutdown()


def test_live_guide_rejects_incomplete_history(tmp_path, monkeypatch):
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        p = _fresh_snapshot()
        # Delete one bar from each of several sessions; latest snapshot stays fresh.
        del p['bars'][400]
        _post(base + '/api/mt5/ingest', p, {'Authorization': 'Bearer ' + 'x' * 40})
        g = json.loads(_get(base + '/api/consensus')[2])['zone_guide']
        # Depending on current session time, the removed bar can precede the
        # two most recent RTHs. Explicitly remove a bar from last prior RTH.
        from datetime import datetime, timezone
        from gold_bot import levels
        current = levels.session_of(datetime.fromtimestamp(p['bars'][-1]['time_server_epoch'], timezone.utc).replace(tzinfo=None))
        previous = [r for r in p['bars'] if (k := levels.session_of(datetime.fromtimestamp(r['time_server_epoch'], timezone.utc).replace(tzinfo=None))) and k[0] == 'RTH' and k[1] < current[1]]
        last_date = levels.session_of(datetime.fromtimestamp(previous[-1]['time_server_epoch'], timezone.utc).replace(tzinfo=None))[1]
        for i, r in enumerate(p['bars']):
            stamp = datetime.fromtimestamp(r['time_server_epoch'], timezone.utc).replace(tzinfo=None)
            local = stamp.replace(tzinfo=timezone.utc).astimezone(levels.NY)
            if levels.session_of(stamp) == ('RTH', last_date) and local.hour == 12:
                del p['bars'][i]
                break
        _post(base + '/api/mt5/ingest', p, {'Authorization': 'Bearer ' + 'x' * 40})
        g = json.loads(_get(base + '/api/consensus')[2])['zone_guide']
        assert not g['ok'] and 'incomplete' in g['reason']
    finally:
        httpd.shutdown()


def test_live_alert_worker_uses_new_mt5_bar_not_replay(tmp_path, monkeypatch):
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setenv('GOLD_LIQUIDITY_ALERTS', '0')
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        p = _fresh_snapshot()
        headers = {'Authorization': 'Bearer ' + 'x' * 40}
        initial = {**p, 'bars': p['bars'][:-1]}
        _post(base + '/api/mt5/ingest', initial, headers)
        monitor = server.Handler.desk.live_alerts
        monitor.jobs.join()
        assert monitor.status()['last_processed'] is None
        _post(base + '/api/mt5/ingest', p, headers)
        monitor.jobs.join()
        expected = datetime_from_epoch(p['bars'][-1]['time_server_epoch'])
        state = json.loads(_get(base + '/api/live-alerts')[2])
        assert state['last_processed'] == expected
        assert state['feed_fresh'] and not state['warning']
        assert state['choch']['enabled'] is False
        assert state['liquidity']['enabled'] is False
        assert not state['telegram_enabled']
        _post(base + '/api/mt5/ingest', p, headers)
        monitor.jobs.join()
        assert monitor.jobs.empty()
        assert monitor.status()['last_processed'] == expected
    finally:
        httpd.shutdown()


def datetime_from_epoch(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None).isoformat()


def _m1_rows(n=90, age_minutes=0):
    from datetime import datetime, timedelta, timezone
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=1 + age_minutes)
    return [{'time_server_epoch': int((end - timedelta(minutes=n-i-1)).timestamp()),
             'open': 4000, 'high': 4001, 'low': 3999, 'close': 4000,
             'tick_volume': 42, 'spread_points': 20} for i in range(n)]


def test_optional_m1_chart_uses_real_closed_bars_without_changing_m5(tmp_path, monkeypatch):
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        headers = {'Authorization': 'Bearer ' + 'x' * 40}
        p = _fresh_snapshot()
        _post(base + '/api/mt5/ingest', p, headers)
        old = json.loads(_get(base + '/api/consensus')[2])
        assert not old['m1_status']['ready'] and old['chart_m1'] == []
        p['m1_bars'] = _m1_rows()
        _post(base + '/api/mt5/ingest', p, headers)
        both = json.loads(_get(base + '/api/consensus')[2])
        assert both['m1_status']['ready'] and len(both['chart_m1']) == 90
        assert both['chart_m1'][-1]['close'] == 4000
        assert both['chart'] == old['chart'] and both['timing'] == old['timing']
        assert both['zone_guide'] == old['zone_guide']
        assert both['m1_status']['gaps'] == 0
        # A stale M1 snapshot is withheld rather than substituted with M5.
        p['m1_bars'] = _m1_rows(age_minutes=10)
        _post(base + '/api/mt5/ingest', p, headers)
        stale = json.loads(_get(base + '/api/consensus')[2])
        assert not stale['m1_status']['ready'] and stale['chart_m1'] == []
        assert stale['chart'] == old['chart']
    finally:
        httpd.shutdown()


def test_bad_or_forming_m1_does_not_break_m5(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        p = _fresh_snapshot()
        headers = {'Authorization': 'Bearer ' + 'x' * 40}
        # Duplicate M1 stamps and forming candles are both refused for M1,
        # while the independent M5 snapshot is accepted.
        for mode in ('duplicate', 'forming', 'missing', 'oversized'):
            rows = _m1_rows(3)
            if mode == 'duplicate': rows.append(rows[-1].copy())
            if mode == 'forming': rows[-1]['time_server_epoch'] = int(datetime.now(timezone.utc).replace(second=0, microsecond=0).timestamp())
            if mode == 'missing': rows[-1].pop('high')
            if mode == 'oversized': rows = _m1_rows(501)
            p['m1_bars'] = rows
            code, _ = _post(base + '/api/mt5/ingest', p, headers)
            assert code == 200
            result = json.loads(_get(base + '/api/consensus')[2])
            assert not result['m1_status']['ready'] and result['chart_m1'] == []
            assert result['price'] == p['bars'][-1]['close']
    finally:
        httpd.shutdown()


def test_m1_timezone_normalization_and_gaps(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        p = _fresh_snapshot()
        p['utc_offset_minutes'] = 120
        p['quote_server_epoch'] += 7200
        for r in p['bars']:
            r['time_server_epoch'] += 7200
        rows = _m1_rows(10)
        expected = datetime.fromtimestamp(rows[-1]['time_server_epoch'], timezone.utc).replace(tzinfo=None).isoformat()
        del rows[4]
        for r in rows:
            r['time_server_epoch'] += 7200
        p['m1_bars'] = rows
        _post(base + '/api/mt5/ingest', p, {'Authorization': 'Bearer ' + 'x' * 40})
        result = json.loads(_get(base + '/api/consensus')[2])
        assert result['m1_status']['ready'] and result['m1_status']['gaps'] == 1
        assert result['m1_status']['last_bar_utc'] == expected
    finally:
        httpd.shutdown()


def test_m5_stale_after_expected_close_grace_and_on_gap(monkeypatch):
    from datetime import datetime, timedelta, timezone
    import threading
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 9, 15, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(server, 'datetime', FixedDateTime)
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    desk = server.Desk.__new__(server.Desk)
    desk.lock = threading.Lock()
    desk.live_meta = {'received_at': '2026-12-09T15:01:00+00:00',
                      'last_bar_utc': '2026-12-09T14:50:00',
                      'quote_time_utc': '2026-12-09T15:01:00', 'symbol': 'GOLD',
                      'timeframe': 'M5', 'point_size': .01, 'utc_offset_minutes': 0,
                      'bid': 100, 'ask': 100.1}
    desk.live_bars = [{'time': datetime(2026, 12, 9, 14, 45)},
                      {'time': datetime(2026, 12, 9, 14, 50)}]
    status = desk.live_status()
    assert status['bar_age_seconds'] == 360 and not status['market_data_stale']
    desk.live_meta['last_bar_utc'] = '2026-12-09T14:45:00'
    assert desk.live_status()['market_data_stale']
    desk.live_meta['last_bar_utc'] = '2026-12-09T14:55:00'
    desk.live_bars = [{'time': datetime(2026, 12, 9, 14, 45)},
                      {'time': datetime(2026, 12, 9, 14, 55)}]
    status = desk.live_status()
    assert status['recent_bar_gap'] and status['market_data_stale']
    desk.live_meta['last_bar_utc'] = '2026-12-09T15:00:00'
    desk.live_bars = [{'time': datetime(2026, 12, 9, 14, 55)},
                      {'time': datetime(2026, 12, 9, 15, 0)}]
    assert desk.live_status()['market_data_stale']  # still forming


def test_optional_risk_snapshot_is_private_and_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        headers = {'Authorization': 'Bearer ' + 'x' * 40}
        p = _fresh_snapshot()
        p['account_risk'] = {'currency': 'USD', 'balance': 12345.67, 'equity': 12001,
            'credit': 0, 'volume_min': .01, 'volume_max': 100, 'volume_step': .01,
            'tick_size': .01, 'buy_loss_per_tick_min_lot': .01,
            'sell_loss_per_tick_min_lot': .01, 'account_number': 'SECRET'}
        _post(base + '/api/mt5/ingest', p, headers)
        result = json.loads(_get(base + '/api/consensus')[2])
        assert result['account_risk']['available']
        assert result['account_risk']['sizing_enabled'] is False
        assert '12345.67' not in json.dumps(result) and 'SECRET' not in json.dumps(result)
        assert 'account_number' not in server.Handler.desk.live_risk_snapshot
        assert result['zone_guide']['risk_verified'] is False
        server.Handler.desk.live_meta['quote_time_utc'] = '2020-01-01T00:00:00'
        assert not json.loads(_get(base + '/api/consensus')[2])['account_risk']['available']
        p['account_risk']['tick_size'] = 0
        _post(base + '/api/mt5/ingest', p, headers)
        assert server.Handler.desk.live_risk_snapshot is None
        assert not json.loads(_get(base + '/api/consensus')[2])['account_risk']['available']
        del p['account_risk']
        _post(base + '/api/mt5/ingest', p, headers)
        assert server.Handler.desk.live_risk_snapshot is None
    finally:
        httpd.shutdown()


def test_private_risk_endpoint_requires_separate_auth_and_current_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv('GOLD_MT5_INGEST_TOKEN', 'x' * 40)
    monkeypatch.setenv('GOLD_LIVE_ALERTS', '0')
    monkeypatch.setenv('GOLD_RISK_ACCESS_TOKEN', 'r' * 40)
    monkeypatch.setenv('GOLD_RISK_BASIS', 'equity')
    monkeypatch.setenv('GOLD_RISK_PERCENT', '0.5')
    httpd, base = _serve(tmp_path, autorun=False)
    def private(token=None):
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        req = urllib.request.Request(base + '/api/private-risk-estimate', headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        p = _fresh_snapshot()
        p['account_risk'] = {'currency': 'USD', 'balance': 12345, 'equity': 1000,
            'credit': 0, 'volume_min': .01, 'volume_max': 100, 'volume_step': .01,
            'tick_size': .01, 'buy_loss_per_tick_min_lot': .01,
            'sell_loss_per_tick_min_lot': .01}
        _post(base + '/api/mt5/ingest', p, {'Authorization': 'Bearer ' + 'x' * 40})
        assert private()[0] == 401
        assert private('x' * 40)[0] == 401
        monkeypatch.setattr(server.consensus, 'analyze', lambda *a, **kw: {
            'levels': {'side': 'long', 'stop': p['ask'] - 1}})
        code, result = private('r' * 40)
        assert code == 200 and result['ok'] and float(result['budget']) == 5.0
        assert result['entry_quote'] == str(p['ask']) and result['lots'] == '0.01' and result['max_lots'] == '0.01'
        monkeypatch.setenv('GOLD_RISK_PERCENT', 'nan')
        assert not private('r' * 40)[1]['ok']
        monkeypatch.setenv('GOLD_RISK_PERCENT', '0.5')
        server.Handler.desk.live_meta['quote_time_utc'] = '2020-01-01T00:00:00'
        assert not private('r' * 40)[1]['ok']
        monkeypatch.setenv('GOLD_RISK_ACCESS_TOKEN', 'x' * 40)
        assert private('x' * 40)[0] == 503
    finally:
        httpd.shutdown()


def test_bridge_diagnostics_explain_missing_snapshot_after_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "test-token-" + "x" * 40)
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        # Fresh server, nothing ingested yet: token is configured (the UI shows
        # "WAITING FOR MT5", not "SETUP REQUIRED") and the hint says why.
        st = json.loads(_get(base + "/api/mt5/status")[2])
        assert st["configured"] is True and st["connected"] is False
        assert st["snapshot_in_memory"] is False
        assert "never" in st["hint"].lower() or "no mt5 bridge snapshot" in st["hint"].lower()

        # A rejected POST is surfaced instead of disappearing into the log.
        payload = _live_mt5_payload()
        payload["symbol"] = "XAUUSD"
        code, result = _post(base + "/api/mt5/ingest", payload,
                             {"Authorization": "Bearer test-token-" + "x" * 40})
        assert code == 400 and "error" in result
        st = json.loads(_get(base + "/api/mt5/status")[2])
        assert st["last_ingest_result"] == "rejected"
        assert "expects 'GOLD'" in st["last_ingest_reason"]
        assert st["ingest_rejects_since_start"] == 1

        # Accepted snapshot clears the hint; the persisted state has no prices.
        good = _live_mt5_payload()
        code, result = _post(base + "/api/mt5/ingest", good,
                             {"Authorization": "Bearer test-token-" + "x" * 40})
        assert code == 200 and result["ok"] is True
        st = json.loads(_get(base + "/api/mt5/status")[2])
        assert st["connected"] is True and st["snapshot_in_memory"] is True
        assert st["last_ingest_result"] == "accepted"
        state_path = tmp_path / "mt5_ingest_state.json"
        saved = json.loads(state_path.read_text())
        blob = json.dumps(saved)
        for forbidden in ("bid", "ask", "open", "high", "low", "close", "token"):
            assert forbidden not in saved
        assert saved["last_result"] == "accepted"
        assert saved["last_symbol"] == "GOLD"
        # No secrets or prices in the persisted diagnostics.
        assert "x" * 32 not in blob
    finally:
        httpd.shutdown()


def test_unauthorized_ingest_is_recorded_as_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "test-token-" + "x" * 40)
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        request = urllib.request.Request(
            base + "/api/mt5/ingest", data=json.dumps(_live_mt5_payload()).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer wrong-token"})
        try:
            urllib.request.urlopen(request, timeout=5)
            assert False, "unauthorized ingest should be rejected"
        except urllib.error.HTTPError as e:
            assert e.code == 401
        st = json.loads(_get(base + "/api/mt5/status")[2])
        assert st["last_ingest_result"] == "rejected"
        assert "401" in st["last_ingest_reason"]
    finally:
        httpd.shutdown()


def test_bridge_hint_after_restart_points_at_the_ea(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "test-token-" + "x" * 40)
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        good = _live_mt5_payload()
        _post(base + "/api/mt5/ingest", good,
              {"Authorization": "Bearer test-token-" + "x" * 40})
        # Simulate a restart: in-memory meta is gone, the diagnostics survive.
        desk = server.Handler.desk
        with desk.lock:
            desk.live_bars, desk.live_meta = [], None
        # A previous process accepted the snapshot, then this one started.
        desk.ingest_state["last_accepted_at"] = "2020-01-01T00:00:00+00:00"
        desk.info["started"] = "2020-01-02T00:00:00+00:00"
        st = json.loads(_get(base + "/api/mt5/status")[2])
        assert st["connected"] is False and st["snapshot_in_memory"] is False
        assert st["last_accepted_at"]
        assert "restart" in st["hint"].lower() or "waiting for" in st["hint"].lower()
        assert "GoldReadOnlyBridge" in st["hint"] or "EA" in st["hint"]
    finally:
        httpd.shutdown()


def test_today_api_and_page(tmp_path, monkeypatch):
    monkeypatch.delenv("GOLD_SIGNALS", raising=False)
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        journal_path = tmp_path / "journal.jsonl"
        journal_path.write_text("\n".join([
            json.dumps({"type": "open", "journal_id": 1, "time": "2026-08-24 10:00:00",
                        "side": "long", "source": "CONSENSUS", "entry": 4000.0,
                        "stop": 3990.0, "tp1": 4010.0}),
            json.dumps({"type": "close", "journal_id": 1, "time": "2026-08-24 10:20:00",
                        "outcome": "stop", "exit": 3990.0, "r": -1.0, "bars_held": 4}),
            json.dumps({"type": "open", "journal_id": 2, "time": "2026-08-25 09:00:00",
                        "side": "short", "source": "ZONE", "entry": 4010.0,
                        "stop": 4020.0, "tp1": 4000.0}),
            json.dumps({"type": "open", "journal_id": 3, "time": "2026-08-26T00:05:00",
                        "side": "long", "source": "CONSENSUS_READY", "entry": 4005.0,
                        "stop": 4000.0, "tp1": 4015.0}),
            json.dumps({"type": "close", "journal_id": 3, "time": "2026-08-26T06:46:00+00:00",
                        "outcome": "unknown_gap", "exit": 4005.0, "r": None, "bars_held": 0,
                        "reason": "Service restarted; bars during downtime are unobserved"}),
        ]) + "\n")
        server.Handler.desk.journal_path = journal_path

        status, _, body = _get(base + "/api/today?date=2026-08-24&offset=0")
        assert status == 200
        payload = json.loads(body)
        assert payload["date"] == "2026-08-24"
        assert payload["summary"]["opened"] == 1
        assert payload["summary"]["stop"] == 1 and payload["summary"]["net_r"] == -1.0
        assert payload["trades"][0]["status"] == "stop"
        assert payload["signals"] is False  # the page then says "do not trade"

        status, _, body = _get(base + "/api/today?date=2026-08-26&offset=0")
        assert status == 200
        unknown_payload = json.loads(body)
        assert unknown_payload["summary"]["closed"] == 1
        assert unknown_payload["summary"]["unknown"] == 1
        assert unknown_payload["summary"]["net_r"] is None
        assert unknown_payload["trades"][0]["reason"] == (
            "Service restarted; bars during downtime are unobserved"
        )

        try:
            _get(base + "/api/today?date=bad")
            raise AssertionError("bad date must be rejected")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400

        status, _, body = _get(base + "/today")
        assert status == 200 and "Today" in body and "/api/today" in body
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_zone_calls_kill_switch_reaches_the_live_page(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "x" * 40)
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    monkeypatch.setenv("GOLD_ZONE_CALLS", "0")
    httpd, base = _serve(tmp_path, autorun=False)

    def block():
        return json.loads(_get(base + "/api/consensus")[2])["zone_calls"]

    try:
        waiting = block()                               # before any snapshot
        headers = {"Authorization": "Bearer " + "x" * 40}
        assert _post(base + "/api/mt5/ingest", _live_mt5_payload(n=200),
                     headers)[0] == 200
        for zone_calls in (waiting, block()):
            assert zone_calls["state"] == "DISABLED"
            assert zone_calls["enabled"] is False
            assert "GOLD_ZONE_CALLS=0" in zone_calls["reason"]
            assert zone_calls["candidates"] == []
    finally:
        httpd.shutdown()


def test_simple_guide_tab_is_served_and_linked_from_all_tabs(tmp_path):
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        code, ctype, body = _get(base + "/simple")
        assert code == 200 and "text/html" in ctype
        assert "Manual Guide" in body
        assert "simple_guide.js" in body
        assert 'id="sg-status-card"' in body and 'id="sg-levels"' in body
        # The tab stays clean: none of the other tabs' overlays or scripts.
        for asset in ("consensus.js", "trade_chart.js", "zone_visuals.js",
                      "trade_chart_helpers.js", "zone_calls.js"):
            assert asset not in body
        assert 'id="chart"' not in body and 'id="zc-chart"' not in body
        # Every existing tab links to the new one; the new one links back.
        for page in ("/", "/chart", "/zones", "/today"):
            code, _, linked = _get(base + page)
            assert code == 200 and 'href="/simple"' in linked
        assert 'href="/zones"' in body and 'href="/today"' in body
        code, _, script = _get(base + "/simple_guide.js")
        assert code == 200 and "GoldSimpleGuide" in script
        assert "BUY GUIDE" in script and "SELL GUIDE" in script
        assert "STALE" in script and "WAIT" in script
    finally:
        httpd.shutdown()


def test_simple_guide_endpoint_is_live_only_and_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "x" * 40)
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        # With no live snapshot the model fails closed; replay data is not
        # substituted and the trigger is withheld.
        result = json.loads(_get(base + "/api/simple-guide")[2])
        assert result["ready"] is False
        assert result["feed"]["kind"] == "live_mt5"
        assert result["trigger"]["status"] == "STALE"
        assert result["levels"] is None and result["plan"] is None
        assert "Replay data is disabled" in result["reason"]
        assert result["session"]["label"] in (
            "ACTIVE — Asia Morning", "ACTIVE — London–NY Overlap",
            "OFF-SESSION · WAIT")
        # A fresh ingest unlocks the model; everything else stays untouched.
        headers = {"Authorization": "Bearer " + "x" * 40}
        assert _post(base + "/api/mt5/ingest", _fresh_snapshot(), headers)[0] == 200
        result = json.loads(_get(base + "/api/simple-guide")[2])
        assert result["ready"] is True
        assert result["trigger"]["status"] in ("WAIT", "BUY GUIDE",
                                               "SELL GUIDE", "STALE")
        for key in ("pdh", "pdl", "prior_session_high", "prior_session_low",
                    "middle_zone"):
            assert key in result["levels"]
        assert "build" in result and result["feed"]["kind"] == "live_mt5"
        # No order path exists on this endpoint: read-only means no POST.
        request = urllib.request.Request(base + "/api/simple-guide",
                                         data=b"{}",
                                         headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(request, timeout=5)
            assert False, "/api/simple-guide must not accept POST"
        except urllib.error.HTTPError as error:
            assert error.code == 404
        # The established endpoints are unaffected by the additive endpoint.
        consensus_result = json.loads(_get(base + "/api/consensus")[2])
        assert consensus_result["total_votes"] == 7
    finally:
        httpd.shutdown()


def test_ingest_accepts_the_h4_window_and_rejects_more(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "x" * 40)
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    headers = {"Authorization": "Bearer " + "x" * 40}
    httpd, base = _serve(tmp_path, autorun=False)
    try:
        assert server.MAX_LIVE_BARS == 5000
        for count in (59, 5001):
            code, result = _post(base + "/api/mt5/ingest",
                                 _fresh_snapshot(count), headers)
            assert code == 400
            assert result["error"] == "Send between 60 and 5000 closed M5 bars"
        for count in (60, 1501, 5000):
            code, result = _post(base + "/api/mt5/ingest",
                                 _fresh_snapshot(count), headers)
            assert code == 200 and result["bars"] == count
        status = json.loads(_get(base + "/api/mt5/status")[2])
        assert status["bars"] == 5000
        guide = json.loads(_get(base + "/api/simple-guide")[2])
        h4 = guide["mtf"]["timeframes"][0]
        assert h4["key"] == "H4" and h4["bars"] >= 50
        assert h4["direction"] != "unknown"
    finally:
        httpd.shutdown()


def test_bridge_ea_and_server_agree_on_the_bar_cap():
    import re
    source = (engine.ROOT / "mt5" / "GoldReadOnlyBridge.mq5").read_text()
    default = int(re.search(r"InpBarsToSend = (\d+);", source).group(1))
    caps = re.findall(r"InpBarsToSend > (\d+)|MathMin\(InpBarsToSend, (\d+)\)", source)
    assert default == 4000
    assert {int(a or b) for a, b in caps} == {server.MAX_LIVE_BARS}


def test_longer_window_does_not_change_the_signals(tmp_path, monkeypatch):
    """Only research-only paths (/simple H4, the new-high lead) may see bars
    older than SIGNAL_BARS."""
    import random
    from gold_bot import consensus
    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    monkeypatch.setenv("GOLD_SIGNALS", "1")
    payload = _fresh_snapshot(4000)
    rng, price = random.Random(7), 4000.0
    for row in payload["bars"]:
        start, price = price, price + rng.gauss(0, 1.5)
        row.update(open=start, close=price,
                   high=max(start, price) + abs(rng.gauss(0, 1)),
                   low=min(start, price) - abs(rng.gauss(0, 1)))
    payload.update(bid=price - .1, ask=price + .1)
    reads, submitted, full_bars = [], [], []
    for name, count in (("long", 4000), ("short", 1200)):
        (tmp_path / name).mkdir()
        desk = server.Desk(str(tmp_path / name / "x.csv"), 200.0, 1.0)
        try:
            monkeypatch.setattr(desk.live_alerts, "submit",
                                lambda bars, status, full=None: (
                                    submitted.append(bars),
                                    full_bars.append(full)))
            desk.ingest_live_mt5({**payload, "bars": payload["bars"][-count:]})
            assert len(desk.live_bars) == count
            result = desk.consensus()
            reads.append({k: v for k, v in result.items()
                          if k not in ("feed", "live_status", "build", "new_high")})
        finally:
            desk.close()
    # the 1,200-bar slice, unchanged, is what every established path reads
    assert consensus.SIGNAL_BARS == 1200 == len(submitted[0])
    assert submitted[0] == submitted[1]
    # and the research-only new-high lead sees the FULL snapshot, exactly
    # because the frozen rule needs ~6 days of history
    assert full_bars[0] is not None and len(full_bars[0]) == 4000
    assert full_bars[1] is not None and len(full_bars[1]) == 1200
    assert reads[0]["ready"] and reads[0]["total"] == 1200
    assert reads[0] == reads[1]


def test_compare_zones_tab_is_served_and_draws_from_the_live_candles(tmp_path, monkeypatch):
    from urllib.parse import quote
    monkeypatch.setenv("GOLD_MT5_INGEST_TOKEN", "x" * 32)
    monkeypatch.setattr(server.zone_compare, "PAGE_RANDOM_TIMES", 2)
    httpd, base = _serve(tmp_path, autorun=False)

    def ask(note):
        try:
            code, _, body = _get(base + "/api/zone-compare?note=" + quote(note))
        except urllib.error.HTTPError as exc:
            code, body = exc.code, exc.read().decode()
        return code, json.loads(body)

    try:
        code, ctype, body = _get(base + "/compare")
        assert code == 200 and "text/html" in ctype
        assert "zone_compare.js" in body and 'id="cz-chart"' in body
        for page in ("/", "/chart", "/zones", "/today", "/simple"):
            assert 'href="/compare"' in _get(base + page)[2]
            assert f'href="{page}"' in body
        assert "localStorage" in _get(base + "/zone_compare.js")[2]

        # No replay data stands in for a missing feed.
        code, out = ask("2025-01-02 23:00 buy 4009-4010")
        assert code == 400 and "Waiting for live MT5 candles" in out["error"]
        assert _post(base + "/api/mt5/ingest", _live_mt5_payload(n=80),
                     {"Authorization": "Bearer " + "x" * 32})[0] == 200
        code, out = ask("2025-01-02 23:00 buy 4009-4010")   # 15:00 UTC
        assert code == 200 and out["short_history"] is True
        assert out["bars"][out["posted_index"]]["time"] == "2025-01-02T14:55:00"
        assert out["note"]["side"] == "long" and out["price"] == 4013.0
        assert ask("")[0] == ask("2025-01-02 23:00 buy x")[0] == 400

        monkeypatch.setattr(server.Handler.desk.live_alerts, "zone_call_config",
                            server.zone_calls.ZoneCallConfig(enabled=False))
        assert "switched off" in ask("2025-01-02 23:00 buy 4009-4010")[1]["error"]
    finally:
        httpd.shutdown()


def test_forming_candle_follows_the_bid_and_never_joins_the_closed_bars(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    start = datetime(2026, 12, 23, 9, 0)
    at = lambda **k: start + timedelta(**k)
    closed = at(minutes=-5)
    bar = server.forming_bar(None, closed, [], at(seconds=10), 100.0)
    bar = server.forming_bar(bar, closed, [], at(seconds=20), 103.0)
    bar = server.forming_bar(bar, closed, [], at(seconds=30), 101.0)
    assert bar == {"time": start, "open": 100.0, "high": 103.0, "low": 100.0, "close": 101.0}
    # Closed M1 candles fill in what the server did not see.
    m1 = [{"time": at(minutes=k), "open": 99.0 + k, "high": 104.0, "low": 98.0 + k}
          for k in (-1, 0, 1)]
    bar = server.forming_bar(bar, closed, m1, at(minutes=2), 102.0)
    assert (bar["open"], bar["high"], bar["low"], bar["close"]) == (99.0, 104.0, 98.0, 102.0)
    # The next candle starts clean; a quote inside a closed bar draws nothing.
    assert server.forming_bar(bar, start, [], at(minutes=5), 90.0)["high"] == 90.0
    assert server.forming_bar(bar, start, [], at(minutes=4), 90.0) is None

    monkeypatch.setenv("GOLD_LIVE_ALERTS", "0")
    desk = server.Desk(str(tmp_path / "x.csv"), 200.0, 1.0)
    try:
        assert desk.consensus()["forming"] is None
        payload = _fresh_snapshot(80)
        desk.ingest_live_mt5(payload)
        out = desk.consensus()
        assert out["forming"]["close"] == payload["bid"]
        assert out["forming"]["time"] > out["chart"][-1]["time"] == out["chart_wide"][-1]["time"]
        desk.live_meta["quote_time_utc"] = "2020-01-01T00:00:00"
        assert desk.consensus()["forming"] is None
    finally:
        desk.close()
