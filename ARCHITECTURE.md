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
dashboard.py                   :8088 — Overview + Scalp + Gold Price + Gold Consensus +
                               BTC Price + Readiness. File-backed views stay read-only;
                               `/gold` and `/gold/consensus` open a bounded RPyC client
                               for configured-symbol OHLC reads only (no MT5
                               lifecycle/orders/account)
scalp_view.py                  read-only projections for the Scalp tab: the open
                               trade and the paired win/loss record (no new state)
gold_view.py                   pure read-only Gold candle analytics. Active `/gold`
                               injects MT5 broker candles for config.SYMBOL and
                               fails closed with no Yahoo/spot fallback; the
                               standalone default Yahoo/GC=F diagnostic remains
                               isolated from the dashboard route
gold_consensus.py              pure read-only Gold Consensus analytics for
                               `/gold/consensus`: closed-candle votes by three equal
                               families (trend/momentum/structure) on 1m/5m/15m/1h,
                               compared across timeframes, never counted. Consumes
                               `gold_view.build(include_bars=True)` from the same
                               MT5 feed/cache; fetches nothing, Gold-only, viewer-only.
                               A+ geometry keeps structural stops (never tightened to
                               the cap), target-path warnings and setup/level ids
telegram_notify.py             stdlib-only Telegram transport behind the A+ setup cards:
                               reads TELEGRAM_* from env/.env (quotes stripped), formats
                               the Entry/SL/TP cards, holds the transition + dedup rules
                               and posts once to the Bot API. Same-side READY cards
                               re-send as REVISED LEVELS on a material level move
                               (TELEGRAM_NOTIFY_REVISIONS=0 opts out). Imports nothing
                               from the engine; masks the token everywhere;
                               `status_snapshot()` feeds the read-only
                               "Telegram: armed" line on the page.
                               One profile per book (GOLD_PROFILE / BTC_PROFILE: label,
                               anchor timeframe, validity keys, re-arm window, state
                               file, timer unit); every function defaults to Gold
tools/gold_consensus_telegram.py  one-shot notifier (scalper-gold-telegram.timer, every
                               minute): `dashboard.gold_consensus_context()` → `decide()`
                               → `send_message()`; dedup memory in logs/telegram_setup_
                               state.json (flock'ed). Inert for every unit on deploy
tools/btc_consensus_telegram.py   the Bitcoin twin (scalper-btc-telegram.timer, every
                               five minutes at :45s on the 5m grid): `dashboard.btc_consensus_context()` →
                               `decide(profile=BTC_PROFILE)` → `send_message()`; 15m
                               anchor / 90-min validity; own dedup memory in
                               logs/telegram_btc_setup_state.json (never Gold's);
                               `TELEGRAM_BTC_ENABLED=0` silences it. Inert for every
                               unit on deploy
tools/engine_health_telegram.py  read-only local heartbeat monitor; autosync sends
                               deduplicated stale/unknown and recovery messages via
                               the shared Telegram Bot API; own ignored state file
deploy.sh                      manual deploy: git pull --ff-only; restart only if a runtime path changed
tools/autosync.sh              timer: publish paper state/report, merge origin/main behind a smoke gate,
                               and invoke the optional engine-health Telegram monitor
tools/learning_report.py       read-only report-only review of both books (published by autosync)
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
is used only to explain empty rate responses). Bar stamps arrive in the broker's
**server time**; the adapter infers the zone offset from the live 1m bar
(`infer_server_offset_seconds`, accepted only while that bar is 0–2 min old),
reuses a last-known value (≤ 7 d) when the live inference fails, and converts
every stamp to UTC before it leaves the adapter — or leaves it raw and labelled
when nothing can be inferred, so the existing clock checks fail closed. The
dashboard closes its RPyC
socket after each build; it never constructs `MT5Bridge`, calls
MT5 `initialize`/`symbol_select`/`shutdown`, reads account or positions, or calls
order methods. `gold_view.build()` receives that feed as an injected provider,
labels every series from the configured symbol, derives 2m/3m/4m from M1 and 4h
from H1, and disables the Yahoo/public-spot fallback for this route. An
unavailable bridge/history is an honest fail-closed response. This separation
is viewer-only: no strategy, execution or `TRADING_MODE` input is changed.

### Gold consensus boundary

`dashboard.gold_consensus_context()` reuses that exact path: one short-lived
`_ReadOnlyMT5GoldFeed` for `config.SYMBOL`, one `gold_view.build(...,
include_spot_proxy=False, include_bars=True)` call against the shared candle
cache, then `gold_consensus.build(view)` over the rendered series. The
consensus module is stdlib-only (`btc_view` indicators + `gold_view`
constants), performs no I/O, rejects any non-`mt5` view, votes only on
definitely closed candles, requires the existing M1 verification for the 1m
vote, and reports forming/stale/invalid/insufficient states instead of
guessing. It is offered only when `book_kind() == "gold"` (hidden and
fail-closed on the BTC dashboard) and `deploy.sh`/`autosync.sh` treat it as a
viewer input (dashboards restart, neither book). Its output is descriptive;
no engine, strategy, gate, order or `TRADING_MODE` path reads it.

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
| `scalper-gold-telegram.timer` → `.service` | `tools/gold_consensus_telegram.py` (oneshot, every minute) | — (outbound HTTPS to api.telegram.org only) |
| `scalper-btc-telegram.timer` → `.service` | `tools/btc_consensus_telegram.py` (oneshot, every 5 min at :45s on the 5m grid) | — (public BTC-USD feeds in, outbound HTTPS to api.telegram.org out) |
| `scalper-autosync.timer` → `.service` | `tools/autosync.sh` (every 15 min; invokes read-only engine-health Telegram alerts) | — (git publish + optional outbound HTTPS to api.telegram.org) |
| `scalper-btc-bot` | `/root/scalper/btc/run.py` | — |
| `scalper-btc-dashboard` | `btc/dashboard.py` | 8089 |

`deploy.sh` defaults to the gold units. BTC is restarted only when `DEPLOY_SERVICES` names it. A failed pull does not restart anything. `tools/*` and `services/*` are inert for every unit (nothing installs unit files automatically — the `/etc/systemd/system` copies are applied by hand, RUNBOOK), so the two setup notifiers and the engine-health monitor restart nothing on deploy. Engine-health alerts run inside the existing autosync timer; there is no extra unit. `telegram_notify.py` is a dashboard input like `gold_consensus.py` (both dashboards restart, neither book). `.env.example` is in **no** inert list: editing it fails safe and restarts both books, so the Telegram switches are documented in `RUNBOOK.md` rather than there.

## Image patches not in git

The running MT5 image is not stock `lprett/mt5linux`. Two patches are baked in (fifo recreate, `config.sh` return code). If the container is recreated from upstream, re-apply both or it crash-loops. Write-up: `docs/archive/HANDOFF_2026-10-07.md` §4.
