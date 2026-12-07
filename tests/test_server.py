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
