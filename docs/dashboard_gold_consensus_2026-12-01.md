# Dashboard `/gold/consensus` — Gold-only, read-only Gold Consensus (2026-12-01)

## Decision and scope

A new **Gold Consensus** tab (`/gold/consensus`, `/api/gold/consensus`) shows a
descriptive read of Gold price action: three evidence families — trend,
momentum and price structure — each cast at most one vote per timeframe on
1m (fast timing), 5m (main context), 15m and 1h (higher-timeframe context).
The timeframes are *compared* against the 5m context, never summed into a
majority; a 1m result never overrides 5m/15m/1h.

It is **viewer-only and Gold-only**. Nothing on the page is a signal, a
probability, evidence of edge, a strategy gate or an engine input. No order,
sizing, account/position read, `TRADING_MODE` or execution setting is touched.
Both books stay `FORWARD_TEST`; LIVE remains NO-GO. The tab is offered only on
the Gold instance (`config.SYMBOL == "GOLD"`, via the existing
`dashboard.book_kind()`); on the BTC dashboard the nav link is absent and the
route fails closed without building a feed.

## Data path (reused, not duplicated)

`dashboard.gold_consensus_context()` creates the same short-lived
`_ReadOnlyMT5GoldFeed` that `/gold` uses, for the configured `SYMBOL`, and
calls `gold_view.build(..., data_dir=None, live_fetch=False,
include_spot_proxy=False, include_bars=True)` against the shared 60 s candle
cache (`_GOLD_MT5_CACHE`), so a consensus render usually costs no extra MT5
read beyond the Gold Price tab. The only change to `gold_view` is the opt-in
`include_bars` flag, which returns the already-rendered `bars_by_tf` series;
it changes nothing about what is fetched, rendered or served by `/api/gold`
(default off). The adapter still calls only `symbol_info()` and
`copy_rates_from_pos()` (plus `last_error()` for an empty response) and closes
only its own RPyC socket.

`gold_consensus.build(view)` accepts **only** `source_mode == "mt5"` views; a
Yahoo/public view is rejected fail-closed and nothing is ever fetched by the
module (stdlib-only: `math`, `datetime`, the shared `btc_view` indicators and
`gold_view`'s constants/parser). The standalone `gold_view.build()` Yahoo
diagnostic is unchanged and is not used by the route.

## Broker server time → UTC (2026-12-01 live finding)

The first live render on the MT5 box showed `1m data unavailable — the newest
1m bar is dated in the future (-119.1 min ahead); timestamps disagree with this
host's clock` on every timeframe. MT5's `copy_rates_from_pos()` stamps bars in
the **broker's server time** (XM: GMT+2 winter / GMT+3 summer —
`docs/btc_market_reference_2026-10-03.md`), which the adapter had formatted as
UTC: 120 min offset minus the ~50 s the forming bar had been open. The M1
clock check was correct; the labelling was not.

Resolution (adapter-level, shared by `/gold` and `/gold/consensus`):

* `infer_server_offset_seconds(newest_1m_stamp, now)` → `(offset, reason)`.
  `offset = round((newest − now) / 900) × 900` (zone offsets are 15-min
  multiples; |offset| ≤ 14 h), accepted only when `now + offset − newest` lies
  in `[−30 s, 125 s]`, i.e. the newest 1m bar is the forming one (0–60 s) or
  at most one bar behind. A 10-min-late feed, a weekend-old bar or a bar
  stamped ahead of the host yields `None` with the reason.
* Only the 1m read infers. 5m/15m/1h/1d reuse the instance's value, else the
  process's last-known value if younger than 7 days. A failed inference never
  erases the last-known value; the label states that it was reused and why.
* With no offset, stamps stay raw server time, `time_basis` says
  `broker server time with the UTC offset NOT inferred (…)` and the existing
  future-stamp / stale gates fail closed exactly as before.
* Residual ambiguity: the quantization cannot distinguish a live feed from one
  delayed by a whole zone multiple (≈15 min). The live-bar window makes that
  the only case, and the result is then a 15-min stamp error flagged nowhere —
  documented rather than hidden; a `symbol_info_tick()`-based offset would
  remove it but adds an MT5 call outside the viewer's read set.

Nothing in `gold_view.check_1m_feed`, the future-stamp gate in
`gold_consensus.split_candles`, or any stale threshold was changed.

## Closed candles and data states

* A candle is **definitely closed** once its window has ended plus a 5 s
  grace (`CLOSED_GRACE_SECONDS`). The newest forming candle is reported
  (`candles.forming_bar`, close so far) and excluded from every vote.
* **Stale**: the newest closed candle older than the limit gets no vote — 1m
  keeps the Gold page's existing `STALE_AFTER_MINUTES` (10 min) and its stale
  flag; 5m/15m/1h use six candles of their own size (30 / 90 / 360 min).
* **Invalid** OHLC (non-positive, non-finite, high/low inconsistent) and
  **future-dated** candles are excluded and labelled; a future-dated or
  non-monotonic (duplicate/out-of-order) series fails the whole timeframe.
* **1m reuses the existing M1 verification**: the 1m vote exists only when
  `gold_view.check_1m_feed()` passed in the same build (`minute.feed_ok`:
  ≥ 120 bars, ≥ 60 min span, ≥ 97 % one-minute alignment, ≥ 99 % unique
  stamps, sane clock, ≤ 0.35 % M1-vs-M5 close agreement). A failure withholds
  the 1m vote with the reason; nothing is relaxed.
* Timeframe status (`ok` / `stale` / `insufficient` / `invalid` /
  `unavailable`) and the reason are shown per timeframe; any non-`ok` status
  yields **INSUFFICIENT DATA**.

## Voting design

| Family | Indicators (closed candles) | One vote when | Min closed |
|---|---|---|---|
| Trend | Close vs EMA(20); EMA(20) vs EMA(50); EMA(20) 5-candle slope (flat inside ±0.1 × ATR) | ≥ 2 of 3 agree | 50 |
| Momentum | RSI(14) ≥ 55 / ≤ 45; 5-candle change ≥ +0.5 / ≤ −0.5 × ATR(14) | both agree | 20 |
| Price structure | Close in upper/lower third of the 20-candle range; 5-candle swing HH+HL / LH+LL vs the prior 5 | both agree | 30 |

* Equal family weights (1 / 1 / 1). A family with several agreeing indicators
  still casts **one** vote; it abstains below its own minimum.
* Per timeframe: ≥ 2 bullish → **BULLISH**; ≥ 2 bearish → **BEARISH**; votes on
  both sides with no pair, or no pair agreeing → **MIXED / NO CONSENSUS**
  (reason names the conflict or the lone vote); fewer than two families able
  to evaluate → **INSUFFICIENT DATA**.
* **Volatility / data quality add caution labels only** (ATR(14) ≥ 1.25× or
  ≤ 0.78× its trailing 50-candle mean; forming candle excluded; invalid
  candles; gaps; abstentions; stale/insufficient). They never add or remove a
  vote — `combine_votes()` has no caution input.
* **Cross-timeframe picture** (5m main context): `ALIGNED` (5m direction,
  ≥ 1 higher timeframe agrees, none conflicts), `CONFLICT` (a higher timeframe
  reads the other way), `SINGLE TIMEFRAME` (no higher-timeframe direction),
  `NO DIRECTION` (5m has no consensus), `INSUFFICIENT DATA` (5m unusable).
  1m is listed separately as fast timing with its relation to 5m and never
  changes the picture. The "n of 3 context timeframes" figure is a
  descriptive count, labelled as not a probability and not a majority vote.

The rules, family definitions, per-family reasons and individual indicator
readings are rendered on the page and present in the JSON payload.

## Top-of-page A+ Consensus Trade Setup (`trade_setup`)

At the top of `/gold/consensus` (above the Cross-Timeframe Picture) and in
`/api/gold/consensus` (`trade_setup`), `gold_consensus.build_trade_setup()`
synthesises a read-only, closed-candle Gold (XAUUSD) setup card with explicit
**Entry**, **Stop Loss**, **Take Profit ladder (TP1 / TP2 / TP3)**, **patience
("wait for good conditions") checklist**, and **validity window**:

* **6-Gate A+ Readiness Checklist**:
  1. Multi-timeframe consensus aligned (`ALIGNED` on 5m + ≥1 of 15m/1h, zero HTF conflict).
  2. Independent 5m family conviction (≥ 2 of 3 equal-weight families agreeing on closed 5m candles).
  3. Prime London / New York Gold liquidity session (`07:00–20:00 UTC`, Mon–Fri, flat from Friday `20:00 UTC` weekend-gap cutoff).
  4. Healthy 5m ATR(14) volatility regime (not in a ≤ 0.78× compressed squeeze).
  5. Unstretched 5m EMA(20) value-zone location (not chasing > 0.65× ATR from EMA(20) or RSI ≥ 72 / ≤ 28; otherwise stalks a limit pullback/rally to EMA(20)) **and** an honest structural stop inside the `2.20×ATR` A+ cap. If the 10-candle structure needs a wider stop, the gate fails and the card stands aside — it never pulls the stop inside the swing.
  6. Verified 1m fast timing confirmation (`status == "ok"` and not actively conflicting with 5m).
* **States**: `A+ SETUP READY` (all 6 gates pass), `WAIT FOR ENTRY / PULLBACK`
  (core MTF + session + volatility pass, waiting for price to dip into the
  5m EMA(20) zone or for a 1m counter-move to finish), `WAIT FOR GOOD CONDITIONS`
  (stands aside with the exact missing condition when timeframes conflict, lack
  direction, or sit in off-peak Asian/rollover/weekend hours), and `UNAVAILABLE`
  (fail-closed when closed 5m MT5 candles are missing or stale).
* **Entry, Stop Loss & Take Profit geometry** (from closed 5m candles only):
  * **Entry**: 5m EMA(20) value zone (close when unstretched inside zone; limit
    pullback `EMA(20) ± 0.15×ATR` when stretched; stop reclaim `EMA(20) ± 0.10×ATR`
    when counter-side).
  * **Stop Loss (1R)**: anchored beyond the 10-candle 5m swing low/high ±
    `0.25×ATR(14)` buffer, with a `1.50×ATR` floor against Gold stop sweeps.
    The old `2.20×ATR` cap no longer moves the stop: when structure requires
    more than the cap, the structural stop remains visible and the setup is
    `WAIT FOR GOOD CONDITIONS` rather than silently tightening risk.
  * **Take Profit ladder**: **TP1 = +1.5R** (scale out & ratchet Stop Loss to
    breakeven at entry, matching the repo's measured `BE_TRIGGER_R = 1.5`),
    **TP2 = +2.5R** (primary target), **TP3 = +3.5R** (session trend runner).
    A descriptive **target-path** check warns when the 20-candle range high/low
    sits between entry and a TP; it never moves the target or adds a gate.
  * **Identity / revisions**: `setup_id` names side + anchor, `levels_id` is a
    fingerprint of the Entry/SL/TP geometry and `levels_as_of` names the closed
    candle that produced it. A new 5m close can revise levels; Telegram sends a
    **REVISED LEVELS** card when the move is material (≥ `0.25 × 5m ATR`, or the
    order type changes) unless `TELEGRAM_NOTIFY_REVISIONS=0`.
* **How long the setup is valid**: anchored to the newest definitely closed 5m
  candle (`anchor_closed_at`) and valid for **6 closed 5m candles (30 minutes)**
  with a live countdown (`expires_at`, `remaining_seconds`, `next_5m_in_seconds`),
  plus immediate invalidation on a closed 5m breach of SL, HTF flip into
  `CONFLICT`, or Friday `20:00 UTC` / daily rollover cutoff.

Still strictly viewer-only: it places no orders, reads no account/positions, and
feeds no strategy or `TRADING_MODE` setting.

### 3-Beep Away-From-Desk Browser Notification (`templates/_gold_consensus_alerts.js.html`)

Inside `#consensus-trade-setup` at the top of `/gold/consensus`, an opt-in
**Consensus Setup Alert & 3-Beep Sound Bar** (`#consensus-alerts`) supports
monitoring from away from the desk:

* **Controls & Persistence (`scalper_gold_consensus_alerts_v1` in `localStorage`)**:
  `Alerts: ON (3 Beeps)` / `Alerts: OFF`, `Sound: ON` / `Sound: Muted`,
  `Volume` slider (default `85%`), **Test 3 Beeps** button (unlocks Web Audio
  `AudioContext` under browser autoplay policy and previews the chime),
  optional desktop `Notify: ON/OFF` (`Notification` API), `Check Now`, and
  trigger checkboxes (`3 beeps on A+ SETUP READY` [default ON],
  `3 beeps on STALKING`, and `Repeat every 5m close while A+ stays active`).
* **3-Beep Web Audio Pattern (`playThreeBeeps`)**: schedules **3 crisp,
  sequentially spaced triangle-wave beeps** (`0.20 s` tone, `0.34 s` step) —
  ascending `[784, 880, 1046.5] Hz` for `BUY` and descending `[988, 880, 740] Hz`
  for `SELL` — deduplicated per `(status_code, side, anchor_closed_at)` so a
  single 5m candle never spams repeated 30-second polls.
* **Preserving Unlocked Audio While Away From Desk**: browsers suspend or
  destroy `AudioContext` on full-page navigation/reload. Turning **Alerts: ON**
  automatically pauses `/gold/consensus`'s 60-second full-page reload
  (`window.__goldConsensusRefreshCtrl.pause()`) and polls `/api/gold/consensus`
  every 30 seconds (`cache: 'no-store'`), updating the `#consensus-trade-setup`
  headline, Entry/SL/TP1–TP3 cards, ladder, 6-gate checklist, countdown timers,
  and header timestamp in place without losing speaker audio. Turning
  **Alerts: OFF** resumes standard 60-second page refresh.
* **Hermetic Verification**: `node tools/check_gold_consensus_alerts.js`
  verifies the 3-beep oscillator count/spacing, autoplay unlock, full-page
  refresh pause/resume, A+ BUY/SELL transitions, per-anchor deduplication,
  optional 5m repeat mode, mute, and fail-closed behaviour when MT5 data is
  unavailable.

### Telegram notification (`telegram_notify.py`, `tools/gold_consensus_telegram.py`)

The 3-beep bar needs a browser with the tab open. Telegram does not: a
server-side one-shot rebuilds the identical `/gold/consensus` payload every
minute and posts a card on a state transition.

**Why a separate timer, not the dashboard route or a thread inside it.** The
only component that already builds the setup card is the dashboard, but its
route is request-driven (nothing fires with the tab closed), and a background
thread inside uvicorn would tie notification lifetime to viewer restarts and
make the state machine harder to reason about. `scalper-gold-telegram.timer`
(`OnCalendar=*-*-* *:*:15`, `Persistent=false`) starts
`tools/gold_consensus_telegram.py` as a oneshot instead: it imports
`dashboard`, calls `gold_consensus_context()` — the same
`_ReadOnlyMT5GoldFeed`, the same 60 s candle cache module, the same
`gold_consensus.build()` — so a card can never disagree with the page, then
applies the rules below. A crash or a Telegram outage cannot touch the viewer
or either book. The dashboard only *displays* the notifier's state.

**Configuration** (`telegram_notify.load_telegram_config()`): process env
first, then the repo's `.env` parsed by a small dotenv reader that strips the
surrounding quotes the user's format uses (`TELEGRAM_BOT_TOKEN="…"`). Empty
placeholders are *not configured* — the tool exits 0 quietly and the page says
so. Optional: `TELEGRAM_TIMEZONE` (IANA; adds a second clock to every time in
the card, default UTC), `TELEGRAM_NOTIFY_READY` / `_STALKING` / `_STAND_DOWN`
(defaults on), `TELEGRAM_SETUP_REPEAT` (default off).

**Transition rules** (`decide()`, pure, pinned-clock testable; `prev` is the
last *successfully sent* card in `logs/telegram_setup_state.json`):

| Page state now | Previous card | Action |
|---|---|---|
| `A+ SETUP READY` (BUY/SELL) | none / other side / stand-down | **send** full card |
| `A+ SETUP READY`, same side | READY still inside its 30-min validity | skip (dedup) — also on new 5m anchors |
| `A+ SETUP READY`, same side | levels moved ≥ `0.25 × 5m ATR`, or order type changed | **send REVISED LEVELS** (unless `TELEGRAM_NOTIFY_REVISIONS=0`) |
| `A+ SETUP READY`, same side, new anchor | READY whose validity has passed | **send** (re-armed), or on every anchor with `TELEGRAM_SETUP_REPEAT=1` |
| `WAIT FOR ENTRY / PULLBACK` | none / other side / READY (a downgrade carries the levels) | **send** heads-up |
| `WAIT FOR ENTRY / PULLBACK`, same side | heads-up < 30 min ago | skip |
| `WAIT FOR GOOD CONDITIONS` | READY or heads-up | **send** stand-down quoting the earlier levels |
| `WAIT FOR GOOD CONDITIONS` | none / stand-down | nothing |
| `UNAVAILABLE` (no closed 5m) | anything | nothing, **state kept** — a dead feed never produces a false stand-down, and the earlier card is still there to stand down when the feed returns |

A failed Telegram POST leaves `prev` unchanged, so the next tick retries
instead of forgetting the card; the unit shows failed (`exit 1`) for
visibility. A `flock` on the state file stops a manual run and the timer from
double-sending.

**The card** (HTML parse mode, every dynamic value escaped, one plain-text
retry if Telegram rejects the entities, 4096-char cap): status line with the
side, **Entry** + zone + order type, **Stop Loss** (1R distance, ×ATR),
**TP1** (+1.5R → SL to BE), **TP2** (+2.5R primary), **TP3** (+3.5R runner),
**Valid until** + minutes left + the anchor 5m close, session / gates /
consensus / picture / next 5m close, the trigger and invalidation text, and the
same disclaimer the page carries. The heads-up carries zone / SL / TPs and the
missing gates; the stand-down carries the earlier levels with *do not enter on
them* and why the setup ended.

**Secrets.** The token is redacted from every description, masked
(`123456789:AAH…xyz`) in `--status`, the journal, the state file and the page;
the chat id is masked to its last four digits. `status_snapshot()` is the only
thing the dashboard calls — it never sends.

**On the page**: a read-only line inside `#consensus-alerts` — `Telegram:
armed · chat ••••4321 · bot 123456789:…xyz · last sent … (ready BUY) ·
scalper-gold-telegram.timer`, or `Telegram: not configured` with the exact
steps — refreshed by the existing 30 s poll (`telegram` on
`/api/gold/consensus`). On a non-Gold instance it is absent.

**Deploy classification.** `telegram_notify.py` is imported by `dashboard.py`
and therefore listed as a viewer input in `deploy.sh` / `tools/autosync.sh`
(both dashboards restart, neither book). `tools/gold_consensus_telegram.py`
is inert (`tools/`). `services/*` was missing from every inert list: unit
files are repo-side templates that nothing installs (the `/etc/systemd/system`
copies are applied by hand), so they are now inert for every unit — otherwise
the fail-safe default would have stopped and restarted both trading books when
these two unit files merged.

## Read-only and safety boundaries

No order call, strategy gate, engine input, account/position read, MT5
`initialize`/`symbol_select`/`shutdown`, `MT5Bridge` construction, or change
to `TRADING_MODE` / execution settings. `config.py` and `btc/config.py` keep
`TRADING_MODE = "FORWARD_TEST"`. `deploy.sh` and `tools/autosync.sh` list
`gold_consensus.py` as a viewer-only input (dashboards restart, neither book),
exactly like `gold_view.py`.

## Verification (mocked; no live MT5 request was made)

* `tests/test_gold_consensus.py` (57 checks, stdlib-only, pinned clock):
  bullish / bearish / lone-vote / flat / within-timeframe conflict /
  insufficient tapes; `combine_votes` rule table; family independence and
  equal weights; closed/forming/stale/invalid/future/duplicate candles;
  failed, missing and stale-flagged M1 verification; cross-timeframe
  aligned / 1m-conflict-does-not-overrule / 1h-conflict / single / no
  direction / stale-5m; volatility and data cautions add no vote;
  configured-symbol labels; Yahoo view rejected; no candle series → no vote;
  integration through `gold_view.build(include_bars=True)` with a mocked
  MT5-style fetcher; AST import/I/O scan; zero files written.
* `tests/test_telegram_notify.py` (183 checks, stdlib-only, fake Bot API,
  pinned clock, temp dirs): dotenv parsing with quotes / `export` / inline
  comments / empty placeholders; env-over-file precedence; masked token and
  chat id; timezone label and cross-day clock; every card's content, HTML
  escaping and the 4096 cap; transport 200 / 400-parse-retry / 401 / 429 /
  5xx / network (never raises, token redacted); `getMe` + test card; the full
  transition table above incl. re-arm, side flip, repeat, toggles and the
  no-false-stand-down rule; state round-trip, corrupt file, atomic write; the
  one-shot runner (`--dry-run` posts nothing and writes nothing, a failed send
  keeps `prev`, success persists it, `--repeat` override, lock, context error,
  non-Gold); `main()` end to end with a fake context and fake opener (exit 0 /
  1 / 2 semantics); AST scans (stdlib-only imports, no engine import, no
  order/account/`TRADING_MODE` token in code); the unit files and classifier
  lists.
* `tests/test_gold_consensus_route.py` (9 cases, fastapi + mocked RPyC):
  configured-symbol labels and nav link; offline fail-closed page/API without
  public-feed wording; Gold-only gating (no feed constructed on a BTC
  instance, nav link hidden); adapter call allow-list (no lifecycle/account/
  position/order call), route source free of order/`TRADING_MODE` references,
  both configs `FORWARD_TEST`, nothing written under `LOG_DIR`; shared-cache
  behaviour; the `telegram` status line — armed / not configured / masked
  identifiers / absent on a non-Gold instance / nothing written by the route.
* `tools/smoke_test.py` 30/30 (0 skipped) with `gold_consensus` and
  `telegram_notify` in the import check and the suites registered;
  `tests/test_deploy_services.sh` 62/62 and `tests/test_autosync.sh` 115/115
  (viewer-only cases for `telegram_notify.py`, inert `tools/` + `services/*`);
  `tools/execution_plan.py --validate` OK; `git diff --check` clean.

Live broker behaviour can only be checked on the MT5-connected box
(`RUNBOOK.md` → "`/gold/consensus`"). This checkout made no such check.
