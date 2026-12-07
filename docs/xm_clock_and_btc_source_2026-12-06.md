# XM broker clock and the native BTCUSD source — evidence, 2026-12-06

Companion to `docs/xm_quote_feed.md`. This note holds the numbers and how to
reproduce them; the other file holds the operating rules. Nothing here changed a
strategy, a service unit, `TRADING_MODE`, `MAX_SPREAD_POINTS`, the bots or the
old MT5 container. Both books stay `FORWARD_TEST`; LIVE remains **NO-GO**.

## 1. Question

Before `/btc`, `/btc/consensus` or a Telegram card may read XM's own BTCUSD
candles, two things must be answerable without guessing:

1. **What broker-clock offset applies to each candle, and how well is that
   known?**
2. **Is the newest candle actually current, or only the publisher?**

## 2. What was measured

### 2.1 Offset record (published quote logs)

Source: `shashidaren/gold-trading-bot`, `xm_data/quotes-YYYY-MM-DD.csv`, commit
`f01a084321eca9a96f550bf655cbad680602f591`. Columns used: `ts_utc`,
`srv_offset_s`, `flags`. Kept rows: non-empty offset and no
`STALE`/`NOOFFSET`/`NOQUOTE`/`BADQUOTE`.

| | |
|---|---|
| Files read | 18 (`quotes-2026-10-13` … `quotes-2026-12-04`, sampled days) |
| Valid observations | 36,195 |
| First / last observation | `2026-10-13 15:48:30Z` / `2026-12-04 21:59:30Z` |
| Offsets seen | `+03:00` (8,906 rows), `+02:00` (27,289 rows) |
| Plate change | `+03:00` last valid `2026-10-23 20:59:30Z` → `+02:00` first valid `2026-10-25 22:00:30Z` |
| Switch instant | **not observed**; inside a 3-day weekend band |
| Agreement with the London (EET/EEST) rule at each row's instant | **36,195 / 36,195 rows**, 0 mismatches |

The band matters: Friday 23:59 server clock is 20:59 UTC on +03:00, and the
weekend rows are market-closed (`STALE` with the old offset still stamped), so
the record cannot place the switch more precisely than "some time after Friday
20:59:30Z and no later than Sunday 22:00:30Z". The converter therefore refuses
every candle inside that band.

Reduced, committed form: `docs/xm_clock_evidence_2026-12-06.json` (per-file row
counts, the two runs, the one change). The CSVs themselves are not committed.

Reproduce:

```bash
# cwd: a checkout of the Gold repository at the pinned commit, or any folder of
# quotes-*.csv copied from it (read-only)
python3 tools/xm_clock_evidence.py record --csv-dir <dir> --out /tmp/evidence.json
python3 tools/xm_clock_evidence.py explain --evidence /tmp/evidence.json \
  --now 2026-12-06T23:00:00Z
python3 tools/xm_clock_evidence.py --self-test          # 22/22
python3 tests/test_xm_clock_evidence.py                 # 17 tests
```

### 2.2 The second, independent anchor

This repo's own `/gold` MT5 feed printed its Friday close at `2026-11-27 22:00`
broker clock (`STATUS.md`, 2026-12-01 entry). `22:00 + 02:00 = 23:59` server
clock — XM's London close — in the winter plate the log had already switched to.
Recorded in the evidence as `anchor`, used to explain the plate; **not** used as
a source of offsets, and it does not narrow the band.

### 2.3 Candle freshness (the second question)

Freshness is judged on the tape, per timeframe, after the offset is removed:

| Condition | Verdict |
|---|---|
| newest candle > 5 min in the future | refused — host/broker clock disagree |
| newest candle older than 2 × its own bar size | refused — delayed or market shut |
| bar not aligned to its timeframe on the broker clock | refused |
| newest candle opened < 1 bar ago | `ok`, labelled `newest_looks_forming` |
| otherwise | `ok`, age reported |

Daily and 4-hour series that start before the first recorded observation are
trimmed to the proven window; the count is returned (`trimmed.kept`,
`trimmed.dropped`) and stated on the page. With 300-bar snapshots on the
recorded window that is roughly 50 of 300 daily bars and 286 of 300 4-hour bars
kept — the exact numbers depend on the snapshot time.

## 3. What this does and does not establish

**Established**

* XM's server clock matched the London rule on every one of 36,195 independent
  observations spanning both plates.
* The current plate is +02:00, proven from 2026-10-25 22:15Z onward.
* The summer plate is proven inside its own observed run.
* A wrong offset cannot silently pass: uncovered, off-grid, future-dated and
  stale candles all fail closed, and evidence older than a rule switch is
  refused.

**Not established (and stated on every affected surface)**

* The offsets are the other repository's **Gold collector**, not this BTC
  terminal: account, server name and terminal build remain unverified. The view
  needs an operator-stated server name before it will convert at all.
* The exact switch instant, and every switch before 2026-10-13.
* That a fresh publisher means fresh candles — that is what the tape check
  above is for.
* That XM BTCUSD's CFD prices, spreads or tick volume are interchangeable with
  spot BTC-USD or exchange volume. They are not, and the pages say so.
* Any strategy conclusion. Nothing here is evidence of edge; the A+ card's
  geometry is untouched and its `$120` ATR floor still rests on the reference
  spread constant `btc_view.REF_CFD_SPREAD_USD`, not a measured XM spread.

## 4. What changed in code

| File | Change |
|---|---|
| `tools/xm_clock_evidence.py` | New: `record` / `explain` / `intervals`, bounded runs, rule-transition guard, explicit trim, live-edge growth to the end of the bar containing *now*, 22-check self-test |
| `docs/xm_clock_evidence_2026-12-06.json` | New: the reduced offset record above |
| `xm_quotes.py` | New `read_btc_history_utc()` (UTC + freshness + trim), operator claims file, allow-listed dashboard switch file loader; `read_btc_history()` unchanged |
| `btc_view.py` | `build()` split into fetch + `assemble()`; new `build_xm()` and `clock_source()`; broker payload labels (CFD, tick count, broker day boundary) |
| `btc_consensus.py` | Accepts the broker source with source/symbol matching, XM price/volume/clock notes, `price_basis` stamp on the setup card |
| `telegram_notify.py` | CFD card title and disclaimer; a stand-down quotes the earlier card's own source; STALKING card gains the disclaimer line |
| `dashboard.py` | One-time source switch for `/btc` and `/btc/consensus`; `/api/xm/btc/candles?utc=1` |
| `templates/btc_price.html`, `templates/btc_consensus.html` | Symbol/source labels driven by the payload, no hard-coded "public BTC-USD" |
| `btc_consensus.py`, `templates/_btc_consensus_alerts.js.html`, `tools/check_btc_consensus_alerts.js` | The fail-closed setup card and the 3-beep alert JS name the instrument the payload actually carries (`XM BTCUSD (CFD)` under `xm`); the public wording is unchanged |
| `tests/test_gold_route.py` | Fixed a wall-clock flake (not a regression): the 1m "forming" flag was asserted at one instant, which is false in the last seconds of a minute; reproduced on base `e736d78` and now pinned as a rule around the request window |
| `services/scalper-xm-clock.env.example` | New: hand-installed dashboard switches (no unit edited) |
| `tools/xm_btc_probe.py` | New: read-only host freshness/clock probe, `--write-clock` |
| `deploy.sh`, `tools/autosync.sh`, `tests/test_deploy_services.sh`, `tools/smoke_test.py` | `services/*.env` pinned inert; three new suites in the gate |

## 5. Verification run here (sandbox, no box, no network to XM)

* `tools/xm_clock_evidence.py --self-test` 22/22.
* `tests/test_xm_clock_evidence.py` 18 tests OK.
* `tests/test_xm_btc_source.py` 20 tests OK (1 skip without fastapi).
* `tests/test_btc_source_route.py` 4 tests OK with fastapi/httpx.
* `tests/test_btc_view.py` 67/67, `tests/test_btc_consensus.py` 75/75,
  `tests/test_telegram_notify.py` 192/192,
  `tests/test_btc_consensus_telegram.py` 176/176.
* `tests/test_deploy_services.sh` 70/70, `tests/test_autosync.sh` 133/133,
* `node tools/check_btc_consensus_alerts.js` passes (with the new XM case).
* `tools/smoke_test.py` **PASSED (46 checks), nothing skipped** with the full
  dependency set installed for the run.
* `tools/execution_plan.py --validate` OK for both plans.
* Every XML/XM test is hermetic: fake snapshots in temp dirs, a pinned clock,
  no terminal, no sockets, no `logs/` writes.

## 6. What must happen on `scalping` (read-only until step 4)

1. Publishers running (foreground), per `docs/xm_quote_feed.md`.
2. `tools/xm_btc_probe.py --now --convert --server "<name>"` — freshness per
   timeframe and, if converting, the UTC edges.
3. `tools/xm_btc_probe.py --write-clock --server "<name>"` once.
4. Only if 2 and 3 are clean: `BTC_CLOCK_SOURCE=xm` in
   `/etc/scalper/xm-clock.env`, then restart the two dashboards only.
5. Rollback is deleting that line and restarting the dashboards: the public path
   is the default and was never changed.

Two harness flakes were seen in this sandbox and are **not** caused by this
change: `tests/test_autosync.sh` intermittently loses a `mkdir` in its own
`$TMP` between cases (a `systemctl stop` or a "learning report unchanged" line
then goes missing), and `tests/test_gold_route.py`'s 1m assertion was
wall-clock-dependent. The autosync flake reproduces on base `e736d78` (1 in ~6
runs) and was left alone rather than papered over; the gold one was fixed here.

Decision still open (recorded here, not resolved): whether the XM-sourced view
becomes the durable feed, which depends on the publishers becoming services and
on the server/account verification above. Until then the switch stays off and
the public path remains what the pages serve.
