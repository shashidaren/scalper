#!/usr/bin/env python3
"""A failed page must say nothing and return 500.

The dashboard's `error_page()` used to echo the traceback — and the exception
text — into the HTML body while answering **200**. Three consequences, all
pinned here:

  * every visitor got the checkout path and internal module names;
  * a page that failed to render looked healthy to `curl -f` and to any
    uptime check, because the status was 200;
  * there was no way to tie a user-visible failure to the journal line.

Hermetic: a fake context builder raises; nothing reads the live logs, no
network, no clock (the route under test never renders a template).

Run:  python3 tests/test_dashboard_error_page.py      # exit 0 = PASS
"""
from __future__ import annotations

import re
import sys
import unittest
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


# Every route that funnels a failure through `error_page`. Each is paired with
# the context builder it calls, so we can make exactly one of them fail.
# `/` builds its context inline, so it fails via a helper it calls rather than
# through a context function.
ROUTES = [
    ("/", "get_connection_status"),
    ("/readiness", "readiness_context"),
    ("/scalp", "scalp_context"),
    ("/gold", "gold_price_context"),
    ("/gold/consensus", "gold_consensus_context"),
    ("/btc", "btc_price_context"),
    ("/btc/consensus", "btc_consensus_context"),
]


def main() -> int:
    client = TestClient(dashboard.app, raise_server_exceptions=False)

    print("== 1. every failing page answers 500 and hides the failure")
    for path, builder in ROUTES:
        with patch.object(dashboard, builder, side_effect=RuntimeError("boom-secret-marker")):
            response = client.get(path)
        body = response.text
        check(f"{path} returns 500", response.status_code == 500, str(response.status_code))
        check(f"{path} hides the exception text", "boom-secret-marker" not in body)
        check(f"{path} hides the traceback", "Traceback" not in body)
        check(f"{path} hides the checkout path", str(ROOT) not in body)
        check(f"{path} hides internals", "scalp_view" not in body and "dashboard.py" not in body)

    print("== 2. the body offers a reference that matches the header")
    with patch.object(dashboard, "scalp_context", side_effect=RuntimeError("boom")):
        response = client.get("/scalp")
    ref = response.headers.get("x-error-ref")
    check("X-Error-Ref header present", bool(ref))
    check("reference looks like RR-<8 hex>", bool(ref and re.fullmatch(r"RR-[0-9a-f]{8}", ref)))
    check("the body repeats the same reference", bool(ref and ref in response.text))
    check("the body points at the journal", "journalctl" in response.text)
    check("the response is not cacheable", response.headers.get("cache-control") == "no-store")

    print("== 3. a reference is unique per failure")
    refs = set()
    for _ in range(5):
        with patch.object(dashboard, "scalp_context", side_effect=RuntimeError("boom")):
            refs.add(client.get("/scalp").headers.get("x-error-ref"))
    check("5 failures give 5 references", len(refs) == 5, str(refs))

    print("== 4. a healthy page is untouched by all of this")
    healthy = client.get("/")
    check("/ still returns 200", healthy.status_code == 200, str(healthy.status_code))
    check("/ sets no error reference", healthy.headers.get("x-error-ref") is None)

    print("== 5. the state the page claims is true: read-only, nothing touched")
    with patch.object(dashboard, "scalp_context", side_effect=RuntimeError("boom")):
        body = client.get("/scalp").text
    check("says nothing was changed", "Nothing was changed" in body)
    check("calls itself read-only", "read-only" in body)

    print()
    print(f"{len(PASSED)} passed; {len(FAILED)} failed")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
