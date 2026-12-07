#!/usr/bin/env python3
"""/health answers "is this dashboard alive" without rendering a page.

Before this route the only way to ask was to request `/`, which renders the
whole overview: it reads four JSON files, renders a template and on the gold
board builds a market adapter. A liveness probe therefore could not be cheap,
could not be frequent, and could not be told apart from a readiness check.

Three properties are pinned here:

  * it answers when nothing else can — no template, no market feed, no MT5;
  * a stale source still answers **200** with `status: "stale"` in the body,
    because an idle weekend looks identical to a dead engine in these files and
    a liveness check must not page anybody for a quiet market;
  * it leaks nothing — a broken source is reported by exception *class name*,
    never by message, traceback or path.

Hermetic: every source is patched, so no live file, no network and no clock
beyond the relative ages this test constructs itself.

Run:  python3 tests/test_dashboard_health.py      # exit 0 = PASS
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from fastapi.testclient import TestClient
except Exception:                                            # pragma: no cover
    print("SKIP: fastapi/httpx not installed")
    raise SystemExit(0)

import dashboard  # noqa: E402

PASSED, FAILED = [], []


def check(name, ok, detail=""):
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""))


def live_at(delta_seconds: float) -> dict:
    """A live_status payload stamped `delta_seconds` in the past."""
    when = datetime.now(timezone.utc) - timedelta(seconds=delta_seconds)
    return {"updated_at": when.isoformat().replace("+00:00", "Z")}


def main() -> int:
    client = TestClient(dashboard.app, raise_server_exceptions=False)

    print("== 1. it answers, and it answers JSON")
    with patch.object(dashboard, "get_live_status", return_value=live_at(10)):
        response = client.get("/health")
    check("/health returns 200", response.status_code == 200, str(response.status_code))
    check("the body is JSON", "application/json" in response.headers.get("content-type", ""))
    check("the response is not cacheable",
          response.headers.get("cache-control") == "no-store")
    body = response.json()
    check("it names itself ok when its source is fresh", body.get("status") == "ok", str(body.get("status")))

    print("== 2. the payload says what it checked")
    check("carries a book", body.get("book") in ("gold", "btc", "other"), str(body.get("book")))
    check("the book matches the running instance", body.get("book") == dashboard.book_kind())
    check("claims HTTP liveness", (body.get("liveness") or {}).get("http") == "ok")
    check("reports the live_status source", "live_status" in (body.get("sources") or {}))
    src = (body.get("sources") or {}).get("live_status", {})
    check("reports how old the file is", isinstance(src.get("age_minutes"), (int, float)), str(src))
    check("a fresh source is called fresh", src.get("state") == "fresh", str(src.get("state")))
    checked = body.get("checked_at")
    try:
        parsed = datetime.fromisoformat(str(checked).replace("Z", "+00:00"))
        check("checked_at is a UTC timestamp", parsed.utcoffset() == timedelta(0), str(checked))
    except ValueError:
        check("checked_at is a UTC timestamp", False, str(checked))

    print("== 3. a stale source is reported, not failed")
    with patch.object(dashboard, "get_live_status", return_value=live_at(600)):
        stale = client.get("/health")
    check("a stale source still answers 200", stale.status_code == 200, str(stale.status_code))
    stale_body = stale.json()
    check("it says stale in the body", stale_body.get("status") == "stale", str(stale_body.get("status")))
    check("it marks the source stale",
          stale_body["sources"]["live_status"]["state"] == "stale",
          str(stale_body["sources"]["live_status"]))
    check("the age is reported in minutes",
          stale_body["sources"]["live_status"]["age_minutes"] >= 9.0,
          str(stale_body["sources"]["live_status"]))

    print("== 4. no data is not a lie and not a crash")
    with patch.object(dashboard, "get_live_status", return_value={"updated_at": None}):
        empty = client.get("/health")
    check("no timestamp still answers 200", empty.status_code == 200, str(empty.status_code))
    check("no timestamp is 'unknown', not 'fresh'",
          empty.json()["sources"]["live_status"]["state"] == "unknown",
          str(empty.json()["sources"]["live_status"]))
    with patch.object(dashboard, "get_live_status", return_value={"updated_at": "not-a-date"}):
        junk = client.get("/health")
    check("an unparseable timestamp does not raise", junk.status_code == 200, str(junk.status_code))
    check("an unparseable timestamp is 'unknown'",
          junk.json()["sources"]["live_status"]["state"] == "unknown",
          str(junk.json()["sources"]["live_status"]))
    check("...and it reports no age rather than a made-up one",
          junk.json()["sources"]["live_status"]["age_minutes"] is None)

    print("== 5. a broken source is named, never quoted")
    with patch.object(dashboard, "get_live_status",
                      side_effect=RuntimeError("boom-secret-marker")):
        broken = client.get("/health")
    text = broken.text
    check("a broken source still answers 200", broken.status_code == 200, str(broken.status_code))
    check("the source is marked unreadable",
          broken.json()["sources"]["live_status"]["state"] == "unreadable",
          str(broken.json()["sources"]["live_status"]))
    check("the failure is named by class", broken.json()["sources"]["live_status"].get("error") == "RuntimeError")
    check("the exception message is NOT quoted", "boom-secret-marker" not in text)
    check("no traceback in the body", "Traceback" not in text)
    check("no checkout path in the body", str(ROOT) not in text)
    check("the overall status degrades too", broken.json().get("status") == "stale",
          str(broken.json().get("status")))

    print("== 6. it depends on nothing that can be down")
    with patch.object(dashboard, "get_live_status", return_value=live_at(5)), \
         patch.object(dashboard.templates, "TemplateResponse",
                      side_effect=RuntimeError("template exploded")):
        no_template = client.get("/health")
    check("a broken template does not affect /health", no_template.status_code == 200,
          str(no_template.status_code))
    with patch.object(dashboard, "get_live_status", return_value=live_at(5)), \
         patch.object(dashboard.xm_quotes, "read_snapshot",
                      side_effect=RuntimeError("no feed")):
        no_market = client.get("/health")
    check("a dead market feed does not affect /health", no_market.status_code == 200,
          str(no_market.status_code))

    print("== 7. it is a liveness route, not a readiness one")
    check("/health is not under /api (it never returns an error body with 200)",
          all(r.path != "/api/health" for r in dashboard.app.routes), "/api/health existed")
    check("the readiness page still exists separately",
          any(getattr(r, "path", "") == "/readiness" for r in dashboard.app.routes))

    print()
    print(f"{len(PASSED)} passed; {len(FAILED)} failed")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
