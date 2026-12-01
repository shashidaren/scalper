# Dashboard `/gold` — Gold feed 404 fix and public-proxy labelling (2026-11-30)

> **Further follow-up (2026-12-01):** the active dashboard now reads configured
> MT5 broker candles and no longer uses this Yahoo/`GC=F` path. See
> [`dashboard_gold_mt5_readonly_2026-12-01.md`](dashboard_gold_mt5_readonly_2026-12-01.md).

The **Gold Price** tab (`/gold`, `/api/gold`) failed closed with an HTTP 404 from
Yahoo Finance. The cause was the symbol, not the host: Yahoo no longer serves a
chart for **`XAUUSD=X`** (spot gold). The tab now reads a symbol Yahoo actually
serves and states exactly what that symbol is.

> **Follow-ups (2026-12-01):** The public spot quote was first separated from
> Yahoo candle closes (see the historical
> [`dashboard_gold_chart_integrity_2026-12-01.md`](dashboard_gold_chart_integrity_2026-12-01.md)),
> then the active dashboard switched to read-only MT5 candles for configured
> `config.SYMBOL`. See
> [`dashboard_gold_mt5_readonly_2026-12-01.md`](dashboard_gold_mt5_readonly_2026-12-01.md)
> for the current route; this file describes the standalone/legacy Yahoo path.

## 1. What was wrong

| | Before | After |
|---|---|---|
| Yahoo symbol | `XAUUSD=X` → **HTTP 404** | **`GC=F`** (COMEX front-month gold) |
| Yahoo host | `query1` only | `query1` → **`query2`** fallback, both errors reported |
| Price cross-check | none | public spot quote from `api.gold-api.com`, clearly labelled |
| Instrument labels | "XAUUSD spot proxy", sometimes "Bitcoin USD" | "Gold (COMEX futures proxy)" on every surface |

Two smaller defects were found while fixing it:

1. `btc_view.analyze_timeframe()` / `summarize_mtf()` hard-coded "Bitcoin USD"
   and "Bitcoin" in fallback names and sentences, so a Gold row could render
   `name: "Bitcoin USD"` and an offline Gold page said "Bitcoin multi-timeframe
   data unavailable". They now take `symbol` / `name` / `instrument` arguments
   whose **defaults are unchanged**, and `gold_view` passes Gold values.
2. `gold_view.py` was missing from the restart classifiers in `deploy.sh` and
   `tools/autosync.sh`. It is imported by `dashboard.py`, so it was treated as
   an unknown path — a `gold_view.py` merge could restart a **trading book**.
   It is now classified viewer-only: both dashboards restart, neither book does.

## 2. Feed order (fail closed)

`gold_view.fetch_bars()` reads, in order:

1. **Local fixture** — `data/gold_view/XAUUSD_<tf>.csv`, `gold_<tf>.csv` or
   `<tf>.csv`. Wins over live data, is labelled `local fixture`, and never
   receives the live spot overlay. This is the offline/replay path.
2. **TTL cache** (60 s per timeframe, bypassed by `?refresh=1`).
3. **Injected fetcher** — the test seam only.
4. **Yahoo Finance `GC=F`** via `charts_url()` on `query1`, then `query2`.
   `XAUUSD=X` is never requested; it survives only as `RETIRED_SYMBOLS` so the
   page and `/api/gold` can say why.
5. If Yahoo fails, the result is `ok: False` with every host's error. No price,
   bar, direction or level is invented.

`build()` adds **one** public spot quote per render (cached 30 s, failures
included) and uses it only to label the newest **5m** (else 15m) bar close. The
overlay widens that bar's high/low to contain the quote and flags it
`proxy_spot`. 1h/4h/1D stay pure futures prints.

## 3. What the page says

Every screen and the JSON API carry:

- `symbol: "GC=F"`, `display_symbol: "Gold (COMEX futures proxy)"`,
  `retired_symbols: ["XAUUSD=X"]`;
- `proxy_note` — "Public COMEX gold futures (GC=F) candles with a public spot
  quote cross-check. A read-only reference, **never the XM Gold CFD bid/ask**,
  an execution feed, a trade signal, or strategy-gate evidence.";
- `timeframe_note` — exchange-session futures bars, 4h resampled from 1h UTC;
- `spot_proxy` (or `null`) with `provider`, `price`, `updated_at`, `tf`, `label`
  and a note ending "A public price proxy, **not XM's bid/ask**";
- `spot_proxy_error` when the quote failed while candles succeeded.

`GC=F` is a futures contract with exchange hours and contract rolls: sessions
are partial and the price basis differs from spot. The tab is a reference, it
does not feed the strategy, and nothing on it is an execution price.

## 4. Read-only by construction

- stdlib-only plus the shared pure-Python indicators in `btc_view`; no
  `config`, `mt5_bridge`, `logger`, `paper`, `run`, `strategy` or `portfolio`
  import (asserted by AST in `tests/test_gold_view.py`);
- never reads `logs/`, `btc/logs/`, `plans/` or research CSVs; a full build in a
  probe directory writes **zero** files;
- never opens MT5/RPyC and never changes a parameter, unit or `TRADING_MODE`.

## 5. Verification

```bash
python3 tests/test_gold_view.py        # 60 checks, stdlib only, urllib faked
python3 tests/test_gold_route.py       # 4 route cases, fastapi TestClient
bash tests/test_deploy_services.sh     # 57/57 (gold_view_restarts_both_dashboards)
bash tests/test_autosync.sh            # 101 checks (4c: gold_view.py is viewer-only)
mt5env/bin/python tools/smoke_test.py  # 27/27 (gold view + gold route added)
python3 tools/execution_plan.py --validate
```

`tests/test_gold_view.py` fakes `urllib.request.urlopen`, so the 404 regression
is caught with **no network**: a wrong symbol, a missing `query2` fallback, an
unlabelled proxy price or a Gold page that says "Bitcoin" fails the deploy gate.

## 6. Not changed

No strategy parameter, `MAX_SPREAD_POINTS`, `TRADING_MODE`, service unit,
`plans/gold.json` phase or `plans/btc.json` phase was touched. The fix is
viewer-only: dashboards restart on deploy, the books do not. LIVE remains
**NO-GO**; nothing here is evidence toward it.
