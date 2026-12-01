# Architecture

Gold is the default instance. BTC is a second instance of the same engine, not a second engine.

```
run.py                         engine loop (risk gates, kill switch, stale-tick, backoff)
  mt5_bridge.MT5Bridge         RPyC :18812 → mt5server.exe (Wine) → MT5
  strategy.ScalpStrategy       gold shape: M5 EMA200, RSI pullback, ATR, session, closed bar
  paper.PaperAccount           FORWARD_TEST fills, logs/paper_account.json
                               (geometry guards, atomic save, optional TIME exit)
  live_ledger.LiveLedger       LIVE realized PnL, logs/live_ledger.json
  spread_gate.py               entry veto + dashboard banner (does not change the gate)
  logger.py                    logs/{system,trades}.jsonl, live_status.json, …
dashboard.py                   :8088 — Overview + Scalp + Gold Price + BTC Price +
                               Readiness. File-backed views stay read-only; `/gold`
                               opens a bounded RPyC client for configured-symbol
                               OHLC reads only (no MT5 lifecycle/orders/account)
scalp_view.py                  read-only projections for the Scalp tab: the open
                               trade and the paired win/loss record (no new state)
gold_view.py                   pure read-only Gold candle analytics. Active `/gold`
                               injects MT5 broker candles for config.SYMBOL and
                               fails closed with no Yahoo/spot fallback; the
                               standalone default Yahoo/GC=F diagnostic remains
                               isolated from the dashboard route
deploy.sh                      manual deploy: git pull --ff-only; restart only if a runtime path changed
tools/autosync.sh              cron: publish paper state, merge origin/main behind a smoke gate
plans/gold.json                machine-readable execution plan (phases, exit gates,
plans/btc.json                 blockers, hard rules) — read by tools/, inert for services
tools/execution_plan.py        resolves "follow execution plan <book>" into a brief;
                               validates the plans (fail closed); read-only, stdlib
tools/smoke_test.py            the deploy gate (hermetic suites + engine imports)
tools/check_data.py            read-only ledger/state integrity
tools/ledger_export.py         distils logger's event log into logs/ledger.jsonl (published)
tools/repair_phantom_ledger.py quarantine + restore (dry run by default)
risk_sizer.py                  LIVE %-risk lot sizing (RISK_PCT=0 disables it)

btc/run.py                     shim: btc/config.py becomes `config`, then root run.main()
btc/dashboard.py               same shim, :8089
btc/strategy_btc.py            DonchianBreakoutStrategy, inert until BTC_STRATEGY=donchian
btc/_instance.py               sys.modules["config"] swap, so research scripts cannot grab gold
```

### Gold dashboard candle boundary

`dashboard.gold_price_context()` creates a short-lived `_ReadOnlyMT5GoldFeed`
against the configured RPyC host/port and reads only `symbol_info(config.SYMBOL)`
and `copy_rates_from_pos()` for native M1/M5/M15/H1/D1 charts (`last_error()`
is used only to explain empty rate responses). The dashboard closes its RPyC
socket after each build; it never constructs `MT5Bridge`, calls
MT5 `initialize`/`symbol_select`/`shutdown`, reads account or positions, or calls
order methods. `gold_view.build()` receives that feed as an injected provider,
labels every series from the configured symbol, derives 2m/3m/4m from M1 and 4h
from H1, and disables the Yahoo/public-spot fallback for this route. An
unavailable bridge/history is an honest fail-closed response. This separation
is viewer-only: no strategy, execution or `TRADING_MODE` input is changed.

Every engine module does a bare `import config`. Whichever `config.py` is registered first is the instance. `btc/tool.py` is how research runs under the BTC config. Do not `import config` from a script that has already imported the gold one.

Shared on purpose: bridge, loop, paper book, ledger, dashboard app (both views),
deploy, systemd pattern.
Not shared: magic number, log dir, contract size, session filter, spread gate, strategy params.
`portfolio.py` is the only module that reads both log dirs. It is a combined-account brake, not a strategy.

Adding a third symbol means another instance dir with its own `config.py` and launcher, not a copy of the engine. The `import config` swap is the fragile part; do not paper over it with another `sys.path` insert.

## Services

| Unit | Entry | Port |
|---|---|---|
| `scalper-bot` | `/root/scalper/run.py` | dashboard 8088 |
| `scalper-dashboard` | `dashboard.py` | 8088 (`/` overview, `/scalp` record) |
| `scalper-btc-bot` | `/root/scalper/btc/run.py` | — |
| `scalper-btc-dashboard` | `btc/dashboard.py` | 8089 |

`deploy.sh` defaults to the gold units. BTC is restarted only when `DEPLOY_SERVICES` names it. A failed pull does not restart anything.

## Image patches not in git

The running MT5 image is not stock `lprett/mt5linux`. Two patches are baked in (fifo recreate, `config.sh` return code). If the container is recreated from upstream, re-apply both or it crash-loops. Write-up: `docs/archive/HANDOFF_2026-10-07.md` §4.
