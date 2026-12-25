# Changelog — GOLD live trade guide

The one place to look for what changed. Newest first. Every merged PR adds
an entry here; the running server shows this file at `/changelog` and the
build it is running in the dashboard footer.

Format per entry: **date · PR** — what changed, and *why* (the assumption it
corrected, when there was one).

---

## ⏰ Pending — at next market open: run through this file, work the pending issues, then merge

- **Reminder is live in the app:** while the market is open, the dashboard
  footer and the terminal screen show `⏰ Reminder — market open: run through
  CHANGELOG.md pending issues (docs/dashboard.md §10) before merging`
  (`gold_bot.timing.MARKET_OPEN_REMINDER`, gated on `timing.session_info().open`).
  It first appears at the next open (Sun 22:00 UTC) and disappears whenever
  the market closes. Delete this section once cleared.
- **Work through the follow-up list** in `docs/dashboard.md` §10 (10 items:
  real-browser chart check, DOM smoke test in CI, DST-aware sessions,
  broker market hours/holidays, `/changelog` route, safe non-local binds,
  optional calendar feed, accessibility, phone polish, longer marker
  history) plus its open questions.
- **Christmas-audit caveats still open:** (a) the holiday calendar only
  hard-codes Christmas Day and New Year's Day — broker holidays/early
  closes for the rest of the year are still approximated
  (`docs/dashboard.md` §10 item 4); (b) yesterday's still-`PENDING` Asian
  Shadow rows are not re-audited the next day (they remain in the CSV export).
- **Verify on the live server at market open:** restart the guide, confirm
  the chart heading reads `Live M5 · …`, the session pill/window behave,
  and Telegram stays silent on any stale feed. **Then merge this branch.**

---

## 2026-12-25 · Christmas audit — holiday/weekend edge cases

- **Verified `GOLD_CHART_TF=M5` end to end** (the setting a real `.env` now
  carries): `.env` → `chart_tf=M5` → closed M5 candles (`start_pos=1`) plus
  the forming M5 candle, H1 band forward-filled, heading span shown, and
  every non-chart `/api/state` section (signal, plan, window) unchanged.
  The timeframe parser is now tolerant of hand-edited values (`"M5"`,
  `M5,` and `M5 # scalping` in `.env` all mean `M5`) instead of failing
  validation.
- **Position-age guard now counts bars, not wall-clock hours.** Measuring
  `max_position_age_bars` as a `Timedelta` meant a still-open Friday plan
  was silently dropped on Monday (and its exit reason with it) after any
  weekend/holiday gap, despite being only a few H1 bars old. Age is now
  the bar-index distance in the replayed frame.
- **An ignored old setup no longer leaks its TP markers/alerts.** The
  event filter kept everything *after* the ignored setup opened — exactly
  its own trims — instead of everything before it. Chart markers and TP
  alerts for a FLAT guide were the symptom.
- **`Monitor.poll_once` can no longer kill the web reader thread.** Only
  `MT5Error` was converted to an error snapshot; any other feed/parsing
  error (or a corrupt position-state file) escaped, and in `--web` mode
  that silently froze the dashboard on its last snapshot. Unexpected
  errors now surface as the usual red-banner error snapshot; tracked
  position load/save is best-effort.
- **Telegram range watcher never sends on a stale/down feed.** It gated on
  `ok` only, but a holiday feed snapshot still has `ok=True` with a
  days-old last tick, so a restart on Christmas Day posted ranges at
  yesterday's prices. The feed state (`stale`/`down`) now gates too, with
  the same fingerprint reset as a dead feed.
- **Christmas Day and New Year's Day are market-closed** in `timing`
  (fixed COMEX/LBMA holidays): the session pill no longer says LONDON on
  25 Dec, and the entry window lists "market closed". A tick timestamped
  far in the future (broker offset/clock wrong) is treated as stale
  everywhere (entry window, feed block, terminal) instead of reading LIVE
  forever.
- **Asian Shadow Audit hardened:** calls logged at/after the lock are
  rejected (HTTP 400 — their forward window is empty, and a pre-call
  London break could previously flip them to `SCRATCH_FLIP`); legacy
  post-lock rows now stay `PENDING`; a missing/stale tick can no longer
  supply the default entry reference (explicit `entry_ref` still works),
  and a stale live mid no longer extends the forward MFE/MAE excursion.
- **Chart markers snap to the covering candle**, as the chart-timeframe
  entry below already promised: intra-day H1 events now land on their
  D1 candle instead of vanishing when the exact-match time is absent.
  H1/M5/M1 charts are unchanged (their events align exactly).
- **Validation:** `GOLD_TP_ATR_MULTS` and `GOLD_LONDON_TP_MULTIPLES` must
  now be three *positive, strictly increasing* values (negative/zero/
  reversed ladders used to produce nonsense plan levels silently).
- Tests: 216 → **229**, all passing offline (synthetic bars; markets were
  closed for Christmas, so no live MT5 read was possible or needed).

---

## 2026-12-25 · Configurable chart timeframe (`GOLD_CHART_TF`)

- **The chart candles are no longer hard-wired to H1.** New setting
  `GOLD_CHART_TF` (`D1` / `H1` / `M15` / `M5` / `M1`, default **`H1`**) picks
  the timeframe of the displayed candles only. The chart block in
  `/api/state` gained `tf` and `span`, and the page heading now reads
  `Live M5 · closed bars (start_pos=1) + forming candle · last 9h 55m` instead
  of a fixed "Live H1". `Snapshot.h1_live` became `Snapshot.chart_frame` /
  `Snapshot.chart_live`.
- **The heading states the history on screen.** `GOLD_CHART_BARS` counts
  candles, so a faster timeframe covers less ground — 120 `H1` bars is 5 days,
  120 `M15` is 30 hours, 120 `M5` is 10 hours, 120 `M1` is 2 hours. `chart.span`
  reports it (`9h 55m`) and the heading shows it, so the window being read is
  never ambiguous; raise `GOLD_CHART_BARS` (max 500) for more.
- **Nothing about the signal changed** (the whole point of the change): the
  guide still evaluates closed H1 bars (`start_pos=1`) with the D1 bias gate,
  the entry window still counts down to the next H1 close, and the M1/M5 micro
  context is untouched. A test asserts every non-chart `/api/state` section is
  identical for `H1`, `M5` and `M1` chart settings.
- **The H1 band stays on the chart.** `baseline` / `upper` / `lower` are still
  the H1 signal band; on a faster chart they are step-forward-filled from the
  most recent closed H1 bar, so the same reference lines sit against faster
  price action instead of vanishing. Plan price lines and markers are unchanged
  (markers snap to the covering candle).
- **Why:** an H1 candle can be an hour old before it says anything, which is too
  slow to read for scalping. `M5` is the recommended setting for that — faster
  candles without M1's noise — and `M1` is available as the literal fastest.
  Default stays `H1`, so an unchanged `.env` behaves exactly as before and costs
  no extra MT5 read (the H1 frame read for the signal is reused for the chart).
  Set `GOLD_CHART_TF=M5` in `.env` to switch.

---

## 2026-12-24 · Telegram BUY/SELL range alerts from the dashboard

- **Optional Telegram notifications** (`gold_bot/telegram_notify.py`,
  stdlib `urllib` only): with `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` +
  `GOLD_TELEGRAM_ALERTS=1` in `.env`, the web reader thread offers each
  fresh snapshot to a watcher that sends one HTML message when the
  confirmed ranges *change* — Asian range locked (BUY/SELL refs: trigger,
  SL ref, BE, TP1–TP3, D1 alignment), London break/runner, or active H1
  plan — deduplicated by a fingerprint of the range fields across 2–5 s
  polls, never on a dead/stale feed, never while the box is merely forming.
  `TELEGRAM_TIMEZONE` (default `Asia/Kuala_Lumpur`) stamps the messages;
  `/health` gains value-free `telegram_*` booleans.
- **One-off CLI:** `python3 -m gold_bot.telegram_notify --test|--current`
  (also `--telegram-test` / `--telegram-current` on `python3 -m gold_bot`),
  with `--dry-run` to print instead of sending. The token is never printed,
  logged, or included in error messages (repr=False + sanitized errors).
- Read-only: no MT5/order imports, `signals.py` and the Pre-London logic
  untouched, web routes stay GET-only for content (the watcher is a
  server-to-Telegram notification, not a route).

---

## 2026-12-24 · PR #251 — Read-only Pre-London / Asian Range Breakout module

- **`/api/state` gains `london_range`:** `date_utc`, `window_utc` /
  `window_myt` (default `00:00-07:00` UTC = `08:00-15:00 MYT`, shifted by
  config for GMT/BST), `status` = `FORMING` → `LOCKED_WAITING` →
  `BREAK_UP` / `BREAK_DOWN`, or `UNAVAILABLE` (disabled, stale/dead feed,
  no bars for the UTC day), plus `range_high` / `range_low` (rounded to
  symbol digits), `range_size`, `break_bar_epoch`, `buy_ref` / `sell_ref`
  (`entry_trigger` at the box edge, `sl_ref` one `GOLD_LONDON_SL_BUFFER_PRICE`
  beyond it, `be_level` = exact entry, `tp1..tp3` at
  `GOLD_LONDON_TP_MULTIPLES` × range size, `aligns_with_d1` from the existing
  `d1_bias`) and `runner_state` (`NONE` / `TP1_HIT` / `TP3_HIT` /
  `HOLD_PAST_TP3`). *Why:* pre-London planning needs the Asian box and its
  reference levels without touching the H1/D1 signal math.
- **Breaks come from closed bars only (`start_pos=1`)** on
  `GOLD_LONDON_BREAK_TF` (default `M15`, `H1` allowed), pulled for the
  current UTC trading day through the existing MT5 connection: the first
  closed bar opened at/after the window end whose *close* leaves the box
  sets the direction and `break_bar_epoch`; a wick or a live print never
  breaks it. A failed or skipped fetch degrades to `UNAVAILABLE` instead of
  breaking the snapshot or `/api/state`.
- **Deduplicated alarms in `alerts.items[]`:** `lon_lock:<date>` (INFO),
  `lon_break:UP|DOWN:<epoch>` (ACTION), `lon_tp1` / `lon_tp3` (ACTION) and
  `lon_hold` (INFO, only while `GOLD_LONDON_RUNNER_HOLD_ENABLED`), each with
  the fixed spec message. Keys are pure functions of date/direction/break
  bar, so 2–5 s polls return byte-identical items and the page's
  localStorage dedupe never re-rings; they describe today's box state, so
  `GOLD_ALERT_WINDOW_MINUTES` does not age them out.
- **The page gets a compact read-only "Pre-London / Asian Range" card**
  (status badge, session window, High/Low/Range size, BUY REF vs SELL REF
  table with Trigger / SL Ref / BE / TP1-3, D1 ALIGNED / COUNTER D1 and
  Runner badges) and subtle dashed `range_high` / `range_low` price lines on
  the chart while the box is locked. No order or execution button exists
  anywhere in the page.
- **Config:** `GOLD_LONDON_RANGE_ENABLED`, `GOLD_ASIA_RANGE_START_UTC`,
  `GOLD_ASIA_RANGE_END_UTC`, `GOLD_LONDON_BREAK_TF`,
  `GOLD_LONDON_SL_BUFFER_PRICE`, `GOLD_LONDON_TP_MULTIPLES`,
  `GOLD_LONDON_RUNNER_HOLD_ENABLED` — all validated (HH:MM window order,
  M15/H1, non-negative buffer, three positive TP multiples).
- Read-only: no order code; `signals.py` untouched. `pytest -q` → 153
  passed (31 new synthetic-bar tests in `tests/test_london_range.py`
  covering the transition, closed-bar breaks, exact level maths, runner
  states, alarm-key dedupe and UNAVAILABLE handling). A live MT5/Wine demo
  session was not run.

---

## 2026-12-24 · PR #250 — Browser alarm manager (read-only, display and sound only)

- **`/api/state` gains `alerts.items[]` with a stable `event_key` per event:**
  `sig` (BUY/SELL on the closed H1 bar, ACTION), `tp` (TP1–3 reached, ACTION),
  `hold` (HOLD % after a trim, INFO), `sl` (stop hit, CRITICAL), and `exit`
  (opposite-signal flip or break-even, INFO and silent). *Why:* keys come from
  replay bar times, so 2–5 s polling returns the same key and the page can
  dedupe reliably.
- **The page dedupes through `localStorage`** (`gold_guide_alarms_v1`), and
  Web Audio plays INFO, ACTION and CRITICAL patterns. CRITICAL repeats until
  Ack. Header controls: Mute, Test, Ack, Notify (permission is requested only
  from a click; notifications use `tag: event_key`). A summary pill shows
  Unacked and Recent 120m.
- **First visit is silent.** Alerts already on screen are marked seen without
  sound, so an old setup does not ring on load. A CRITICAL that is still open
  stays visible as unacked and does not restart its loop on reload.
- **Config:** `GOLD_ALERT_WINDOW_MINUTES` (default 120).
- Read-only: no order code. `pytest -q` → 122 passed. Browser checks: 38/38
  (alarm flow) and 22/22 (H1-close path through the real signal engine). A live
  MT5 demo session was not run.

---

## 2026-12-24 · PR #249 — Wine check selects the real Python, not a venv launcher

- **`scripts/check_wine_mt5.sh` validates every `python.exe` candidate in the
  whole Wine prefix instead of taking the first `find` hit.** On the server
  the first hit was the venv launcher template shipped inside every real
  install (`…\Python311\Lib\venv\scripts\nt\python.exe`), which dies with
  "No pyvenv.cfg file" when run directly. *Why:* the previous whole-prefix
  search assumed the first `python.exe` found would be the interpreter; the
  template (and bare venv `Scripts\python.exe` stubs with no `pyvenv.cfg`)
  are filesystem-order accidents, not interpreters. Candidates under
  `Lib\venv`, `*/scripts/nt/`, WindowsApps, or any other venv-shaped path,
  and `Scripts\` launchers whose venv root lacks `pyvenv.cfg`, are now
  skipped and never handed to wine. A real install root (interpreter beside
  `Lib\`/`DLLs\`) wins first, then any other non-venv `python.exe`, then a
  validated venv (`Scripts\python.exe` with `pyvenv.cfg`); ties break by
  sorted path, so the choice is deterministic. The `WINEPREFIX` default
  (`$HOME/.wine`), the no-python error, and the read-only MetaTrader5 check
  are unchanged; nothing places, modifies, or closes an order.
- **Regression coverage without Wine** (`tests/test_check_wine_mt5.py`):
  temporary fake Wine-prefix files plus a fake `wine` executable that
  records the interpreter it was handed and emulates the
  "No pyvenv.cfg file" death. Covers the reported server layout, deeply
  nested installs, install markers beating a bare earlier-sorting copy,
  venv-only prefixes failing without calling wine, a valid venv fallback,
  the preserved default prefix and error, and the read-only payload.
  `pytest -q` → 113 passed. Real Wine/MT5 verification still belongs on
  the server (`WINEPREFIX=/root/.mt5 bash scripts/check_wine_mt5.sh`).

## 2026-12-24 · PR #247 — Dark-mode read-only HTML dashboard for the guide

- **The `--web` view is now a dashboard, not a `<pre>` block.** One page
  (`gold_bot/templates/index.html`, inline CSS, no build step) polls
  `GET /api/state` every 2-5s and repaints in place: no `meta refresh`, no page
  reload, so the chart keeps its zoom and scroll. `GET /` serves the page,
  `GET /api/state` the JSON, `GET /health` is unchanged, `/favicon.ico` answers
  204. *Why:* the old page was the terminal screen escaped into a `<pre>` with a
  full-page refresh every few seconds.
- **Header bar:** `GOLD TRADE GUIDE` + `READ-ONLY` badge, live mid with smaller
  bid/ask, spread in points **and** dollars (red over `GOLD_MAX_SPREAD_POINTS`,
  amber from 80% of it), MYT clock that ticks locally between polls, countdown
  to the next H1 close, and a `LIVE`/`STALE` tick-age dot (stale over
  `GOLD_STALE_FEED_SECONDS`).
- **Entry-window traffic light** (`gold_bot/timing.py`): `READY TO CHECK` green
  for `GOLD_ENTRY_WINDOW_SECONDS` (default 120) after an H1 close,
  `WAIT (mid-candle)` amber otherwise, `AVOID` red when spread is over the
  limit, the tick is stale, a news lock is active, or the market is closed.
  Session pill (`ASIAN`, `LONDON`, `LONDON-NY OVERLAP`, `NY LATE / ROLLOVER`,
  `MARKET CLOSED`) plus a one-line "what to do now":
  `HOLD 75% (TP1 Hit) · Next TP2: <price> ($<dist> away) · SL: <price>`.
- **Local news windows** (`gold_bot/news_windows.py`): a git-ignored
  `news_windows.json` (see `news_windows.example.json`) or
  `GOLD_NEWS_WINDOWS_UTC`, both UTC. Red lock inside ±15 minutes of an event,
  amber up to 60 minutes before. Only the badge and the `AVOID` label use it; a
  malformed list is reported in the footer instead of stopping the guide.
- **Live H1 chart:** TradingView Lightweight Charts from one CDN `<script>` tag
  (v4 pinned), with a built-in canvas chart if the CDN cannot load. Plots the
  last `GOLD_CHART_BARS` (default 120) closed H1 candles (`start_pos=1`) plus
  the forming candle (`start_pos=0`, fetched for the chart only), faint band and
  baseline overlays, `E1/E2/E3`, `SL / Invalidation` and `TP1-TP3` price lines
  (labelled with the remaining HOLD %, dimmed and marked `[HIT]`), and markers
  from the replay events of closed bars: teal `BUY` / red `SELL`, yellow `TP`
  and `TRIM`, `SL`/`EXIT`. Incremental `update()` for the forming candle and a
  logical-range save/restore around `setData` keep the user's zoom.
- **Three cards:** macro & signal (bias/signal pills, band bar with the last
  closed close inside or outside it, Close/Baseline/ATR/RSI), trade plan (HOLD %
  bar 100 → 75 → 56 → 42 → 0, aligned E1-E3/invalidation/TP rows with hit state,
  last exit reason), and micro context (M1/M5 trend, EMA, ATR, counter-trend
  warning). Footer carries the status line in MYT and the disclaimer.
- **No signal changes.** `signals.py` only gained display plumbing: an `events`
  list and the closed-bar `frame` on `Guide`, and a `side` on `Event`, so the
  chart can draw markers without recomputing anything. `dashboard.py` now also
  requests the forming H1 bar (`start_pos=0`) for the chart; the D1 bias gate,
  the 3-check filter, the HOLD % ladder and every closed-bar read are untouched.
- **Read-only still enforced:** the web layer has GET routes only and imports no
  order function; a test greps `gold_bot/**.py` and the template for
  `order_send`, `order_check`, `order_modify`, `positions_close` and
  `trade_request`, and asserts the page has no `meta refresh`.
- **Tests:** `pytest -q` 104 passed (was 61); new `tests/test_web_dashboard.py`
  covers the payload, entry window, sessions, news parsing/severity, HTTP routes
  and the read-only greps.
- **Docs:** new `docs/dashboard.md` is the reference for the web view — data
  flow, the full `/api/state` contract, the colour/precedence rules, the chart
  refresh mechanics, how it was verified (and what was not: no real browser, no
  MT5 in the build sandbox), a troubleshooting table, and a ten-item follow-up
  list (vendor the chart script, DST-aware sessions, `/changelog` route,
  non-local bind guard, calendar feed, accessibility, phone polish).

---

## 2026-12-24 · PR #245 — Tracked-position persistence and dashboard data-quality warnings

- **Optional tracked-position persistence (`GOLD_PERSIST_POSITION`)**: an open
  `LONG`/`SHORT` is written to a gitignored `data/position_state.json` after
  each poll and restored on the next poll or restart. The restored position is
  marked `tracked`, replayed forward from its entry bar, and exempt from the
  `GOLD_MAX_POSITION_AGE_BARS` display guard. With persistence off (the
  default), behavior is unchanged: an old untracked replayed setup is still
  ignored with the `older ... ignored` status note. *Why:* the 48-bar rule
  cleared any old position, so an active tracked trade did not survive a
  restart.
- **`STALE FEED` warning**: `last_tick_age_sec` is computed from
  `symbol_info_tick().time` and compared with `GOLD_STALE_FEED_SECONDS`
  (default 60s). *Why:* on a holiday or weekend session the quote can stop
  updating while the dashboard keeps presenting it as live.
- **Spread clarity**: the live line now prints `spread 51 pts / $0.51` plus the
  symbol `point` and `digits` from `symbol_info()`. *Why:* "51 pts" alone was
  ambiguous without knowing the broker's point size.
- **M1/M5 conflict warning**: one line when the micro trend opposes the D1 bias
  (for example `M1/M5 UP vs D1 SHORT ONLY — watch for squeeze near upper band`).
- **Tests:** `pytest -q` 61 passed; new `tests/test_position_store.py` plus
  cases for the tracked-guard bypass, stale feed, spread display and the
  micro-trend warning. A repo-wide grep still finds no order-placement calls.

---

## 2026-12-24 · PR #243 — Fresh start: read-only MT5 GOLD trade guide

- **Replaces the previous app.** The old web app, its tabs, indicators, tests
  and scripts were removed. The MT5 EA source in `mt5/` and the data CSVs are kept.
- **New package** `gold_bot/`: `config.py` (every indicator parameter, from
  `.env` or env), `mt5_feed.py` (read-only MT5 access, closed bars via
  `start_pos=1`), `signals.py` (pure logic: D1 SMA gate, EMA baseline with ATR
  band, 3-check breakout, split-entry ladder, TP1–TP3 HOLD % state machine,
  break-even exit), `dashboard.py` (terminal screen in MYT), `__main__.py`.
- **Why:** the owner asked for a smaller, tunable read-only guide. The old
  version had too many parts.
- **Tests:** `tests/test_signals.py` (synthetic OHLC) and `tests/test_mt5_feed.py`
  (fake MT5 module). The package references no order-sending functions.

---

## 2026-12-24 · PR #242 — The cost drag by calendar month, and why a quiet market looks empty

- **Docs only. No rule tested, no seasonal filter proposed, no code touched.**
  Context for the cost finding in #241, prompted by the owner noticing that the
  market looks quiet nearing Christmas and that there is "not much info other
  than a graph showing the price".
- **December is the quietest month and carries the worst cost-to-move ratio of
  any month.** Median M1 ATR14 is $0.383, 12.4% below the annual median, and
  cost/ATR is 0.93 against 0.63 in April. The spread in dollars barely moves
  across the year, about $0.35 throughout; what changes is how far price has to
  move to pay for it. That is the same quantity that closed the M1 programme, at
  its worst in the month the owner was looking at.
- **The pre-Christmas week is a weaker and less reliable effect than the month.**
  The five trading days up to Christmas Eve were quieter than their own December
  median in six of nine years, but more volatile in 2018 (+11.1%) and 2020
  (+11.7%).
- **The calendar is a 10% effect; the volatility level is a 10x one.** At the
  same point in the calendar, pre-Christmas cost/ATR was 2.04 in 2017 and 2.06 in
  2019 against 0.66 in 2024 and 0.48 in 2025, and December 2025's ATR is ten
  times December 2017's. The Christmas lull nudges the cost problem rather than
  explaining it.
- **Why a quiet chart looks empty.** The E1 and E2 patterns fire at almost
  exactly the same rate in every month (E1 362 to 379 per 10,000 eligible bars,
  E2 573 to 613; December 370 and 588 against annual averages of 369 and 588).
  What thins out is the share surviving the cost guard: 5.3% of E1 and 3.6% of E2
  in December against 16.7% and 13.7% in March. About one E1 pattern in nineteen
  survives in December against one in six in March, so there is three times less
  to look at, produced entirely by the guard rejecting small-risk setups rather
  than by the market offering fewer setups.
- Caveats recorded in the note: the data ends 2026-08-18, so this covers
  Decembers 2017 to 2025 and not the one now in progress; and nothing here
  measures whether the kept trades do better or worse in any month, so none of
  these numbers should be read as support for a seasonal filter.

## 2026-12-24 · PR #241 — Cost-aware M1 control: the M1 programme closes on cost grounds

- **Research only. Nothing is adopted.** No live wiring, no alerts, no journal,
  no change to `E1`, `E2`, the original `peek` or the cost model. The published
  fast reactive run reproduces byte-identically after this change.
- **The `peek` control was never judged the way the M5 control was.** On the
  nine-year M5 test the control scored -0.286R at t +5.4 and was recorded as
  “the test can see a small edge”: the M5 bar was t > 3 against random, not a
  positive R. On M1 the same control beats random by t +9.02 and its flip by
  t +12.83, with both halves significant, so judged the M5 way it passes more
  decisively than the M5 one did. It fails only on absolute R.
- **The gap is arithmetic, not the fills.** `peek` is right 55% of the time, so
  its gross edge is about 0.1 times the absolute move, while the round trip
  costs 1.34 ATR in 2019 and 0.32 ATR in 2026 against a median 15-bar move of
  only 1.6 to 2.0 ATR. The cost model was checked against the parquet's own
  spread column: prices are exact multiples of 0.001, so one point is $0.001
  and the recorded spread median is $0.20 to $0.26, in line with the harness
  and tighter than it in 2024 to 2026.
- **New `peekH(h, b)` control, rules committed before the run.** Three changes
  to `rule_eval.peek` and nothing else: the 55% accuracy is measured over `h`
  bars, the stop and target are `b` ATR, and the hold is `h` bars. Grid fixed
  in advance at `h` in {12, 60, 240, 960} by `b` in {1, 4}, eight cells, all
  reported. `--control-grid` replaces the events with those cells.
- **Result: no cell is seen with costs, in either half, at any horizon or stake
  tested.** Without costs six of the eight are seen, with a stable edge in every
  one of the ten years (at `60/4`, +0.049R to +0.078R in each). Cell by cell the
  round trip costs about 0.21R at a 4-ATR stake and 0.69R at a 1-ATR stake
  against a gross edge of at most +0.06R, so the cost is 3.5 to 12 times the
  entire edge. Raising the stake buys ~0.48R of drag; lengthening the hold from
  12 to 960 bars buys nothing. Linear in accuracy, a control would need to be
  right about 68% of the time rather than 55% to break even — an estimate, not a
  result.
- **What the verdict does not say, recorded so it is not read into it later.**
  The harness is not broken: the control is seen without costs at t up to +26.
  And the closure is a property of the nine-year bar, not of M1 bars as such —
  the per-year diagnostic shows the drag falling with volatility, so in 2026 at
  `12/4` the control is -0.036R with costs against +0.045R without, within
  0.04R of break-even. Re-scoping the bar is the owner's decision and has not
  been done.
- Tests: 4 new in `tests/test_fast_m1.py`, including one that pins `peekH 12/1`
  to `rule_eval.peek` signal for signal. That guard exists because the first
  `peek_hold` did not mirror the stop and target for shorts, so every short was
  silently dropped; the cell count came back at ~30k instead of 74,364, which
  caught it before any result was recorded.

## 2026-12-24 · PR #239 — Render the five-day-high frozen lead on the dashboard

- **Frontend half of the `new_high` block.** The `/api/consensus` block added
  for the five-day-high lead (previous entry) now renders on the consensus
  dashboard: a “New five-day high” card next to the London-zone card, badge
  `RESEARCH ONLY · FROZEN LEAD`, showing the block's `status`
  (`watching`/`no-state`/`trigger`), its `reason` when not ready, the frozen
  `day_bars`/`lookback_days` window and stop/target H1 ATR multiples, and —
  only when `ready` — entry / stop / target / H1 ATR / trigger time. Pure view
  model `newHighModel` in `zone_visuals.js` plus `renderNewHigh` in
  `consensus.js`, on the same poll as every other render* call; no new tab,
  no new route.
- **Fail-closed and honest.** A missing block, `enabled=false`, or a
  stale/unavailable reason renders a plain UNAVAILABLE/off card with the
  server's reason verbatim and no entry/stop/target invented. The card says
  it is a frozen lead, not a proven edge and not a trade approval, and is
  excluded from the 4-of-7 majority, the timing gate, the zone-call lifecycle
  and any order path. Display only: `gold_bot/new_high.py`,
  `gold_bot/server.py`, journal/paper/live-alerts logic, frozen constants and
  all Telegram messages are untouched.
- Tests: `tests/js/new_high.test.js` (8 tests: model fail-closed, ready
  pass-through, renderer wiring, XSS escaping), added to the CI `node --test`
  line; asset versions bumped (`?v=20261224-new-high`).

## 2026-12-24 · The five-day-high lead as a live reference signal

- **New five-day-high buy, for reference, journaled and paper-eligible.** The
  rule that passed the nine-year bar (buy on the first M5 close in a new
  five-day high — highest high of the last day above the highest high of the five
  days before it, after a full day without the state) is now implemented as a
  live signal (`gold_bot/new_high.py`). Entry at the next bar's open (booked at
  the live ask), stop = 1.5 x H1 ATR, target = 3 x H1 ATR, max hold 48 hours,
  weekend-flat, H1 ATR exactly as the nine-year test used.
- It is **a frozen lead, not a proven edge**: +0.26 R on nine years (t +3.3),
  only if acted on within ~5-10 minutes (+0.03 to +0.15 R if 10-45 minutes late),
  ~27 fires/year, -0.33 R in 2026, and 6 unseen 2026 trades at -0.03 R.
  Frozen as written; no tuning. Off by default (`GOLD_NEW_HIGH`), enabled in
  `scripts/restart_engine.sh` at the owner's request (2026-12-24), same standing
  as the reference signals — never presented as working.
- Journal records `source=NEW_HIGH` with the frozen 48-hour hold (a per-signal
  override of the 12-bar journal cap), so `journal_report` and Today show it like
  any other call; the paper bot takes it as first-eligible, same as the others.
- Dashboard: a `new_high` block on `/api/consensus` (fail-closed, state /
  ready / trigger / stop/target geometry), no tab, no order path. The block is
  the one research-only path allowed to see bars older than SIGNAL_BARS (the
  frozen rule needs ~6 days of history); `tests/test_server.py` guards that
  nothing else may see them.
- Tests: `tests/test_new_high.py` (22 tests).

## 2026-12-23 · The journal books zone signals at a price you could get

- **Net R, `journal_report` and the Telegram journal messages now enter zone
  signals at the live ask (buy) or bid (sell).** They used the middle of the zone,
  a price usually gone when NOW lights. On a year of calls the old way showed
  +0.15 R each and the new way -0.12 R; `journal_check`, which adds slippage, says
  -0.13 R.
- Zone signals recorded before this are left out of the totals, and the report says
  how many. They stay in the file, and `journal_check` still scores them.
- A zone signal whose stop or first target is already behind the live price is no
  longer recorded, since it could not be taken.
- The signals, their Telegram messages and the paper bot do not change.

## 2026-12-23 · Accuracy review: results run again, and a scoreboard that is too kind

- Ran the published tests again from a fresh download. Every verdict repeated:
  nothing beats random entries.
- **The Manual Guide's sweep trigger failed** on nine years of bars: 4,509 trades
  in the London-NY window lost 0.21 R each and 1,828 in Asia Morning lost 0.34 R,
  the same as random.
- **The journal made zone calls look better than they are.** It booked them at the
  middle of the zone, a price already gone when NOW lights. Over a year it shows
  +0.15 R a call; real fills lost 0.13 R. Today's Net R, `journal_report` and the
  Telegram journal messages were affected. Fixed in the entry above.
- **BUY calls are no better when gold is rising**, nor SELL calls worse: both lost
  in new-high and strong-bounce markets. Simply buying a new five-day high passed
  the test, but most of the gain goes if you act 10 minutes later, so it is noted as
  a lead and not built.
- Documentation only. Details are in `docs/research-notes.md`.

## 2026-12-23 · Scalp range tab, and the test behind it

- New **Scalp range** tab (`/range`): finds the sideways range of the last hour on
  1-minute candles, compares its width with the live spread, and says when to skip
  (no clear range, too narrow, broken). It shows reference levels for both sides
  after costs. You can type your own range instead; it is not saved.
- **It is not a signal.** Entering at the edges on price alone was tested first
  (`python3 -m gold_bot.range_eval`): 16,876 trades over nine years lost 0.18 R
  each, no better than random. Waiting for a turning candle lost 0.15 R. Rules and
  results are in `docs/research-notes.md`.
- No signal, alert, journal or paper-bot changes.

## 2026-12-23 · A running chart of every buy and sell zone

- **Buy/Sell zone calls** now opens with a large live 5-minute chart. It draws
  every zone in play (the old one drew two at most) with its prices, distance and
  state, and lists them below with the 1-hour trend. A countdown shows when the
  candle closes.
- The current candle now moves with each MT5 price instead of appearing after it
  closes. `/api/consensus` has it as `forming`; nothing but the chart reads it.
- A zone that price touched and then left now says **TOUCHED**, not IN ZONE.
- The old small chart and the "Other armed zones" card are gone; the new chart and
  its list replace them. No signal, alert or paper-bot changes.

## 2026-12-23 · Compare another trader's zones with the app's

- New **Compare zones** tab (`/compare`): enter the time, side, low and high of a
  zone another trader posted, and the chart draws it over the zones `/zones` had at
  that moment. A list counts the overlaps beside how many luck alone would give.
  The list stays in the browser; the server saves none of it.
- Added `python3 -m gold_bot.zone_compare "2026-12-23 14:30 buy 3598-3600.5"`,
  run on the server, for times older than the candles in memory. It makes the same
  comparison from the recorded prices. Nothing is saved or sent.
- The owner compares by hand, so no messages are read or stored. No
  signal or alert changes.

## 2026-12-23 · Research: break, retest and confirm with higher timeframes

- Added `python3 -m gold_bot.retest_eval`, a research-only test of the ICT-style
  method the owner asked about: a broken level or fair value gap, the retest, an
  M5 confirmation, H1/H4 trend, London/New York hours. Entries are compared with
  random ones and with fake zones put through the same steps.
- **It failed.** Over nine years the full rule lost 0.16 to 0.20 R a trade, the
  same as random entries, and real zones did no better than fake ones. Rules and
  results are in `docs/research-notes.md`.
- No signal, page or alert changes.

## 2026-12-23 · Docs: changing EA inputs over VNC

- The longer bridge window (PR #233) is live: the owner updated the EA and
  confirmed 4,000 bars, connected, and 72 H4 buckets on `/simple`. Recorded in
  `docs/research-notes.md`.
- `docs/mt5-live-bridge.md` said to leave the token as it is, but its row can be
  empty when the EA inputs open, and **OK** then stops the feed. It now says to
  check the row first, how to copy the token into MT5's clipboard with `xclip`,
  and never to kill `explorer.exe /desktop` or `terminal64.exe`.
- Documentation only. No code changes.

## 2026-12-23 · Longer bridge window so the H4 check can work

- H4 on the Manual Guide tab was stuck at `unknown (21 available)`. The bridge
  sent 1,200 M5 bars, and 50 complete H4 buckets need about 3,000: a market day
  gives 5 complete buckets, not 6, because one always spans the daily break.
- The server accepts up to 5,000 M5 bars (was 1,500). The EA sends 4,000 by
  default (was 1,200), which holds about 72 complete H4 buckets.
- **The EA must be updated by hand**, after the server runs this version:
  recompile it, then set `InpBarsToSend` to 4000. Steps are in
  `docs/mt5-live-bridge.md`. Until then H4 stays `unknown`, and nothing else
  changes.
- H4 still reads `unknown` from 08:00 to 12:00 MYT every day, because the bucket
  before it spans the break. The row now says so.
- No signal changes: consensus, zone calls, CHoCH, alerts and the journal still
  read the last 1,200 bars (`consensus.SIGNAL_BARS`). M15 and H1 on the Manual
  Guide do too. The H4 definition is unchanged, and no edge is claimed.

## 2026-12-23 · Manual Guide: M5/M15/H1/H4 confirmation check

- The `/simple` tab now checks the closed higher candles top-down beside
  any BUY/SELL GUIDE — H4 regime, H1 trend, M15 structure, M5 trigger —
  using the shared `consensus._timeframe_trend` closed-bucket read
  (complete buckets only; a forming candle never confirms). New `mtf`
  block in `/api/simple-guide` plus a confirmation card on the tab,
  with an `aligned` / `mixed` / `counter_trend` / `unknown` verdict
  carried into the trigger reason and the plan numbers.
- Opposition warns instead of vetoing: a sweep fade at PDH/PDL normally
  fights the EMA trend by construction, so — like the H1 confluence
  check on the zone-calls tab, unlike the momentum gate in
  `consensus.entry_timing` — the M5 reclaim stays the trigger and a
  `counter_trend` verdict says it is the only confirmation so far.
- H4 normally reads `unknown`: 50 complete H4 buckets need 2,400 M5
  bars, beyond the bridge's 1,500-bar cap. The tab says so and sends
  the trader to the H4 candle in MT5 rather than estimating one.
- No edge is claimed for the sweep rule or this check; see
  `docs/simple-guide.md` and `docs/research-notes.md`.

## 2026-12-23 · Research-only London–NY sweep evaluator

- Added `rule_eval.sweep`, a research-only replay of the existing `/simple`
  closed-M5 sweep rule in the London–NY overlap. It reuses completed-session
  levels and the middle-zone/ambiguity filters, fills at the next bar's open
  with spread and slippage, and compares results with random entries.
- Uses SL beyond the sweep wick plus 0.15 ATR, TP1 at 2R, and a 12-bar maximum
  hold. Decision and entry bars must both be in the overlap. No live signal,
  Telegram, dashboard, or order-execution behavior is changed.
- Added focused replay tests and documentation. The initial bundled sample
  failed the screen and is not evidence of an edge; verified MT5 M5 data with
  observed spread and sufficient history is still required.
- Ignore local tick-derived M5 exports as well as external raw signal records.

## 2026-12-23 · Manual Guide tab: session window, key levels, sweep trigger

- New `/simple` tab ("Manual Guide"), linked from every tab's top nav: one
  high-contrast card answering window / levels / trigger for hands-on
  trading. Reads only the live MT5 ingest, `sessions.py` and
  `risk_estimate.py`; none of the existing tabs are touched beyond the nav
  link.
- DST-aware MYT session state via `sessions.guide_window`: Asia Morning
  08:00–11:00 MYT, London–NY overlap 21:00–01:00 MYT winter / 20:00–00:00
  MYT summer (08:00–12:00 New York), otherwise OFF-SESSION · WAIT.
- Four completed-bar levels (PDH/PDL + prior-session high/low) with distance
  from price, and the no-trade middle zone (middle 50% of the active range).
- Closed-M5 sweep trigger: BUY GUIDE / SELL GUIDE on a wick-through-reclaim
  of a key level, WAIT otherwise (including price in the middle zone and
  both-side sweeps), STALE / WITHHELD whenever `liquidity.fresh_feed` fails.
- Read-only trade numbers behind `GET /api/simple-guide`: reclaim-close
  entry, sweep wick ± 0.15 x ATR(14) stop, fixed 1:2 TP1, midpoint/opposite
  key level TP2, and an indicative lot capped at 0.01 from
  `risk_estimate.py` (lot string only — no account values on the public
  GET). No overlays, no Telegram, no order path. See `docs/simple-guide.md`.

## 2026-12-23 · Signals and the paper-trading bot on, for reference

- The owner asked. The server's launch script now sets `GOLD_SIGNALS=1` and
  `GOLD_PAPER=1`; either can be set to `0` in `.env`. Neither has beaten random.
- BUY/SELL NOW and the Telegram buy/sell messages are back.
- The paper bot (dummy money, no orders) now takes BUY/SELL NOW calls too.
- A feed gap or restart no longer stops the paper bot for good: that trade is
  left out of the balance and counted on the Today page.
- A slow Telegram send can no longer make quote samples overflow the queue and
  reset the trackers.

## 2026-12-22 · Zone BUY/SELL NOW calls tested on a year of data: no edge

- The live code replayed over broker 5-minute bars, September 2025 to August
  2026: 474 would-be calls lost 0.13 R each after spread, random entries 0.19 R.
  The difference could be luck.
- New: `python3 -m gold_bot.journal_check` compares recorded would-be calls with
  random entries on real prices (run it on the server), or with
  `--csv FILE --replay` works the calls out from a price history.
- No change to the dashboard or Telegram.

## 2026-12-22 · Seven more rules tested on nine years of data: none beat random

- The 4-of-7 vote, the London zone and five simple rules (range breakouts, a
  fade, big-candle follow-through, Asian-hours drift) were tested on broker M5
  bars from 2017 to 2026, with rules written down first. None passed.
- At the owner's spread, costs alone lose about 0.1 to 0.3 R a trade on tight
  5-minute stops.
- **New: `python3 -m gold_bot.rule_eval`** compares entry rules with random
  entries. Details in `docs/research-notes.md`. No change to the dashboard or
  Telegram.

## 2026-12-22 · Notes: merging to main deploys by itself

- `AGENTS.md` said the server is updated by hand. Autosync is installed there
  and picks up `main` within 15 minutes, so a merge is a deployment.

## 2026-12-22 · Buy/sell signals off: the zones did no better than random

- **Zones were tested against random levels** for the first time: two years of
  1-hour bars and three weeks of 5-minute bars. Price turned at them no more
  often than at random levels. Earlier fixes corrected how calls behaved, not
  whether they were any good.
- **Signals are off unless `GOLD_SIGNALS=1`.** `/zones` shows zones and the
  chart for reference, with no entry, stop, targets or CHoCH card. No Telegram
  message tells you to buy or sell (zone NOW, consensus, prior-value, CHoCH, journal).
  Liquidity notices are unchanged.
- **Still recording.** The journal keeps what would have been called, and MT5
  bars are still captured, for a later review.
- **New: `python3 -m gold_bot.level_eval`** repeats the random-level test.
  Results, method and next steps are in `docs/research-notes.md`; `AGENTS.md`
  sends future sessions there.

## 2026-12-22 · No BUY NOW when a sell has just confirmed above it

- **Two calls pointing at each other are no call.** On 22 Dec a sell zone
  confirmed too late to enter, and 20 minutes later the page called BUY NOW
  below it; the buy stopped out. Each zone was judged alone. Now a BUY is not
  called if a SELL zone above it confirmed within the hour, and the mirror for
  a SELL: **NO BUY — SELL ALSO CONFIRMED**. On the 2–16 December bars this
  removes only 2 calls, both losers: too few to show it helps.
- **The journal counts the spread on sells.** MT5 bars are bid prices and a
  sell closes at the ask, so its stop triggers earlier than the journal said.
  Sell MFE/MAE were also measured from the wrong ends of the candle. Records
  already closed are not corrected.

## 2026-12-22 · The zone page no longer flips between BUY and SELL

- **Two waiting zones show together.** The page headlined whichever zone price
  was in or nearest, so with a buy zone below and a sell zone above the whole
  message switched sides each time price crossed a zone's edge. It now shows
  both under **WAIT — NO CALL YET** until one confirms. BUY/SELL NOW and the
  Telegram alert are unchanged.
- **"Price is in the zone" only when it is.** Once price leaves a tapped zone
  the page says it has *touched* the zone.

## 2026-12-22 · Zone calls reach a locked phone, and old NOWs are withheld

- **Telegram alert on BUY/SELL NOW.** The `/zones` banner only reaches a
  browser that is awake. With `GOLD_LIVE_ALERTS=1` the server now sends one
  message per call, read from every MT5 snapshot (`GOLD_ZONE_CALL_ALERTS=0`
  turns it off; sent calls are remembered across restarts).
- **The page no longer shows an old NOW.** A background tab or locked phone
  could show SELL NOW minutes after it was true. The banner now shows the
  price's age, turns NOW into **WAIT · PRICE IS OLD** past 45 s (or 10 s
  without an answer from the server), and asks again as soon as you return.
- **The bridge sends every 10 s by default** (was 30 s), so the price on the
  dashboard is fresher. An EA already running keeps its saved input: set
  `InpPollSeconds` to 10 in MT5.
- **A confirmed call's targets stay put** when the swing they came from drops
  out of the bridge's bar window (until the server restarts).
- The ladder says "Enter" only on NOW; before, a confirmed call waiting for
  price to return said it too.

## 2026-12-22 · Fix zone calls that repainted, re-lit or froze

- **A call no longer lights NOW after it is over.** Stop traded, TP1 traded,
  or price run past the chase limit (on a closed bar or the live quote) now
  closes it for good; before, NOW came back whenever price re-entered the
  range. On the bundled December bars, 51 of 87 NOW bars came after TP1 had
  already traded.
- **No repainting.** A prior-value zone keeps the edges it had when first
  offered in the session, and its plan uses the guide's stop and targets as of
  the confirming bar. FVG size floors use the ATR of the completing bar, so
  later volatility cannot add or remove a gap.
- **Live zones are no longer hidden** by a dead twin or by the six-zone cap,
  and a bar that fills an FVG can also be its rejection.
- **`GOLD_ZONE_CALLS=0` works** — the setting was never passed to the tab or
  the journal.
- **One journal entry per call**: stable zone identities (a moving zone width
  could journal one call several times), and alert-worker resets keep the
  seen set.
- **`/zones` page**: withdraws the NOW banner when the server stops answering
  (8 s timeout; a hung request no longer stops polling), arms the beep on the
  first click after a reload and shows its real setting, and lists only live
  zones other than the headline one.

## 2026-12-22 · Journal zone-call NOWs for later review

- **First BUY/SELL NOW per zone candidate is journaled** (source
  `ZONE_CALL`) by the live-alert worker when the existing journal opt-in
  `GOLD_JOURNAL=1` is on: reference entry, stop, TP1–TP3, risk, zone kind,
  votes and confluence count go to `data/journal.jsonl`, and the standard
  outcome tracker closes them on later closed bars (TP1/stop/12-bar
  timeout/unknown across gaps). One entry per candidate per process
  (seen-set, cleared with the other observers on gap/error resets; no
  restart replay). Visible on the Today tab and in `journal_report`'s
  `by_source` breakdown; `zone_calls_journal` counts ride in
  `/api/live-alerts`. Paper simulator, votes and timing are untouched.

## 2026-12-22 · Add TP/partial-close/BE ladder to zone calls

- **Management ladder on confirmed zone plans** (`tpLadderModel` in
  `zone_visuals.js`): splits the trader's volume across TP1/TP2/TP3
  (37.5%/25%/25%, step-rounded — **0.03/0.02/0.02 at the default 0.08
  lot**) with a trailing runner, and states the stop after each partial:
  BE+buffer after TP1 (buffer = max(spread, 5%×ATR, $0.10) around the
  reference entry — applied in MT5 around the actual fill), TP1 level
  after TP2, TP2 level after TP3, runner trailing the last swing. Inputs
  (volume/step/oz-per-lot/optional max-risk-$) persist on the device; if
  the full stop risk at the chosen volume exceeds the budget, the card
  warns and suggests the largest fitting step-rounded volume (or
  skip-the-setup below one step). Estimates are at the reference entry —
  display only, no orders/modifications are ever sent.

## 2026-12-22 · Add Buy/Sell zone calls tab (pay attention → confirmation → NOW)

- **New tab at `/zones`** (`zone_calls.html`/`zone_calls.js`): the two-step
  premium-channel lifecycle as a discipline aid for the "running entries,
  late stops, chased targets" problem — **PAY ATTENTION** (buy/sell zone
  range armed, do nothing yet) → **IN ZONE** (closed-M5 tap, wait) →
  **BUY NOW / SELL NOW** (a later closed-M5 rejection candle confirmed and
  live price still inside the tightened entry range), plus
  **MISSED — do not chase** when price runs > 0.5 × ATR past the range.
  The banner pulses on NOW (honouring `prefers-reduced-motion`), shows a
  copyable Callisto-style call text, the frozen SL/TP1-3 plan, live
  progress in R, confluence checks, other armed zones and a zone chart;
  the shared beep fires once on the fresh transition into NOW. A
  "click in MT5" guidance line under the banner sanctions a market click
  **only** on NOW (exact entry tick inside the range matters little —
  zone + confirmation + stop are the trade; size from stop distance,
  treat a fill outside the range as missed) and says do-not-click in
  every other state; the dashboard itself remains read-only with no
  trade buttons.
- **`gold_bot/zone_calls.py` (new):** pure, fail-closed lifecycle over
  closed M5 bars reusing the prior-value guide zones (with their own
  stops/targets), M5 order-block candidates and unfilled FVGs. Tap bar can
  never confirm; confirmation = later rejection close through the zone
  level (upper/lower-40% close); invalidation, expiry (72-bar watch /
  12-bar confirm / 12-bar TTL) and gap-reset are explicit. Plan freezes at
  confirmation: inner-60% entry range, stop beyond the far edge, targets
  at guide levels/opposing swings or labelled R projections, risk outside
  0.5–3.5 × ATR rejected with reasons. Kill switch `GOLD_ZONE_CALLS=0`.
  No votes, timing, journal/paper, Telegram or order path changed.
- **Server:** additive read-only `zone_calls` block in `/api/consensus`
  (withheld on stale feed, `ready: false` with no live feed, errors fall
  back without touching existing blocks); `/zones` route (plus `/calls`,
  `/zone-calls` aliases); nav links from Guide, Chart and Today tabs.
- **Timeframes, made explicit on the tab:** H1/M15 = bias context,
  prior-day value + M5 structure = zone location, closed M5 = the only
  trigger, M1 = context only. See `docs/zone-calls.md` for the full rule
  set and the honest limits (no validated edge; NOW ≠ risk-verified).

## 2026-12-21 · Add a Quick-test ALL PRESENT confirmation beep

- Added a distinct single high confirmation ping when the Quick-test newly
  reaches **ALL PRESENT** (fresh feed, risk not HIGH, recent sweep, matching
  consensus majority, and timing technical checks). It fires only on a fresh
  transition while the page is being watched—not on initial load or every
  poll—and shares the existing 60-second beep cooldown. HIGH-risk warnings
  retain their urgent double-tone. Browser audio still requires the user to
  enable the Beep toggle with a click; no trades are placed.

## 2026-12-21 · Show buy/sell sweep context in Liquidity Watch

- Added a **Directional context** row to the `/chart` Liquidity Watch card.
  A recent low sweep/reclaim shows potential BUY reaction; a recent high
  sweep/rejection shows potential SELL reaction. The row is limited to the
  existing 15-minute closed-bar sweep window, reports whether consensus
  agrees, and explicitly says this is context only—not a signal. With no
  recent sweep, it shows no directional read. No trade logic or execution
  changed.

## 2026-12-21 · Add research-only London-zone approximation (dashboard-only, no evidence)

- **`gold_bot/london_zone.py` (new):** conservative, predeclared
  approximation of a London-session demand-zone setup on closed M5 bars.
  Session is `Europe/London` via `zoneinfo` (default 08:00–17:00,
  configurable via `GOLD_LONDON_SESSION_START/END`, malformed values
  disable fail-closed). Bullish `structure.order_blocks` candidates formed
  in-session wait for a closed-bar tap, then a later bullish rejection
  close above the zone and the previous high; only then is a hypothetical
  entry (close + assumed spread/2 + slippage), a stop below the zone plus
  buffer, and a target at the next confirmed structural resistance
  recorded — invalid/under-gated plans are rejected with reasons, never
  given an invented target. Expiry, close-through invalidation,
  gap-reset and stale-feed withholding are explicit. Research-only: no
  orders, no Telegram path, excluded from consensus/timing/journal/paper.
- **`gold_bot/london_zone_eval.py` (new):** chronological
  train/validation/out-of-sample screen replaying the same detector with
  next-open, spread/slippage-charged, stop-first, session-end-flattened
  fills, a 2× stress run, funnel/drawdown reporting, and an `--explore`
  mode that always exits 1. Unpriced or short data is refused, not scored.
- **Dashboard/server:** read-only `london_zone` block in `/api/consensus`
  (pure per-request read reusing the structure read; withheld when the
  feed is stale; errors fall back without touching existing blocks) plus a
  research-only card (`londonZoneModel` / `renderLondonZone`). Existing
  signal behaviour is unchanged.
- **Evidence status (honest):** descriptive replay over the bundled
  fixture: 41 candidates → 27 taps → 13 confirmations → **0 valid plans**
  (all rejected on reward/risk); the fixture (~11 days, zero observed
  spread, one unaligned bar) cannot support a verdict. No win
  rate/expectancy is claimed — see `docs/london-zone.md`.
- Tests: `tests/test_london_zone.py`, `tests/test_london_zone_eval.py`,
  JS model/render cases in `tests/js/zone_visuals.test.js`.

## 2026-12-21 · Fix second-pass audit bugs in importers, evaluation, sources, validation, and UI

- **`gold_bot/choch_eval.py`:** gated `explore()` pricing/expectancy reporting on
  `if plans and priced:` so unspread CSVs actually omit costs and expectancy as
  promised.
- **`gold_bot/tick_import.py`:** converted timezone-aware `--from`/`--to` bounds
  with `.astimezone(timezone.utc)` instead of `.replace(tzinfo=timezone.utc)`,
  validated converted CSVs via `.tmp.csv` before replacing `--output`, added
  `--point-size` (default `0.01`) for `load_diag_bars()`, and checked
  `is not None` for spread comparisons in `cross_check()`.
- **`gold_bot/mt5_import.py`:** preserved genuine `0.0` spread quotes on
  exports that contain observed positive spreads instead of replacing them with
  the `$0.30` default (all-zero / missing spread exports keep the existing
  documented fallback).
- **`gold_bot/sources.py`:** converted timezone-aware datetimes to UTC in
  `yahoo_url()`, handled colon-separated `HH:MM:SS` times in `parse_stooq()`,
  and deduplicated repeated timestamps inside `merge_into()`'s append branch.
- **`gold_bot/mt5_research_import.py`:** normalized timezone-aware
  `--holdout-start` timestamps to naive UTC before subtracting bar timestamps.
- **`gold_bot/validate.py`:** flagged out-of-order timestamps in `audit_bars()`
  and counted only weekday dates (`weekday() < 5`) so weekend open bars cannot
  mask missing weekdays.
- **`gold_bot/depth.py`:** reported shortest-rung truncation clearly when
  `limit_days == 0` instead of `~0 days`.
- **`gold_bot/static/zone_visuals.js` & `gold_bot/static/trade_chart.js`:**
  reported inside-zone untradeable setups as `warn` (`sizing blocked`, quote
  inside zone) rather than `outside the zone`, used the matched zone's side in
  the headline when consensus is neutral, and skipped rendering alert prices
  when `price` is `null` or empty.
- **`.github/workflows/ci.yml` & `gold_bot/selfcheck.py`:** included
  `liquidity_beep.js`, `today_paper.test.js`, `liquidity_beep.test.js`, and
  newer Python modules in syntax/import/test checks.
- Added regression tests across `tests/test_choch_eval.py`,
  `tests/test_tick_import.py`, `tests/test_mt5_import.py`,
  `tests/test_sources.py`, `tests/test_mt5_research_import.py`,
  `tests/test_validate.py`, `tests/test_depth.py`, and
  `tests/js/zone_visuals.test.js`.

## 2026-12-21 · Fix rolling-window, POI, gap-guard, and pruning logic bugs

- **CHoCH rolling window (`gold_bot/choch.py`):** keyed `ChochObserver`
  deduplication on bar timestamp (`last_time`) instead of `len(bars) - 1` so
  fixed-length rolling snapshots (e.g. MT5 bridge `1200`-bar cap) keep
  advancing; resolved `armed_at` / `sweep_at` / `trigger_at` via bar timestamps
  so setup expiry, `CHOCH_MAX_BARS`, and intactness checks stay accurate as
  bars slide off the left edge.
- **Short `poc_pullback` (`gold_bot/entries.py`):** checked and anchored the
  stop against `vah` instead of `val` (matching the long branch using `val`).
- **POIs (`gold_bot/poi.py`):** sorted before `MAX_POIS_PER_TF` truncation by
  `(age_bars, -priority)` to retain the newest zones instead of the oldest, and
  filtered completed session / prior-day POIs through `_level_state()` so
  already closed-through levels drop out of `pois` while `levels` stays intact.
- **Consensus eval (`gold_bot/consensus_eval.py`):** skipped fills across a
  feed gap (`"feed gap at the fill"`), flattened open trades on mid-week feed
  gaps (`"gap flat"`, keeping `"weekend flat"` on Friday), and fixed the
  literal `\n` escape in `_report_fvg_slices()`.
- **Pruning & misc (`gold_bot/alerts.py`, `gold_bot/choch_alerts.py`,
  `gold_bot/structure.py`, `gold_bot/sessions.py`):** pruned `order_blocks`
  chronologically by `(formed_at, time, side)`, pruned `choch_alerts.Alerter.alerted`
  in insertion order via `_alerted_order` while keeping `alerted` as a `set`,
  keyed `structure.breaks()` `broken_levels` by pivot `index` instead of
  rounded price, and made `sessions.extremes()` `developing` prefer `ny` over
  `london` during overlap (matching `session_of()`).
- Added regression tests across `tests/test_choch.py`, `tests/test_entries.py`,
  `tests/test_poi.py`, `tests/test_consensus_eval.py`, `tests/test_alerts.py`,
  `tests/test_choch_alerts.py`, `tests/test_structure.py`, and
  `tests/test_sessions.py`.

## 2026-12-21 · Show journal close reason and null net R on /today

- Exposed each closed trade's `reason` in `GET /api/today` and set
  `summary.net_r` to `null` when every closed trade has no recorded R (so
  `/today` displays `—` instead of `0.00R`).
- Updated `/today` to label `unknown_gap` closes by cause (`restart`, `gap`,
  `overflow`, `error`, or plain `Unknown`) and render the escaped close reason
  underneath, so service restarts are not misread as feed gaps.
- Added unit tests in `tests/test_journal.py`, `tests/test_server.py`, and
  `tests/js/today_paper.test.js`.

## 2026-12-21 · Optional live-price dummy-money simulation

- Added a separate, opt-in quote-sampled paper account ($200 virtual balance,
  $2 planned risk, one position, 30-minute time exit), driven by consensus
  and zone signals without placing MT5 orders. Records are local and shown on
  Today. Spread, assumed slippage and execution limitations are explicit;
  unknown gaps/restarts halt the run instead of fabricating outcomes.

## 2026-12-21 · Fix journal outcome timestamp comparison

- Compare signal and candle times as UTC datetimes rather than strings: ISO
  `T` signal timestamps previously sorted after same-day MT5 datetime bars,
  so stop, TP1 and timeout tracking could skip candles. Count each candle at
  most once and fail closed on invalid timestamps. Added mixed-format, timezone,
  stop/target/timeout and live-worker regression tests. Historical affected
  outcomes are not repaired; existing open signals become unknown on restart.

## 2026-12-20 · More distinguishable liquidity beep alerts

- Replaced the same-pitch 1/3-beep scheme with one softer WATCH ping and a
  distinctive ascending double-tone for HIGH. A genuine escalation to HIGH
  now bypasses the 60-second cooldown, so a recent WATCH beep cannot hide the
  more urgent warning; repeated sweeps remain rate-limited. The Test beep no
  longer consumes the live-alert cooldown. Updated both pages' settings copy
  and cache version, and added decision/player tests.

## 2026-12-18 · Today tab — today's journal trades at a glance

- New `/today` tab (nav on every page) for quick reading: the day's
  hypothetical journal trades opened that day (the reader's local day, via a
  UTC offset), each merged with its outcome \u2014 TP1 / stop / timeout /
  still open \u2014 plus R, and a summary strip (opened / closed / still open /
  net R). Backed by `GET /api/today` and a pure `journal.today_view` filter
  over `data/journal.jsonl`; read-only, no new recording behaviour, and the
  page says so when `GOLD_JOURNAL` is off. The journal records the bot's own
  signals only \u2014 never manual trades.

## 2026-12-18 · Quick-test dummy-money simulation harness

- `gold_bot/quicktest_eval.py` answers "would the quick-test panel have made
  money?" on dummy funds only, under the same honesty rules as `choch_eval`:
  the panel's exact five ingredients recomputed from the live modules on
  closed bars, next-bar-open fills charging half the observed spread plus
  adverse slippage, stop beyond the sweep wick, +1R target, 30-minute time
  exit, one position at a time, a fixed-risk $200/$2-per-trade dummy
  translation, a 2x cost stress run, and predeclared-holdout gates (>=30
  trades, both halves positive, CI clearing zero). It refuses to price files
  without observed spread: the bundled `GOLD_M5.csv` (spread column 0) can
  only describe how rarely the panel fires — 7 signals in a 15-day replay
  with an assumed $0.35 spread, expectancy statistically indistinguishable
  from zero — so a tick-derived file with months of capture is required
  before any profitability claim. It simulates the closed-bar confirmed
  version only; a live intrabar screen reaction cannot be replayed from M5
  OHLC. Paper-only: no orders, no account checks. Registered in `selfcheck`;
  covered by `tests/test_quicktest_eval.py`.

## 2026-12-18 · Quick-test timing panel on `/chart` (countdown + ingredient checklist)

- A user testing quick screen-reaction trades asked for a “press buy/sell at
  the most profitable time” countdown. No closed-bar model can know that
  moment, and the bot never labels anything a buy/sell instruction — so the
  honest version shipped instead: directly under the liquidity strip at the
  top of the chart — the same vicinity as the level headline, after feedback
  that a panel down in a card is useless at speed — a **Quick-test timing**
  panel — with a plain-language “Potential buy-side/sell-side reaction”
  line so the side context needs no jargon-decoding, still always paired
  with “not a signal” — with a per-second countdown to the next M5 close (the
  earliest a sweep is knowable — the lag itself, made visible) and a
  checklist of the ingredients such ideas claim: fresh feed, liquidity risk
  not HIGH, a recent sweep with its buy-/sell-side context and age in
  minutes, a consensus majority agreeing with that side, and the timing
  gate's technical checks. HIGH risk (thin/wide) blocks the test window
  outright; “all ingredients present” is framed as a hypothesis to log with
  spread and outcome, never a signal or proof of edge.
- Pure client-side (`quickTestModel` in `trade_chart_helpers.js`, 2 new JS
  tests, cache-bust bumped); no server, gate or Telegram change.

---

## 2026-12-18 · Liquidity alerts now label buy-/sell-side context

- Users read a sweep message as a trade instruction ("which do I buy/sell?"),
  so sweep alerts now carry an explicit side label: `BUY-SIDE` for a low sweep
  (raided and reclaimed) and `SELL-SIDE` for a high sweep (raided and
  rejected), each followed by "context only — not a buy/sell signal". WATCH,
  HIGH and OK messages state `Direction: NONE` — proximity to a swing or a
  wide spread must never read as a side — and WATCH/HIGH spell out that they
  name the *risk* level (thin/wide now), not plentiful liquidity: a user
  reasonably read "liquidity high" as "lots of liquidity, so I might have time
  to react", when the delay actually comes from closed-bar timing and is
  unaffected by the level. Feed records gain a
  `direction_context` field (`buy-side`/`sell-side`/`mixed`/null).
- No behaviour change: same events, gates, anti-spam and selection env vars.

---

## 2026-12-18 · Liquidity states can now reach Telegram

- Ported the `/chart` liquidity-proxy model to the server
  (`gold_bot/liquidity.py`, same thresholds/flags/headline as the browser
  `liquidityModel`) and added `gold_bot/liquidity_alerts.py`: evaluated once
  per new closed M5 bar in the live-alert worker, it pushes `LIQUIDITY_WATCH`,
  `LIQUIDITY_HIGH` and `LIQUIDITY_SWEEP` to Telegram, with the silent
  `LIQUIDITY_OK` recovery available via `GOLD_LIQUIDITY_TELEGRAM_EVENTS=ALL`.
  The browser beep only ever existed while a tab was open; this is its
  phone-side twin, with the same anti-spam rules (first fresh snapshot after
  start/reconnect baselines silently, a withheld feed never sends, one
  message per transition per bar).
- **Off by default**, like the CHoCH pushes: set `GOLD_LIQUIDITY_ALERTS=1`
  alongside `GOLD_LIVE_ALERTS=1` and restart. The state itself is always
  visible — `/api/live-alerts` gains a `liquidity` block and `/api/consensus`
  a `liquidity` field (worker bar-close state plus switches; the `/chart`
  card still recomputes live client-side from the same payload). Records
  join the combined dashboard feed; `selfcheck` gains a third Telegram line
  for the opt-in and requires/imports the two new modules.
- Still proxies only: spread vs ATR/median, tick-volume, swing proximity,
  reactive sweeps and static session-clock windows. No DOM/ticks/news feed,
  no prediction, no order path. 38 new tests (model parity with the JS
  fixtures, transition/gate/formatting/wiring); `README` and
  `docs/telegram-checklist.md` document the flags.

---

## 2026-12-18 · Archive the EA's tick files before they roll over

- Added `scripts/archive_ticks.sh`: copies the terminal's tick CSVs (never
  moves, never deletes) into `data/research_capture/ticks/<UTC date>/`, skips a
  file whose bytes are already archived, and appends `archived_utc · sha256 ·
  bytes · source · copy` to `manifest.tsv` so a research CSV can be traced to
  exact inputs. Idempotent, `--dry-run` supported, exits non-zero only when the
  source folder is missing or a copy fails.
- Why this is not housekeeping: the tick files are a rolling buffer that the EA
  overwrites, and they are the only place observed spreads exist. Losing them
  loses the only evidence source the CHoCH screen has, and the screen needs
  months of capture.
- `GOLD_MT5_FILES` / `GOLD_TICK_ARCHIVE` override the paths; the archive is
  already gitignored. README documents the cron line and the rebuild command.

---

## 2026-12-17 · Build research bars from the EA's tick files, and an explore mode

- The deployed terminal turned out to have **no M5 bar export at all** — only
  tick files (`time_msc_*, bid, ask`) in `Common/Files`, plus the EA's own
  200-bar diagnostic. That is the better source: the spread is observed per
  tick, where an MT5 bar export stores zeros. Added
  `gold_bot/tick_import.py`: aggregate any number of tick files into canonical
  M5 UTC bars (OHLC from **bid**, `tick_volume` = tick count, `spread` = median
  ask−bid per bucket in hundredths of a dollar), de-duplicating identical ticks
  so overlapping exports can simply be listed together.
- It reads all three layouts this EA has written, and **does not trust column
  names**: the legacy `time_msc_utc` column in that folder demonstrably holds
  *server* time (its first row equals `gold_alert_ticks_v101`'s `time_msc_raw`),
  so the server offset is subtracted unless `--legacy-utc-column utc` says
  otherwise. No timezone is ever guessed from the clock; a file with
  `time_msc_raw` and no offset column is refused.
- Buckets whose median spread is zero (stale quotes) are dropped and counted
  rather than written, and the output is validated with the evaluator's own
  `load_research_bars` before it is accepted.
- `choch_eval --explore`: describes what the detector printed on the range that
  exists (detector activity, R expectancy, cost stress) under a "DESCRIPTIVE
  ONLY, NOT EVIDENCE" banner, always exits 1, and names why a verdict is not
  available yet. The screening gates need 40+ days; a capture measured in days
  is only useful to watch.
- `selfcheck` requires and imports `tick_import`.
- 13 new tests (10 tick aggregation/layout/dedup/guards, 3 explore/CLI);
  `pytest` 444 → 457. No order path, no EA change.
- `--explore` now explains a silent run instead of just reporting it. Every
  lifecycle that ends without a retest is recorded with the checks that ever
  passed, printed as `location n/N · right_level n/N · body_close n/N ·
  displacement n/N`, so "no CHoCH candidate formed" is distinguishable from
  "the break was a wick" and from "the body never cleared the ATR". This came
  from a real run: 38 sweeps produced **0** confirmations over 10.7 days of XM
  ticks, against 7 confirmations / 6 retests on the bundled 15-day M5 fixture
  covering the same dates — a difference worth diagnosing rather than assuming.
- Explore also accepts a file with no observed spread now (the state machine
  never reads it) and omits every priced number, so detector diagnostics can be
  run on the bundled fixture. `load_research_bars(require_spread=False)` is the
  only door, and it is unreachable from an evidence run.
- `--explore` also prints a `SAMPLE BUDGET`: lifecycles/day, the check funnel,
  observed (or implied) confirmations/day, and how many days of capture the
  predeclared 30-retest gate needs. The first real funnel said:
  location 37/42 · right_level 24/42 · **body_close 11/42** · displacement 14/42,
  i.e. the binding constraint is wick breaks, not the ATR threshold — a
  sensitivity run on the bundled fixture (1.5× → 6, 1.2× → 7, 1.0× → 9
  confirmations) confirmed displacement is not what is rationing setups. At the
  observed ~0.15–0.2 retests/day, 30 retests is months of capture, which is a
  property of the rule set the screen now makes visible instead of surprising.
- 2 more tests; `pytest` 457 → 459.
- `tick_import --cross-check <gold_m5_diag.csv>`: the live card runs on MT5 bars
  while research runs on tick-derived bars, so the two are compared directly on
  their overlap — median and worst close/high/low delta plus the spread delta,
  then PASS or DIFFERS with the worst offenders listed. This is the last
  unverified link in the chain: a disagreement here would mean the research
  screen has been studying a different market than the dashboard, which is
  exactly what a "0 confirmations" result invites you to suspect.
- 4 more tests; `pytest` 461 → 465.
- The cross-check now gates instead of only reporting: a DIFFERS verdict writes
  nothing and exits 4, so a cron job cannot quietly produce a research CSV that
  disagrees with the terminal. `--accept-mismatch` writes it anyway for the case
  where the difference has been explained. "No overlap" stays unverified rather
  than being counted as agreement.

---

## 2026-12-17 · MT5 export gate for the research CSV (before choch_eval can run)

- Added `gold_bot/mt5_research_import.py`: converts an MT5 history export into
  the canonical M5 CSV the evaluators read, and **refuses** the export when it
  cannot support a cost estimate. MT5 routinely stores a `SPREAD` column that is
  all zeros (or none at all); `mt5_import` substitutes the engine's $0.30
  default in that case, which is right for the simulator and wrong for research —
  the evaluator would charge a fabricated spread and report it as observed. The
  gate checks the new `spread_observed` flag and stops (exit 3).
- Same gate rejects non-M5 intervals (the state machine is M5-only), files under
  500 bars, and a `--holdout-start` that leaves under 20 days of warm-up history
  or under 20 days of holdout, so a run cannot be silently impossible.
- `mt5_import.parse_export` now reports `spread_observed` and says explicitly
  when it is substituting the default (`"spread column is present but every
  value is zero"` / `"no spread column"`). Additive; existing output unchanged.
- `--timezone` is required and named: MT5 stamps bars in broker-server time while
  the session/POI logic assumes UTC, and a fixed offset is wrong across a DST
  change.
- `selfcheck` requires and imports the new module.
- 9 new tests (zero spread, missing spread, non-M5, short files, holdout outside
  the range, overwrite guard, missing file, required timezone, parser honesty);
  `pytest` 435 → 444. No order path, no EA change.

---

## 2026-12-17 · CHoCH reversal evidence screen — and why it cannot pass yet (PR G)

- Added `gold_bot/choch_eval.py`: replays the **live** loop bar by bar — the same
  `choch.evaluate()`, the same 1,500-bar window the server holds, the same
  reset-on-gap rule — instead of a bespoke research detector, so the screen
  cannot quietly study a setup the dashboard never prints. Every retest becomes
  a plan; plans fill at the **next** bar's open with half the observed spread
  plus adverse slippage, resolve stop-first when a bar touches both levels, run
  one position at a time, and exit at TP1 / stop / a 4-hour time exit.
- Discipline copied from `consensus_eval`, because the failure mode here is
  self-deception: `--provenance` and `--holdout-start` are required and applied
  before any result is printed, the data audit must be trustworthy, the holdout
  needs 20 days and 30 retests, both chronological halves must be positive, the
  expectancy CI must clear zero, **and** a 2× cost-stress run must clear zero.
  Exit code 0/1/2 so it can gate a deploy. Retests that would have been pushed
  are reported as a post-hoc slice, labelled as a slice.
- Detection runs once and is resolved twice (base + cost stress), which halved
  the runtime (~30 ms/bar at the default window); a progress line goes to stderr
  because a silent 20-minute command looks broken.
- **Verdict: cannot be evaluated on anything in this repository.**
  `data/GOLD_M5.csv` has no observed spread — the loader refuses to invent one,
  exactly as `consensus_eval` does — and spans 15 days against a 20-day gate, so
  a run stops at `FATAL: at least one bar has no observed spread`. That is the
  correct output: the obstruction is the data, not the harness. Until a real
  broker export is screened against a predeclared holdout, the card stays an
  untested hypothesis and `GOLD_CHOCH_ALERTS` stays `0`.
- `selfcheck` now requires `choch_alerts.py` (missed when the alert module
  landed) and `choch_eval.py`, and imports both.
- Fixed `test_gap_sanity_check_uses_the_real_feed`, which failed purely because
  the calendar advanced past the bundled fixture and the (expected) staleness
  warning it raises is a WARN, not a gap-rule failure.
- 15 new tests (fills, stop-first, one-position-at-a-time, gap boundary, window
  guard, no-future-bar replay, zero-spread refusal); `pytest` 420 → 435. No
  order path, no EA change.

---

## 2026-12-17 · CHoCH reversal wired into the dashboard + Telegram (still read-only)

- `gold_bot/live_alerts.py` now owns a `ChochObserver` (via
  `choch_alerts.ChochAlerter`) and observes the newest closed M5 bar right after
  the consensus journal step. The state machine always runs, even with pushes
  off, so the card can be compared with the tape before anyone enables alerts —
  `enabled` gates delivery only. Resets on queue overflow, feed gap and errors
  follow the existing monitor rules; `status()["choch"]` and `choch_status()`
  expose it.
- `/api/consensus` and `/api/live-alerts` carry a `choch` block: `state`,
  `direction`/`side`, `poi`, `sweep`, `choch`, `entry_zone`, `invalidation`,
  `targets` (with R), `checks`, `missing`, `alertable`, `best_r`,
  `bars_to_expiry`, `hint` and an `alerts` summary. Read-only: a request reads
  the snapshot and never advances it, and the block is excluded from the 7-vote
  majority and the entry-timing gate.
- New dashboard card *CHoCH reversal · read-only state machine*: five lifecycle
  steps, the four checks, the plan (entry zone / invalidation / TP1 R) and what
  is still missing. `zone_visuals.js` gained `chochModel()` (pure; fails closed
  to "off" when the block is absent, keeps the badge neutral in idle/terminal
  states) so the card is testable without a DOM.
- `gold_bot/choch_alerts.py`: five `CHOCH_*` events, state-change only, behind
  `GOLD_CHOCH_ALERTS=0`. `GOLD_CHOCH_MIN_R` (1.2, clamped 0.5–5.0) and
  `GOLD_CHOCH_DISPLACEMENT_ATR` (1.2, clamped 1.0–2.0) are read at process
  start; `GOLD_CHOCH_TELEGRAM_EVENTS` defaults to
  `CHOCH_CONFIRMED,CHOCH_RETEST,CHOCH_INVALID`. POI/SWEPT are silent by default,
  poor-R setups are never pushed ("TP1 under the R gate"), and `CHOCH_INVALID`
  is sent only for a setup whose confirmation was announced. Sends still require
  `GOLD_LIVE_ALERTS` **and** Telegram credentials.
- Static asset versions bumped (`?v=20261217-choch`) so a cached
  `zone_visuals.js` cannot hide the new card.
- Tests: 16 for the alert gates and message, 1 for the always-on `choch` block,
  3 new server assertions, 4 for `chochModel`; `pytest` 403 → 420 and
  `node --test tests/js/zone_visuals.test.js` 13 → 17. No order path, no EA
  change.

---

## 2026-12-17 · CHoCH reversal state machine (core, default-off)

- Added `gold_bot/sessions.py`: Asian / London / New York session windows
  resolved through `zoneinfo` (no fixed UTC offset), completed-session and
  prior-trading-day extremes. Overlap bars (13:30–16:00 UTC) count for **both**
  London and New York; a running session is exposed only as `developing`, never
  as a level. NY is 09:30–17:00 America/New_York to match `levels.RTH_OPEN/CLOSE`
  — two definitions of "New York" in one dashboard would be a trap. 9 tests.
- Added `structure.external_swings()`, `structure.swing_origin()`,
  `structure.is_external()` and a public `structure.events()` alias: a 3-bar
  pivot is **not** automatically "the swing that produced the last high/low",
  and the difference is what the CHoCH right-level check needs. Purely additive;
  the descriptive card, the 0.25×ATR flag and every existing test are unchanged.
- Added `gold_bot/poi.py` (M15/H1 points of interest: unmitigated FVGs, active
  order-block candidates, session and prior-day extremes, with mitigation and
  priority) and `consensus.aggregate_closed()` so POIs share the exact
  complete-bucket rule the 15m/1H trend context already uses. H4 is deliberately
  absent: 1,200 M5 bars make ~26 H4 bars, which is not a structure read.
- Added `gold_bot/choch.py`: `IDLE → POI_TOUCHED → SWEPT → CHOCH_CONFIRMED →
  RETEST_ZONE` with all four checks (location, right level, body close,
  displacement) reported individually, frozen levels, invalidation, expiry and a
  burned-POI set. `evaluate()` is pure; `ChochObserver` guarantees one
  evaluation per closed bar so polling cannot re-fire. Defaults: 1.2×ATR
  displacement (0.8× when a fresh FVG is left), 8-bar CHoCH window, 20-bar sweep
  window, stop 0.15×ATR beyond the sweep wick, TP1 = nearest opposing liquidity,
  and an `alertable` gate requiring TP1 ≥ 1.2R.
- Nothing was wired in that change: no `/api/consensus` field, no dashboard card,
  no Telegram event, no env flag (wiring landed in the entry above). 37 new
  tests; `pytest` 366 → 403.
- `selfcheck` now requires the three modules, imports them, and greps
  `mt5/GoldReadOnlyBridge.mq5` for `OrderSend` / `CTrade` / `OnTradeTransaction`
  style symbols (`mt5 EA is read-only`). The EA itself is untouched.

---

## 2026-12-17 · CHoCH reversal audit + read-only implementation plan

- Added [`docs/choch-reversal-plan.md`](docs/choch-reversal-plan.md): a
  rule-by-rule audit of the requested SMC "Change of Character reversal" against
  the current code, and a phased, default-off design for implementing it as a
  read-only dashboard/Telegram module.
- Finding: swings, body-close BOS/CHoCH, sweeps, FVGs, order-block candidates
  and an ATR displacement flag already exist (`gold_bot/structure.py`), but the
  *setup* does not — there is no per-POI lifecycle, no Asian/London/NY session
  extremes (`levels.session_of` is RTH/ON only), no HTF POI registry, no
  external-vs-internal swing test, no 1.2–1.5×ATR displacement or
  FVG-left-behind requirement, and no CHoCH alert events.
- Also documents the data constraint: the bridge posts closed M5 (+ optional
  180 M1) only, so M15/H1 POIs are derivable by aggregation but **H4 swings are
  not** (≈26 H4 bars from 1,200 M5 bars; the server caps at 1,500).
- No code path changed: no new endpoint, no EA change, no order execution.

---

## 2026-12-17 · PR #187 — Show alert dispatch and M5 bar timestamps

- Consensus Telegram footers now distinguish the dispatch time from the opening
  timestamp of the M5 bar used for evaluation. Closed-bar evaluation behavior is
  unchanged; this removes ambiguity when the notification is sent after the bar
  has closed.

---

## 2026-12-17 · Consensus alert entry discipline & calmer WAIT wording

- Dropped `STRONG` / `VERY STRONG` labels from `CONSENSUS_WAIT` alerts and
  replaced the chasing `Entry ref` on `WAIT FOR PULLBACK` with the `VWAP` to
  `VWAP ± 1.5×ATR` pullback zone (plus extension in ATR in the header).
- Added an `Entry discipline` line on `CONSENSUS_READY` (and
  `WAIT FOR CONFIRMATION`) showing the `1.5R` preferred fill, the `1.0R` hard
  no-chase cap `(SL + TP1) / 2`, and a warning if the live ref is already past
  the cap.
- Added the aligned prior-value zone's far edge (and a `wide zone (>1×ATR)`
  flag when applicable) to the confluence note.
- Relabelled `WAIT → INVALID` as `WAIT CANCELLED (never turned READY)` without
  a misleading `Prior ref SL`, and added `NEUTRAL` counts to invalidation
  reasons (`BUY / SELL / NEUTRAL`).

---

## 2026-12-17 · Execution plan

- Added [`docs/execution-plan.md`](docs/execution-plan.md) tracking completed
  PRs (#173–#179), immediate live verification steps, server hygiene, ongoing
  research/journal collection, conflicting open PRs to triage (#166, #158,
  #119), and optional future backlog items.
- Fixed the day-of-week clock flake in
  `tests/test_depth.py::test_weekend_only_window_is_not_mistaken_for_truncation`
  (which failed mid-week once `[now-3d, now]` stopped crossing a weekend) so
  CI is green on every day of the week.

---

## 2026-12-17 · Prospective market-data capture

- Persisted fresh Bid/Ask quote samples and newly closed M5 OHLCV bars from
  the existing read-only bridge to gitignored local JSONL files. Capture is
  market-only; no account data, credentials, or trade actions are stored.
- Added a canonical CSV exporter using median sampled spread per M5 bucket;
  missing spreads are omitted, never imputed. Documented limitations and the
  120-day sample requirement in `docs/prospective-market-data.md`.

---

## 2026-12-17 · FVG confluence holdout analysis

- Extended the consensus historical evaluator with a **read-only observational
  breakdown** comparing unchanged baseline holdout trades that did and did not
  have a touched, direction-aligned unfilled FVG at the decision bar. Includes
  coverage and subgroup expectancy/uncertainty; no filter or live signal logic
  changed. Documented the definition and limits in `docs/fvg-evaluation.md`.

---

## 2026-12-17 · Hypothetical signal journal

- Added an opt-in Telegram journal for hypothetical `CONSENSUS_READY` and zone
  `TRIGGER` BUY/SELL calls. Each gets an entry message and an outcome message;
  WAIT/STALK/INVALID/CANCEL do not create journal entries. Nothing reads real
  MT5 fills or places orders.
- Outcome tracking evaluates subsequent closed M5 bars for TP1, stop, or a
  12-bar timeout, records R/MFE/MAE, uses conservative stop-first ordering when
  one candle hits both levels, and marks gaps/restarts unknown. The append-only
  local `data/journal.jsonl` is gitignored. Set `GOLD_JOURNAL=1` to enable;
  review descriptive stats with `python -m gold_bot.journal_report`.
- Documented limitations and interpretation in `docs/signal-journal.md`; a
  report does not establish an edge or justify live-rule changes by itself.

---

## 2026-12-17 · Liquidity beep — audible attention for liquidity warnings

- Added an optional **browser beep** for the liquidity warnings that were
  previously visual-only: on `/chart`, 1 beep when the proxy level escalates to
  WATCH and 3 beeps when it escalates to HIGH; on the guide page, 1 beep when a
  new liquidity sweep completes. Shared `gold_bot/static/liquidity_beep.js`
  (pure `liquidityBeepDecision` + Web Audio player) with a 🔔 toggle and Test
  beep button on both pages; the on/off choice is remembered per device via
  `localStorage` and defaults to off.
- The beep fires **only on escalation or a genuinely new sweep** — never on
  every 2s poll, never on the first snapshot after load/reconnect, and never
  while the feed is withheld — with a 60s cooldown against flicker spam. The
  `/chart` liquidity strip flashes when a beep plays. Browsers require one
  click to unlock `AudioContext`; the toggle/Test click does that, and any
  later click unlocks a previously-enabled beep after reload.
- No MT5 EA or server changes; read-only and not trade approval. Covered by
  `tests/js/liquidity_beep.test.js` (decision table, sweep identity, player
  cooldown/persistence with a fake AudioContext).

---

## 2026-12-15 · Liquidity & spread proxy warnings on Live trade chart (`/chart`)

- Added practical **liquidity-risk warning proxies** to `/chart` with **no MT5 EA
  changes required** (redeployed automatically by `scripts/autosync.sh` because
  all runtime edits live under `gold_bot/`):
  - additive `chart_flow` (240 M5 bars) and `chart_m1_flow` (90 M1 bars) arrays
    in `/api/consensus` forwarding the `tick_volume` and `spread` the MT5 bridge
    already sends, without changing the existing OHLC `chart` / `chart_wide` /
    `chart_m1` shapes;
  - a live liquidity status strip above the canvas, spread-vs-ATR / spread-vs-median
    subtext inside the Spread quote box, and a **Liquidity warnings · proxies only**
    sidebar card surfacing `WAIT — SPREAD` (`> 0.25× ATR`), spread widening
    (`≥ 1.5×` / `≥ 2.0×` rolling M5 median), broker tick-volume spikes
    (`≥ 1.5×` / `≥ 2.0×`), recent completed liquidity sweeps (reactive),
    proximity to confirmed swing highs/lows (`≤ 0.35 ATR`), and static ET/UTC
    transition clock windows (08:30 ET data slot, 09:25–09:45 ET RTH open,
    16:55–18:10 ET COMEX halt/rollover, late Friday UTC);
  - a toggleable `Liquidity · vol / spread / sweeps` chart layer adding a
    tick-volume + bar-spread sub-pane aligned under the candles (highlighting
    `≥ 2×` volume bars and `≥ 2×` median spread spikes), M5 sweep markers, and
    `Vol` / `Sprd` in the hover readout.
- All liquidity indicators are withheld when the live MT5 feed is stale or
  disconnected and explicitly note they are proxies only (cannot predict sudden
  unscheduled spikes without order book/DOM, tick streams, or a live news calendar).

---

## 2026-12-15 · Live trade chart tab (`/chart`)

- Added a second dashboard view, `/chart` (linked as a tab from the guide and
  back), showing the kind of annotated trading chart a trader reads at a
  glance, updated every 2 seconds from the existing live-MT5-only
  `/api/consensus` payload:
  - large live M5 (and optional M1) candlesticks over a wider 240-bar closed-bar
    window (`chart_wide` is additive; the established 90-bar `chart` payload is
    unchanged);
  - the reference plan drawn on the chart and as a live R tracker: entry line,
    SL line, TP1/TP2/TP3 lines, risk and reward boxes in the forward area, and
    right-axis tags that never overlap;
  - prior-value zones shaded as buy/sell bands, descriptive structure overlays
    (BOS/CHoCH levels, unfilled FVGs, order-block candidates, last confirmed
    swing high/low), recent live-alert markers on the bars they fired on, and
    a "TP HIT · last closed bar" style badge when the latest closed bar or the
    live mid has reached a shown target;
  - a bar-close countdown for the next M5 close (honest grace state when the
    bridge is late), hover crosshair with OHLC readout, and layer toggles for
    plan / zones / structure / alert markers;
  - side panels for the plan levels with distance-in-R, the hypothetical
    target/SL tracker (closed-bar range or live mid — never a claimed fill),
    zones with distance from live mid, structure state, and the alert feed.
- Overlays are withheld whenever the live quote/closed bars are stale or
  disconnected; the chart then shows candles only and says why. It never
  substitutes CSV/replay data. Read-only: no order path was added, and the
  tab explicitly states it is not trade approval.
- Helpers live in `gold_bot/static/trade_chart_helpers.js` (pure, covered by
  `tests/js/trade_chart.test.js`); page/script in `trade_chart.html` /
  `trade_chart.js`; `/chart` route and `chart_wide` payload covered in
  `tests/test_server.py`.

---

## 2026-12-14 · Cost-aware holdout evaluator for live consensus rules

- Added `python -m gold_bot.consensus_eval`, a research-only replay of the current closed-bar consensus/timing checks. It requires canonical M5 bars with positive observed spread on every row; it never substitutes the general loader's default spread.
- Signals fill no earlier than the next bar open, with spread and adverse slippage. Stops win ambiguous same-candle exits, the simulated full position exits at TP1 or stop, and a 12-bar time exit plus 2x cost stress are explicit.
- Requires a predeclared UTC holdout start and separate minimum history/holdout periods, sample counts, positive confidence intervals, and positive cost-stress results. Provenance is user-supplied, not authenticated; a pass is only a screen for further paper testing.
- The bundled M5 fixture is rejected because its spread field is zero and its history is too short/unverified. This adds no live trading path and does not show that the strategy has an edge.

## 2026-12-14 · Quiet non-actionable regime-change alerts

- MODE changes stay visible in the dashboard feed but Telegram marks them silent, like STALK/CANCEL notices. Recent fixtures showed regime labels flickering repeatedly in a session; they are context, not urgent trade events.
- The alert spam regression now measures non-silent/actionable push notifications rather than counting every low-priority feed transition. The latest fixture produces 24 non-silent events versus the prior 51, while preserving the transition log and trigger/stop/target alerts.

## 2026-12-14 · Risk-verification hard stop on technical checklist

- Technical conditions that previously displayed a green `BUY/SELL ENTRY WINDOW` now return `WAIT — RISK NOT VERIFIED`, while exposing a separate `technical_checks_passed` flag for transparent diagnostics.
- The dashboard renders directional lean as neutral-toned and explicitly says it is not trade approval. It cannot verify account equity, open exposure, broker contract, or actual-fill risk; the combined checklist continues to fail closed unless risk is verified.
- Added a prominent loss-recovery caution and clarified that this project is a GOLD (XAUUSD) guide, not a stock picker. No order path was added. This change reduces the chance that a technical heuristic is mistaken for permission to trade; it does not improve or validate strategy performance.

## 2026-12-14 · Structure-anchored SL/TP on the consensus trade plan

- The consensus trade plan now anchors levels to confirmed chart structure when available (SMC-style): SL is placed beyond the nearest confirmed protective swing (with ATR buffer / floor), and TP prefers opposing confirmed swing liquidity levels; when no usable structure level exists it falls back to the previous recent-swing + ATR-bounded 1R/1.5R/2R plan.
- The dashboard plan labels now show the SL/TP source (structure vs R-multiple) so the anchoring is visible.
- This is chart-structure anchoring for the read-only guide — not a new validated edge and not auto-execution. The structure read remains unvalidated context (see the structure-eval note).

## 2026-12-14 · SMC pipeline gauge on the live dashboard

- Added an **SMC pipeline gauge** card to the read-only live dashboard. It maps the bot's real checks onto the four SMC-style stages from the setup diagram: (1) market structure (BOS/CHoCH/sweep/FVG context), (2) zone/location (prior-value zone + no-fly/price-in-zone state), (3) entry confirmation (the closed-bar timing/candle checklist), and (4) MT5/risk gate (feed freshness, spread gate, and the risk-not-verified warning).
- The gauge is descriptive only. A green "READY" stage means that specific check is satisfied on the latest closed bar; it is **not** a trade instruction, not auto-execution, and not a guarantee. It is computed client-side from the existing `/api/consensus` payload (`ZoneVisuals.pipeline`) so no new execution path or unvalidated signal was added.

## 2026-12-14 · Cron: tolerant env sourcing and a cron health check

- `scripts/autosync.sh` now sources `/etc/gold-scalper/mt5-bridge.env`
  itself and tolerates a missing file or a malformed line. Previously a cron
  line that wrapped it in `set -e; . env` died silently (rc 127, job never
  ran) if the env file had one bad line — reproduced and fixed.
- `selfcheck` adds `cron jobs installed`: verifies the autosync and `@reboot`
  lines exist, their script paths exist, quoting is balanced, and the autosync
  log was written within 45 minutes.

## 2026-12-14 · Explain why the MT5 snapshot is missing after a restart

- The dashboard holds the live snapshot in memory only, so a reboot leaves it
  empty until the EA posts again. That was correct but silent: a rebooted
  server showed "WAITING FOR MT5" with no way to tell an absent token from an
  EA that had not sent yet.
- `/api/mt5/status` (and `/health`) now include `snapshot_in_memory`,
  `server_started_at`, `last_accepted_at`, `last_ingest_at`,
  `last_ingest_result`, `last_ingest_reason`, since-start attempt/reject
  counters, and a one-line `hint`. The dashboard shows an **MT5 bridge
  status** card with the hint; `selfcheck` adds `mt5 bridge token` and
  `mt5 bridge delivering` checks.
- Only diagnostic timestamps/result strings persist, in the gitignored
  `data/mt5_ingest_state.json` — no prices, account values or tokens. The
  snapshot itself is still memory-only and never written to disk.
- **Not** the token: the screenshot's `WAITING FOR MT5` pill only renders when
  `GOLD_MT5_INGEST_TOKEN` is configured. A missing token shows red
  `SETUP REQUIRED` / `configured: false`.

## 2026-12-14 · Market structure read: BOS, CHoCH (break of character), sweeps, FVGs

- Added `gold_bot/structure.py` — confirmed swing pivots (3-bar strength),
  HH/HL vs LH/LL sequence, **BOS** (continuation) vs **CHoCH / break of
  character** (first break against the sequence), liquidity sweeps (wick
  through a swing with a close back inside) and unfilled 3-bar FVGs. Every
  break is close-confirmed, displacement-filtered (body ≥ 0.25 ATR) and never
  reads a bar later than the one requested.
- Surfaced as an **excluded-from-majority** panel on the dashboard and as
  `structure` in `/api/consensus`, with break levels drawn faintly on the
  chart. It does not open the entry window and places no order.
- Honesty check, same harness as everything else (`python -m
  gold_bot.structure_eval`): bundled 2-yr H1 fixture, 66 trades, expectancy
  +0.06R, 95% CI [-0.24, +0.37], both halves positive, bootstrap P(profitable)
  61% → **FAIL: not enough evidence**. The 6-day M5 fixture flips sign across
  the split (noise). The prior "parked on evidence" conclusion is unchanged;
  this is context for a human read, not a claimed edge.

## 2026-12-09 · Private sizing and conservative lot cap

- PR #156 added opt-in read-only account/spec snapshots and a separately
  authenticated, indicative equity-risk estimate. The normal risk-verification
  gate remains closed; actual broker loss and execution can differ. The EA
  compiled in MetaEditor, but live account integration has not yet been tested.
- Cap indicative position sizes at **0.01 lots** as well as the configured
  equity-risk budget. If the broker minimum exceeds either limit, stand aside;
  never round a size up to the minimum. This is not a guaranteed loss limit.

## 2026-12-09 · Live guide safety review

- Keep zone targets strictly ordered, and mark market levels separately from
  illustrative R projections. Hypothetical target tracking follows that order.
- Hide unverified model position quantities and explicitly flag the planning
  balance and broker-contract assumptions. The combined checklist stands
  aside until account risk can actually be verified; no such verification is
  currently implemented.
- Mark an overdue or missing latest M5 candle stale, with a one-minute delivery
  grace after its expected close. M15/H1 context uses complete, closed M5
  buckets, and the entry window waits for adequate, current closed H1 history.
- These are safety and presentation corrections, not evidence of a profitable
  strategy. The prior negative strategy evaluation below still stands.

## 2026-12-08 · Parked on evidence: the strategy does not work

Decision: **stop**, recorded here so the conclusion is not quietly
re-litigated by a later round of parameter fiddling.

The two-year hourly test (`gold_bot.evaluate`, 11,310 real `GC=F` bars):

```
trades 120 · expectancy -0.079R · 95% CI [-0.29, +0.13] (p=0.46)
win rate 39.2% · profit factor 0.84 · split sample -0.235R then +0.078R
bootstrap P(profitable) 19% · median drawdown 13.6%
```

A 39% win rate against 1.5R/2.5R targets needs ~40% before costs; the spread
puts it under. The halves disagree on sign, so there is no regime being waited
out. Drawdown trips the daily limit before any edge could express itself.

**What this is not.** It is not a bug report, and it is not an invitation to
tune. The parameter neighbourhood was already shown uniformly negative across
15 cells (`0 of 15` profitable), and 20+ configurations have been searched —
a cost the deflated Sharpe now charges every future claim. Reopening this
needs a different thesis and data the repo has never seen, not a better dial.

**What survives.** The apparatus, which is the part that generalises: honest
fills, verified data, a harness with CIs / walk-forward / bootstrap /
deflated Sharpe / trial ledger, and `selfcheck` + `selftest` that run on the
trading box with no dependencies. That tooling measured its own strategy and
returned a no — which is the tool working, not failing.

## Unreleased

### Simplified to one live-MT5-only trade guide

Replaced the main page, `/guide`, and `/consensus` with one read-only dashboard
focused on live GOLD M5 entry timing, quote-based entry references,
ATR/structure-informed SL/TP guide levels, and M5/M15/H1 context. Added a
closed-bar candlestick chart and current-session high/low context. The live
checklist calls out stale feeds/quotes, spread, candle confirmation, VWAP
extension, and opposing H1 trend. Missing or stale MT5 data now produces a
waiting state; the dashboard never substitutes replay/CSV data. Removed the
simulated order/control API from the server's HTTP routes, and disabled legacy
CSV simulator autorun by default. No MT5 installation or service configuration
is changed by these code updates.

### Authenticated read-only MT5 live-bar bridge

Added a GOLD M5 Expert Advisor that publishes completed bars and a current
bid/ask quote to a bearer-token-protected local endpoint. The server validates
symbol, timeframe, time alignment, OHLC, spread, quote, and closed-bar status.
The EA and dashboard do not place orders. The bridge and host setup notes are
in `mt5/GoldReadOnlyBridge.mq5` and `docs/mt5-live-bridge.md`.

### MT5 CSV import with validation and reversible replay switch (legacy tool)

This legacy developer workflow can preview common MT5 bar exports, require
explicit timestamp timezone and spread-point-size inputs, normalize timestamps
to UTC, and validate OHLC, duplicates, and warmup before switching a replay
source. It is not exposed by the live-only dashboard and is not a data fallback
for live guidance. Ambiguous/nonexistent DST wall times are rejected instead
of guessed.

### Gold consensus analysis (now presented inside the single live guide)

The analysis uses seven rule groups: EMA trend, RSI, MACD, session VWAP,
volume profile, 20-bar structure, and volume impulse. Each casts BUY / SELL /
NEUTRAL; a strict 4-of-7 majority is required for a directional indication.
The single dashboard shows the vote breakdown and ATR/swing-referenced SL and
TP levels. Without a majority, levels are labeled provisional. These are
correlated technical heuristics, not a probability estimate or guarantee.

## 2026-12-08 · The gate cried wolf on a healthy server

First real run on the actual box came back:

```
[FAIL] test suite
       (no output)
       → do not deploy on a red suite
```

**The server was fine.** `pytest` is simply not installed for the interpreter
that runs the bot, and CPython writes `No module named pytest` to **stderr** —
which `check_tests` never read. It reported `(no output)` and blocked.

A diagnostic that hides the diagnosis is worse than no check: it reads as
"your tests are red" when the truth is "you never ran them here", and it
undermines trust in every other line of the report.

**Fixed.**

* A missing pytest is now a **skip** (non-blocking) that says so. A genuinely
  red suite still **blocks** — both paths are tested.
* **New `gold_bot/selftest.py`** — 13 dependency-free smoke checks (imports,
  stooq parsing, naive-UTC convention, ask/bid fills, slippage direction,
  position sizing, the 22:00 trading-day roll, timeframe-aware gap rule,
  normal-distribution helpers, deflated-Sharpe accept *and* reject, reference
  checker accept *and* reject, live CSV well-formedness, a full backtest).
* Wired into selfcheck as **"core behaviour"**, so a runtime box with no
  pytest can still prove its decision-critical code executes.

That last point matters: previously the only way to know the code *ran* was a
suite that could not be installed on the box doing the trading.

**Tests:** 247 total (12 new), and the smoke checks were verified to fail when
their subject is broken — fill pricing, the daily-gap regression, non-monotonic
timestamps, and red-suite blocking each have a failing-path test.

## 2026-12-08 · Sanity gate: verify the real server, not the test box

Every result in this project so far was produced on a machine that reaches no
data feed at all, and the numbers were then discussed as if they described the
server. They do not. Two distinct environments were being conflated:

| | sandbox | server |
|---|---|---|
| Yahoo / Stooq | blocked | reachable |
| live CSV | whatever was committed | updated every 15 min |
| data files present | only what is in git | the operator's own downloads |

The right fix is not a checklist to tick by hand — that is a promise to
remember. It is `gold_bot/selfcheck.py`, the checklist **as code**, run on the
box that trades.

**Checks:** python >= 3.11 · required files · every module compiles and
imports · checkout commit + dirty files · live CSV loads, has enough warm-up
bars, is current, and its bar spacing / gap rule are sane · bars inside
verified price history · reachable feed (`--network`) · test suite · running
server's build matches the checkout.

Every check prints what to **do** when it fails, because "FAIL: gap" is not
actionable. Exit 1 blocks; a blocked feed and an unverifiable future year are
warnings, not blockers.

**`scripts/preflight.sh`** wraps it for deploys and fingerprints the five
decision-critical modules before and after the run, aborting if they changed
mid-check — which is exactly what autosync does when it lands during one.

**Deliberately not a strategy verdict.** A PASS means the measurement
apparatus is sound, never that the strategy works. That stays with
`gold_bot.evaluate`, and the README documents the five-step loop
(preflight → change → preflight → evaluate → compare at a recorded commit).

**Tests:** 14 new (failing paths mostly: missing files, syntax errors, import
errors, network blocks, and a guard that selfcheck never writes to the live
CSV). 235 total.

## 2026-12-08 · First real backtest: 120 trades, and the answer is no

Two years of real hourly gold (11,310 bars, 2024-12-18 → 2026-12-08) through
the full harness:

| metric | value |
|---|---|
| trades | **120** |
| expectancy | **−0.079 R** |
| 95% CI | **[−0.29, +0.13]** (p = 0.46) |
| win rate | 39.2% (CI 30.9–48.1%) |
| profit factor | **0.84** |
| split sample | **−0.235 R** then **+0.078 R** — sign flip |
| bootstrap P(profitable) | **19%** |
| median drawdown | 13.6% (p95: 25.9%) |

This is the first genuinely informative result in the project, and it is
negative on every axis. The sample is large enough that the failures are not
noise artifacts: 120 trades, and the *expectation itself* is negative.

The bootstrap is the clearest number — resampling these trades gives a **19%**
chance of finishing profitable and a median outcome of −$16 on a $200 account.

**Two defects fixed in the reference checker** (the data was fine):

1. Violations printed `b["low"]` unconditionally, so a bar that breached the
   annual **high** reported a price *below* that high — e.g. `4534.80 outside
   [2615.26, 4549.81]`, a "violation" that visibly was not one. It now names
   the breaching side and the overshoot (`4560.00 ... by +10.19 (+0.22%)`).
2. No relative tolerance. The reference is **spot XAU**; the intraday feed is
   **COMEX GC=F**, and futures basis near a high is a few dollars. The 15
   flags were all ≤0.22% — a feed difference, not bad data. A 1% default
   absorbs that and is still far too tight to hide a real error (1% of $4,500
   is $45).

**Tests:** 221 total.

## 2026-12-08 · Hourly is the real target: 724 days served

The depth probe, now that it works, answered the question that decides this
project:

```
1h    longest window served: ~724 days -> 11,368 bars spanning 722 days
1d    longest window served: ~3650 days -> 2,513 bars spanning 3648 days
```

**Yahoo serves ~724 days of hourly gold** where 5-minute is capped at 5 days.
Two years of hourly bars is a genuine intraday sample — real sessions, real
value areas, real relative-volume baselines — and it is obtainable from a host
that cannot reach Stooq at all.

Verified the engine actually handles that shape rather than assuming:

| check | result |
|---|---|
| dominant interval detected | 3600 s |
| gap threshold derived | 180 min (3 bar-widths) |
| weekend closures found | 103 of 103, all exactly 50 h |
| weekday false positives | 0 |
| signals on 12,288 bars | 1,738 (291 above threshold) |
| trades executed | 74 across all three signal kinds |

That last row is the point: before the gap-rule fix, a coarse feed produced
**zero** trades. Now hourly and daily both trade.

Noted for honesty: 1h still refuses a *3-year* window (HTTP 422). The limit is
~724 days, not unlimited — the bisection finds where it actually is instead of
guessing.

**Tests:** 4 new (hourly recognition, weekend-only gaps, hourly trades, M5
invariants); 215 total.

## 2026-12-08 · Daily data was structurally untradeable (tz crash + gap rule)

Two defects surfaced by running against real daily bars.

**1. The depth probe crashed.**

```
TypeError: can't subtract offset-naive and offset-aware datetimes
```

`parse_yahoo` returns **naive** UTC, but request windows are built **aware**,
and `find_limit` compared the two. Every module's own tests passed because the
fixtures happened to be naive — a per-module test cannot catch a *convention*
mismatch. Fixed with `sources.to_naive_utc()` applied at every boundary, plus
`tests/test_tz_hygiene.py`, which pins the convention for all parsers.

**2. A three-year daily backtest produced zero trades.**

The 753 daily bars loaded fine, the reference check passed, 74 signals fired —
and the broker entered nothing. Cause: `bars_since_gap` compared every bar
spacing against a hardcoded `GAP_MINUTES = 30`, which is an **M5** notion of a
hole. At 1440-minute daily spacing *every bar* looked like a post-weekend
reopen, so the bot refused to enter anywhere for three years, with no error.

Fixed with a rule that clears both tests — longer than `GAP_MINUTES` **and** at
least `GAP_MIN_BARS` bar-widths wide. A single multiplicative factor could not
work: any factor large enough for daily (>= 289) swallowed the real 65-minute
intraday break, which is exactly what the first attempt did and what the A/B
comparison caught.

**Verified a no-op on M5**, which matters more than the feature: a bar-by-bar
comparison against the original algorithm over the entire file shows **zero**
differences, and old-vs-new gate logic gives identical trade counts and P&L on
both the current and pre-change datasets.

**Two bugs inside this fix, caught before merge:** `dominant_interval` returns
**seconds** and was compared against minutes; and my first regression test used
a synthetic daily series so smooth it generated **0 signals**, so it proved
nothing either way.

**Tests:** 211 total (byte-identical M5 guard, tz hygiene, daily gate).

## 2026-12-08 · HTTP 422 means "no", not "network down"

The depth probe on the real server returned:

```
5m    cannot fetch: ... answered HTTP 422
1h    cannot fetch: ... answered HTTP 422
1d    REAL HISTORY: 1093 days, retention 101%  (753 bars)
```

**The 1d line is the good news, and it is unambiguous:** Yahoo serves three
years of daily gold (`GC=F`), 2023-12-11 → 2026-12-08, retention 101%. That is
enough for a multi-regime study.

The 5m/1h lines were mislabelled. **HTTP 422 is an answer, not a failure.**
Yahoo is saying "that interval does not go back that far" — a statement about
available history. Reporting it as `cannot fetch` repeated the mistake from
the Stooq episode: blaming the wrong layer.

**Fixed.**

* Yahoo's 4xx **body** is now read and surfaced. It explains itself, and that
  text was being discarded.
* `HTTP_HINTS` maps the codes Yahoo actually uses here (401/403/404/422/429)
  to plain language and an action.
* `measure()` reports a **refusal** (with the code) separately from a
  **network failure**. They mean opposite things.
* `find_limit()` bisects for the longest window an interval really serves,
  because a refusal *bounds* the answer. Simulated against 7-day, 59-day and
  5-year caps; it finds each in a handful of requests.
* `backfill_yahoo.py` writes the longest window obtainable and states how
  long it actually was.

**A bug caught by that simulation:** the truncation test compared the returned
*span* to the requested window, so a 3-day request crossing a weekend (≈1 day
of bars) read as truncated and the answer collapsed to "0 days of history".
Truncation is the feed ignoring the far end, i.e. a late *first* bar — now
tested with a weekend-only feed.

**Tests:** 14 new; 198 total.

## 2026-12-08 · Depth probe: stop guessing how much history exists

`--check` on the real server settled the network question:

```
OK        yahoo GC=F  5m     79,010 bytes
OK        yahoo GC=F  1h    130,658 bytes
OK        yahoo GC=F  1d     23,733 bytes
BLOCKED   stooq xauusd m5    host did not answer before the timeout
```

Yahoo reachable, Stooq blocked. So the free multi-year M5 route via Stooq is
closed on that host, and the question becomes: **how far back can Yahoo
actually go?** The documented `range=5d` cap for 5m is only one way to ask —
the chart endpoint also accepts explicit `period1`/`period2` epoch windows.

Rather than assume either way, `gold_bot/depth.py` **measures** it. For each
interval it requests a long explicit window and reports the earliest bar
actually returned plus a **retention ratio** (`bars / expected`).

That ratio is the whole point. Two outcomes are indistinguishable from the
outside unless you compute it:

| what Yahoo does | bars returned | retention | verdict |
|---|---|---|---|
| honours the window | ~87,000 | 97% | REAL HISTORY |
| accepts it, keeps the last 5 days | ~1,900 | 2.1% | NO ARCHIVE |

The second is the trap: the request *succeeds*, so a naive check reports
"works" and you build a backfill on five days.

Also added `sources.yahoo_url()` with explicit period support, so the long
window can be requested at all.

**Tests:** 13 new; 184 total.

## 2026-12-08 · Backfill diagnosed the wrong thing; now it diagnoses the network

A real run on the server produced **24/24 failed windows**, eight minutes of
timeouts, and this conclusion:

> NOTHING downloaded — the source has no data for this range at this interval.

That message was **wrong**. The source was never asked: `stooq.com` could not
be reached from that machine at all. The tool cost eight minutes to learn
something one request answers, then blamed the data for a network block — the
worst class of bug, because it sends you to fix the wrong thing.

Meanwhile the same server reaches **Yahoo** perfectly well; its live feed had
been appending bars every 15 minutes throughout. One host is blocked, not the
internet.

**Fixed.**

* `sources.probe(url, timeout)` — never raises; answers "can this machine
  reach it?" in one call.
* A **preflight** before any window is fetched. An unreachable host now fails
  in ~0s with exit code **3** instead of 24 × 20s.
* `_classify(exc)` turns a socket error into a diagnosis and an action:
  timeout → firewall/ISP block; DNS failure → resolution blocked; TLS close →
  interception filter; refused → host up, port closed. The literal `[Errno]`
  is kept alongside it.
* Unreachable is now a **separate state** from "no data", with a different
  message, a different exit code, and a suggested fallback.
* `--timeout` to tell a slow host from a blocked one.
* `python -m gold_bot.sources --check` probes Yahoo 5m/1h/1d and Stooq and
  prints what this machine can actually use.
* Tests: 11 new (preflight short-circuits, injected fetchers never touch the
  network, unreachable ≠ data shortage, every error class).

Verified against the real block in this sandbox: 0s, exit 3, correct message.

## 2026-12-08 · Backfill: the system downloads its own history

Asked whether the system could download the needed file itself. Mostly yes,
and the useful answer splits in two.

**Live data was already automatic.** `scripts/refresh_data.sh` runs from
autosync every 15 minutes and appends new bars; the repo does not sit still —
it went 1,124 → 1,140 rows over roughly ninety minutes while this was checked,
each commit ahead of its own timestamp. Nothing to do there.

**History was not.** `sources.py` could only fetch *recent* windows: Yahoo's
`range` is relative to now and capped at `5d` for 5-minute bars, and Stooq's
`days` defaulted to 30. Neither can produce the multi-year file a backtest
needs.

**New.** `gold_bot/backfill.py` + `sources.fetch_stooq_range()`.

* Splits an arbitrary `--start/--end` into non-overlapping windows and fetches
  each one, so a 3-year archive is a few dozen requests rather than thousands.
* Reports **empty** and **failed** windows separately instead of silently
  returning a shorter file. A backfill that quietly yields 18 months when you
  asked for 3 years produces a wrong answer that looks like a right one.
* De-duplicates on timestamp (later window wins) and sorts.
* Writes to its own archive path — never into the live `data/GOLD_M5.csv`,
  which the server appends to and the bot repeatedly replays.

Also fixed: `fetch_stooq` could not be called for an arbitrary range at all,
and `fetch_stooq_range` now validates interval, both endpoints, and ordering.

**Not verified against a live source from here** — this sandbox has no route
to `stooq.com` or Yahoo (TLS closed), so the download path is exercised with
injected fetchers and the failure paths are tested explicitly. The first real
run should be checked against `--reference data/xauusd_annual.csv`.

## 2026-12-08 · Verified gold reference: turn "can't verify" into a pass/fail

The validation harness could only say *"no provenance"*. It now has something
to check against.

**Input.** A supplied Yahoo-style annual file (`data/xauusd_annual.csv`,
2023–2025, one candle per year). Every value reconciles with public history:

| year | open | high | low | close | real? |
|---|---|---|---|---|---|
| 2023 | 1828.86 | 2144.83 | 1805.10 | 2063.24 | yes |
| 2024 | 2063.76 | 2790.08 | 1984.39 | 2624.59 | yes |
| 2025 | 2624.84 | 4549.81 | 2615.27 | 4318.59 | yes (record ≈$4,550) |

This is genuine. It is also **useless as backtest input**: 3 annual bars
against a strategy needing a 200-bar EMA warm-up means the bot cannot form a
single signal, and an annual bar's range is ~205× an M5 bar's, so every
stop-distance calculation is meaningless at that resolution. It therefore is
*not* wired into `data/GOLD_M5.csv`.

**What it is good for.** As a falsifier. Any intraday bar must lie inside its
own year's high/low envelope, so a file claiming $3,700 in 2024 is provably
not gold — that year topped out at $2,790. `--reference` applies this and a
violation is fatal to the verdict.

Applied to the bundled sample: it spans 2026, which the reference does not
cover, so the honest answer is **"unverifiable"** — reported as a distinct
state from "verified". Verified the checker both ways (accepts valid bars,
rejects impossible ones; 9 new tests).

## 2026-12-08 · Validation harness — measure whether any of this is real

The fixes in #131–#133 made the *accounting* honest. They did not, and could
not, make the *conclusions* supportable, and a review of the merged state
found the gap:

* 19 trades gave an expectancy 95% CI of **[−0.58R, +0.56R]** — compatible
  with ruin and with an excellent edge at the same time.
* First half **+$6.83** (PF 2.84), second half **−$4.95** (PF 0.52). A sign
  flip between halves is the signature of noise, not of a decaying edge.
* A 15-cell grid (EMA 8–18 × threshold 65–75) was negative in **every** cell;
  the shipped config was merely the least-bad.
* The number of configurations tried was nowhere recorded, so the
  multiple-testing correction could not be computed at all.

None of that is a code defect. It is the absence of a test that could have
said "stop" — so this adds one.

**New.** `gold_bot/validate.py` + `python -m gold_bot.evaluate`.

| check | question it answers | why it is here |
|---|---|---|
| data audit | can this sample support any claim? | 7 days and unnamed provenance invalidate everything downstream |
| expectancy CI | how much could the edge be? | a point estimate without an interval invites false confidence |
| split sample | do the two halves agree? | a sign flip is strong counter-evidence |
| parameter surface | plateau or spike? | an isolated winner among losses is noise |
| walk-forward | does it work on unseen bars? | the only check that mirrors reality |
| bootstrap | how lucky was the drawdown? | separates skill from sequencing |
| deflated Sharpe | does it beat best-of-N luck? | corrects for the search that produced it |
| trial ledger | what is N? | Bailey et al. call an unreported N a form of fraud |

**Exit codes:** 0 only when every check passes, 1 when the evidence falls
short, 2 on bad input — so it can gate a deploy.

**A bug in the harness, caught by its own sanity check.** The first deflated
Sharpe implementation compared a per-trade Sharpe against a benchmark but
never divided by the standard error, so a genuine 0.30R edge over 300 trades
scored 56% instead of 99%. The fix is `Psi = Phi((SR − SR0)/SE)`; the
regression test (`test_deflated_sharpe_passes_a_genuine_strong_edge`) exists
because a statistic that rejects everything is as useless as one that accepts
everything.

**Verdict on the shipped sample: FAIL**, for six independent reasons, now
printed rather than argued. The strategy is *unproven*, not disproven — but
nothing in the dashboard is currently supported by the data behind it.

Not fixed here, and deliberately: the data itself. `data/GOLD_M5.csv` spans
2026-12-02 to 2026-12-08, is not verified against any broker, contradicts
known December 2025 gold levels (~$4,530/oz) by ~20%, and its first commit in
this repo is an autosync commit that predates its own first bar. No amount of
statistics rescues an unverified input; `--provenance` now forces that fact
into the report instead of letting it go unmentioned.

## 2026-12-08 · PR #133 — Honest fills: full spread both ways and the slippage the docs promised

The fill model quietly flattered the record. Two defects, both in `engine.py`:

1. **Exits filled at the raw price.** Entries lifted the ask (`close + spread/2`)
   but a long's exit sold at the raw `stop`/`t1`/`t2`, not the bid. So a round
   trip paid **half** a spread, not one. `close()` had the same flaw.
2. **`MKT_SLIP` was decorative.** It was declared, documented in the README
   ("spread/2 + 0.05 slippage on entries"), and never used. Only `STOP_SLIP`
   was ever applied.

**Now.** Explicit `_bid()` / `_ask()` helpers. Entries buy the ask (or sell the
bid) **plus `MKT_SLIP`**; every exit sells the bid (or buys the ask) **plus
`MKT_SLIP`**, and stops pay `STOP_SLIP`. Manual closes use the same path.
`unrealized()` marks to the side you could actually exit on.

Checkable identity, now a test — a flat round trip must lose exactly
`spread + 2 × MKT_SLIP` per ounce (0.40):

```
entry 4000.20  exit 3999.80  →  0.40/oz  →  −$0.12 on 0.3 oz
```

### The record moves — that is the point

| | before | after |
|---|---|---|
| total P&L | −$0.06 | **−$0.80** |
| profit factor | 1.00 | **0.95** |
| expectancy | +0.01R | **−0.01R** |
| max drawdown | 3.49 % | 3.69 % |
| trades / W-L | 19 · 9W/10L | 19 · 9W/10L (same entries) |

Hand-verified per trade: the $0.025–$0.11 cost per trade is exactly
`MKT_SLIP·qty + half-spread·qty + slip·qty` per leg (one example: −$0.0500
modelled vs −$0.0500 observed). The strategy was marginally profitable on
paper *because it was not paying for its exits*; with the real cost it is
marginally negative. A nine-trade sample proves nothing either way — but the
number is now honest, and that is what makes it usable.

### Also

- **Corrected my own earlier claim.** #131's note said risk was
  "0.53 %–1.00 %"; measured against the static $200 start one trade reads
  1.01 %. Measured correctly — against the balance *at entry* — **zero trades
  breach the cap** (max $2.02 against a $2.07 cap). README now says so.
- Tests: **76** (+3) — entry pays ask + slip both directions, exits pay the
  half-spread, stop fills pay spread + `STOP_SLIP`, and the flat-round-trip
  identity.
- Still open: a 0.1 oz position closes whole at T1 instead of scaling.

## 2026-12-08 · PR #132 — Daily limits now count the *trading* day, not the calendar day

The last item #131 flagged as "still assumed" is fixed.

**The bug.** The −3 % daily loss limit and the 10-trade cap keyed on
`bar["time"].date()` — the **UTC calendar day**. Gold's session rolls at
**22:00 UTC** (17:00 ET), so the 22:00–24:00 window counted to the day that
was already over. Two consequences:

- a trade at 23:30 paid its P&L into the *previous* day's ledger, so the
  limit could be hit twice in one real session (or never, if the losses
  straddled the roll);
- the trade cap could be spent at 23:55 and reset at 00:00 — before the new
  session's first bar.

On the bundled data this hit two trades: `2026-12-02 23:30` and
`2026-12-06 23:35` were booked to the wrong day.

**The fix.** `engine.trading_day(t)` — a bar before 22:00 UTC keeps its own
date, a bar at/after 22:00 belongs to the *next* date. `_day_pnl`,
`_day_trades`, `day_pnl()` and `trades_today()` all use it, so entry
counting and exit P&L land on the same day. `TRADING_DAY_ROLL_HOUR = 22`.

**Visible.** `/api/state` → `bot` now carries `trading_day`, `day_roll_utc`,
the day's P&L and the trade count; the dashboard's flat-panel line shows
`trading day 2026-12-08 (rolls 22:00 UTC) · 2/10 trades · day P&L −2.58`.

**Effect on the record:** none — no limit was reached on the bundled data,
so P&L is unchanged (19 trades, 9W/10L, −$0.06, DD 3.49 %). The per-day
counts now read 12-02: 1, 12-03: 6, 12-04: 3, 12-07: 7, 12-08: 2 instead of
the calendar-day split.

Tests: **73** (+4) — the 22:00 roll, a loss after the roll not blocking the
next day, the cap being per trading day (spent before 22:00, fresh after),
and the real dataset's counts landing on trading days.

## 2026-12-08 · PR #131 — Audit of #125–#130: three wrong assumptions corrected

An audit of the three latest PRs against the shipped data (not against the
docs) found three assumptions that were **stated as fixed but were not**, and
one "checklist" that could never fail. Each is pinned by a test now.

### 1. "Partial bars are dropped" was only half true — the live bug

`is_closed_bar()` rejected **odd seconds** only (`20:21:11`). But a feed
polled every 15 min returns the **candle still forming, on the grid**
(`06:40:00` fetched at 06:43) with a truncated range and partial volume.
That row passed the check, was merged into the CSV, hot-loaded, and the bot
signalled and traded on an unfinished bar.

- `sources.drop_forming()` — a bar is complete the moment **open + interval**
  has passed (15 s clock-skew allowance only). `merge_into()` uses it and
  reports `dropped_forming`; `sync()` passes the real interval
  (`_interval_seconds`), so m1/h1 feeds are not judged by an M5 rule.
- `engine.is_closed_bar(t, interval, now)` + `drop_partial_tail(bars, now)` +
  `load_bars(..., now=...)` — the loader applies the same wall-clock rule, so
  a CSV written by a pre-fix refresh is still safe to load. `reload_bars()`
  therefore cannot hot-load a forming candle either.
- Repro before the fix: merge a 06:40 candle at 06:43 → `added: 1`, the bot
  decided on it. After: `added: 0`, `dropped_forming: 06:40`.

### 2. The 16:00–18:00 ET window was modelled as "no data" — the feed has it

`levels.session_of()` returned `None` for 16:00–18:00 ET ("the gap"), but
this feed prints **48 bars a day** there (last bar 16:55 ET, 17:00 ET halt,
resumes 18:00 ET). Consequences: each of those bars became its own
`("gap",)` VWAP key — so the "session VWAP" restarted every single bar — and
the guide called it session `break` while still looking at the RTH that
closed an hour earlier.

- RTH close is **17:00 ET** now (`RTH_CLOSE`), matching the data. No
  timestamp is session-less any more, so VWAP can never reset mid-block.
  Bars wedged in the 17:00–18:00 halt are kept with the RTH that just ended
  (data wins over the calendar).
- This also fixes the guide's `prev` lookup at 16:xx ET — it now uses the
  RTH that just closed instead of one from the day before. Verified on the
  real data: 12-07 16:30 ET now sees 12-07, not 12-04.
- Bot result on the shipped data is unchanged (19 trades, 9W/10L,
  −$0.06) — the fix protects the *guide/VWAP* path, not the trade list.

### 3. "Risk 1% — never more than planned" was false at the size floor

`position_size()` did `max(0.1, floored)`, so on $200 a $40 stop returned
0.1 oz = **$4 = 2% risk** (a $100 stop: 5%). The docstring claimed the
opposite, and the old test asserted it.

- `position_size()` now returns **0.0** when the ideal size is under the
  0.1 oz venue minimum — "no trade" is a position.
- `Broker.open()` refuses a trade whose size would exceed the risk cap and
  says why (`stop too wide for a 1.0% risk on $200: 0.1 oz would risk $5.00
  vs the $2.00 cap — no trade`).
- `Position.risk_dollars` is now the **actual** risk of the size taken, and
  a new `risk_planned` carries the nominal cap, so R is not inflated by the
  floor. Guide zones carry `tradeable` / `size_note` and the size line can
  no longer show an over-risk "size".

### Also

- The guide **checklist** had three `{"ok": True}` rows — a checklist that
  can never fail. Those rows now evaluate the armed zones (buffer, target
  ≥ 0.8R, size within the cap) and are `false` when no tradeable zone exists.
- `sources._interval_seconds("5m")` → 300 (also `m5`, `1h`, `h1`, `1d`).
- Tests: **69** (+5 from 64). New: forming-candle merge/hot-load/drop, the
  interval-honouring guard, no session-less bars in the real CSV, sizing
  floor → no-trade, `Broker.open` refusing an over-risk stop, and no
  announcement for a zone the account cannot size.
- **Known doc errata** (the numbers did not reproduce; the direction did):
  #130's "145 alerts in 311 bars → 20" — a replay of the shipped data gives
  **46 alerts over 1,031 bars** (17 over the last 311). #129's in-progress
  claim was the bug above. Both noted here rather than edited away.
- **Still assumed (unchanged, flagged honestly):** `MKT_SLIP = 0.05` is
  declared but never applied — entry fills pay spread/2 only (the README's
  "spread/2 + 0.05 slippage" overstates the model); daily limits use the UTC
  calendar day, not gold's 22:00 UTC roll; a 0.1 oz position is closed whole
  at T1 because half of 0.05 oz cannot be traded.

## 2026-12-08 · PR #130 — Telegram alerts from the trade guide (stalk → entry → target/stop)

The guide's zones now drive a **state machine** that messages you on
Telegram and shows the same feed on the `/guide` page.

**Setup** (server, once): put in `/root/scalper-app/.env` (gitignored)
`TELEGRAM_BOT_TOKEN=…`, `TELEGRAM_CHAT_ID=…`, `TELEGRAM_TIMEZONE=Asia/Kuala_Lumpur`,
then `bash scripts/restart_engine.sh`. Test: `python3 -m gold_bot.notify --test`
or the **send test** button on the guide page. Not configured = silent no-op.

**Messages** (your format, HTML, timestamps in your timezone):
- 👀 **STALK** — a new armed zone within 4 ATR of price: entry zone, SL,
  TP1/TP2/TP3 with R, last 5m close, order type (*Buy Limit on pullback* /
  *Sell on trigger*), ATR, EMA(20) stretch, mode, why, and **Missing:** what
  still has to happen (price X above the zone — do not chase; close is
  +1.7×ATR from EMA(20) — stretched; no-fly; the trigger candle). Silent
  notification.
- 🚨 **ENTRY TRIGGERED** — price traded into the zone and the 5m bar closed
  back in the trade direction *at* the zone (not half an ATR through it —
  that is chasing). Includes size and $ at risk. Loud.
- 🎯 **TARGET HIT** — TP1 (take half, stop to breakeven), TP2 (trail), TP3
  (flat). 🛑 **STOPPED** — stop traded through.
- ❌ **INVALID** — armed zone closed through its stop side / LVN burned.
  ⚪ **CANCELLED** — zone left the guide (mode changed, new day). 🔁 **MODE**.

**Rules that keep it from spamming** (learned from a dry run on the real
data: the naive version produced 145 alerts in 311 bars, the final one 20):
- A zone's identity is its *level* (prev VAH 3800.5), not its ATR-wobbling
  edges — so it is not cancelled and re-announced every bar.
- A level that was stopped out or invalidated is **burned for the rest of
  the session** — one shot per level per session; the second attempt is
  your discretion.
- Before the RTH open the mode is always *pre-market* (location is not a
  mode), so MODE no longer flaps as price crosses a level overnight.
- A live trade keeps the stop/targets it was triggered with (they do not
  drift with ATR afterwards). Alerts fire on **new** bars only, never on
  the start-up replay, and state persists in `data/alerts_state.json`
  (gitignored) so a restart does not re-announce.

**Guide additions**: EMA(20) + stretch in ATRs in the header; per zone
TP3, order type, **Missing:** list and a *trigger conditions met* badge;
fade zones now target the developing POC / VWAP / value edge first when
nearer (TP1 at 1–2R instead of a 10R prev-POC fantasy).

Endpoints: `GET /api/alerts`, `POST /api/telegram/test`; `/health` carries
`telegram`. 61 tests (+7).

## 2026-12-08 · PR #129 — Data refresh is hands-off too (and the bot hot-loads it)

The last manual step is gone: autosync now pulls fresh bars every cycle
and the **running bot appends them live** — no restart, the $200 ledger
and the W/L record keep going. (The naive version — refresh then restart —
would have reset the ledger every 15 minutes; that is why the engine now
watches the CSV instead.)

- `scripts/refresh_data.sh` (step 0 of autosync, `DATA_REFRESH=0` or
  `GOLD_FEED=off` disables): fetches `GOLD_FEED` (yahoo default, or stooq)
  and **merges** into `GOLD_BOT_CSV` (default `data/GOLD_M5.csv`).
- `sources.merge_into()` / `python3 -m gold_bot.sources --merge-into CSV`:
  appends only bars newer than the file's last bar, keeps existing rows
  verbatim, skips in-progress bars, writes atomically (tmp + rename).
  **Refuses** a feed that does not look like the same instrument: median
  close differs > 0.3 % on ≥ 5 overlapping bars, or no overlap with a hole
  > 4 days / a > 1 % jump across it. A wrong symbol (COMEX futures vs spot)
  can therefore never splice a price step into your data — it is logged,
  nothing is written, the bot keeps running on what it has.
- Server: a watcher checks the CSV mtime every 30 s; `Desk.reload_bars()`
  extends the bar list in place when the file is a pure append (first /
  middle / last bar unchanged), logs `DATA +n new bar(s)` in the bot log,
  and with autorun steps through the new bars immediately. A rewritten
  history is refused with a warning in `/health` → `data.warning`
  (restart to load it). `/health` and `/api/state` carry `data`
  (reloads, added, last_reload, warning).
- autosync: CSV changes no longer trigger an engine restart (only code
  does); new bars are committed and pushed like any local change, so the
  repo is the data journal.
- `install_autosync.sh` bakes the feed knobs into the cron line
  (`GOLD_FEED`, `GOLD_FEED_SYMBOL`, `GOLD_FEED_INTERVAL`, `GOLD_BOT_CSV`,
  `DATA_REFRESH`, `ENSURE_ENGINE`).
- Tests: 54 (+7) — merge create/append/no-op, instrument refusal, gap
  refusal, verbatim rows, CLI, hot-load keeps the ledger, rewritten history
  refused. Verified live: 12 appended bars picked up in < 30 s, balance
  carried over.

**One thing to check on the server after the first cycle:** `out/autosync.log`
will either say `refresh: merged N new bar(s)` — done — or
`refresh: FAILED … REFUSED: feed differs … by X%`. The second means the
bundled CSV is not the same instrument as Yahoo `GC=F` (COMEX futures trade
a little above spot). Then choose: `GOLD_FEED_SYMBOL=XAUUSD=X` (spot, but
Yahoo gives **no volume** for it, which starves the volume-based setups), or
start a clean futures file: `GOLD_BOT_CSV=data/GOLD_M5_GC.csv` + re-run
`install_autosync.sh` + `restart_engine.sh` (the bot then has 5 days of
history from the first fetch and grows from there).

## 2026-12-08 · PR #128 — Trade guide tab: where to buy / sell, for manual trading

New page **`/guide`** (link "📐 Trade guide ↗" in the bot's top bar, opens
in its own tab) and API **`/api/guide`**, backed by `gold_bot/guide.py`.
It is a *guide*: concrete price ranges with trigger, stop, two targets, R
multiple, size for the account and the reasons — the human clicks.

**Phase 1 — features** (on top of `levels.py`, which already had POC /
VAH / VAL / HVN / LVN per RTH and overnight session, so nothing is
recomputed twice):
- prev RTH (09:30–16:00 ET) `POC / VAH / VAL / high / low / HVNs`,
  two-days-ago value, developing-session value, session VWAP, ATR, spread.
- `va_regime`: bullish / bearish value migration, or **balance** when the
  two value areas overlap > 50 % ("mixed" otherwise).

**Phase 2 — gates, not blind orders:**
- **No-fly zone**: within 0.25 ATR of prev POC or developing POC → no
  breakout / trend entries; shown as a red banner and a failed checklist item.
- **Open-location gate**: RTH open *inside* prior value → mode
  *mean-reversion*, only fade zones at prev VAH (sell) / prev VAL (buy) on a
  rejection candle, first target the POC. Open *outside* → *wait* through
  the first 30 min; *held* → *trend-long/short* with acceptance-retest
  zones; *failed* back inside → fade toward POC.
- **`trend-failed`** (expert addition): a gap that held the first 30 min
  but has since come back inside/through prior value is over — the guide
  flips to rotation instead of telling you to short into a 55-point rally
  (that exact case was in the Dec 4 data).
- **Targets**: untouched prev POC first (tracked per session), else the
  opposite value edge / prior high-low; a level counts only if it pays
  ≥ 0.8R, otherwise 1.5R / 2.5R.
- **Stops**: beyond the nearest HVN below/above the zone (within 1.5 ATR),
  else beyond the zone, + 0.5 ATR buffer — and **never closer than 1 ATR to
  the entry** (ATR is the floor). Size = risk % × balance ÷ stop, max 2 oz,
  rounded down.

**Phase 3 — LVNs:** prior RTH range cut into 25 equal bins; a *run* of
bins under 30 % of the mean, flanked by heavier bins, is a zone (a wide
thin shelf is one node, not nothing). Each zone carries today's
`test_count`; bullish regime + LVN below price → "LVN dip-buy, first test
— take it"; 3 tests = burned. Mirror for bearish.

Page: mode headline, regime / open / POC pills, reasons, zones nearest
first (invalid ones dimmed with the reason), level ladder with distance
from price, LVN table, a pre-click checklist, and a "how to read this"
box. Refreshes every 5 s off the bot's current bar.

Tests: 47 (+9) — regime rules, LVN run detection, every open-location
branch, trend-failed, no-fly, stop/size invariants, real-data sanity.

## 2026-12-08 · PR #127 — autosync verified end-to-end; three real bugs fixed

Built a throwaway origin + server clone and ran the script through ten
scenarios (clean, incoming docs, incoming bot file, local + incoming,
true conflict, engine killed, origin unreachable, detached HEAD, lock
contention, parallel cycles). Three bugs were real and would have broken
hands-off operation:

1. **The engine inherited the lock.** `restart_engine.sh` launched the bot
   from inside autosync, so the bot held lock fd 9 for its whole life and
   **every later cycle skipped with "another sync holds the lock"** — after
   the first restart-on-sync the server silently stopped syncing. Fixed:
   the bot is launched with fd 9 closed (`9>&-`) on both sides.
2. **Merge before commit = permanent wedge.** Any uncommitted local change
   to a file an incoming commit also touched (e.g. `data/GOLD_M5.csv`) made
   `git merge` refuse, logged as CONFLICT, exit 1 — forever, every 15 min.
   Fixed: local work is committed *first*.
3. **A true content conflict also wedged forever.** Now: local commits are
   saved on `autosync-conflict-<timestamp>`, the checkout is reset to
   origin, loud log line. The server keeps following GitHub; nothing is lost.

Also: autosync now **ensures the engine is up** every cycle (probes
`/health`, starts it if not; `ENSURE_ENGINE=0` disables) — a crash or a
reboot without the `@reboot` line no longer leaves the bot down; detached
HEAD is refused with a clear message instead of pushing a branch named
`HEAD`; a stale `MERGE_HEAD` from a crashed cycle is cleaned up; the engine
check runs even when origin is unreachable.

Engine: `load_bars` skips malformed CSV rows (and says so) instead of
crashing — one stray line must not take the bot down. 38 tests.

## 2026-12-08 · PR #126 — Checkout folder renamed (`scalper` → `scalper-app`): nothing assumes the name

- The scripts already resolve the repo from their own location, so the
  folder name never mattered to them. What *did* assume it: the README's
  `cd scalper` (now "cd into your checkout, whatever it is called").
- `install_autosync.sh` warns about leftover cron lines that run
  `autosync.sh` / `restart_engine.sh` from a *different* path (a stale
  entry from before the rename would otherwise keep running the old copy).
- Autosync lock file is now per checkout, so two folders never share one.
- **On the server after the rename:** `cd scalper-app && git pull && bash
  scripts/install_autosync.sh` — then remove any old-path line it warns about.

## 2026-12-08 · PR #125 — Wrong assumptions fixed, hands-off server, this changelog

Found by running the full backtest on `data/GOLD_M5.csv` and reading the
trade list line by line.

### Bot (behaviour changes — the W/L record moves)

- **Partial bars are dropped on load.** The CSV ended with a
  `2026-12-07 20:21:11` row: a live snapshot of the candle still forming.
  The bot treated it as a closed bar and signalled on it. `load_bars` now
  drops rows with odd seconds and a trailing bar that arrives sooner than
  the dataset's dominant spacing (interval-agnostic: m1/m5/m15/h1 all fine).
- **Reopen guard.** The bot opened a long on `2026-12-06 23:10`, the very
  first bar after the weekend gap — a gap-up close over VAH is not
  "acceptance", it is noise, and rvol/ATR are polluted by the hole. No
  entries for `GAP_COOLDOWN = 3` bars after any gap > 30 min (daily break
  22:00–23:00 UTC, weekend). Shown as *"market just reopened"* in the
  blocked reason.
- **Breakeven stops are labelled `breakeven`, not `stop`.** Five trades read
  `stop` with a *positive* P&L — runner stopped at entry after T1 was
  banked. Same win/lose accounting (a WIN, because T1 paid), honest label.
- **Position size now rounds DOWN to 0.1 oz.** `round()` turned 0.67 oz
  into 0.7 and 0.15 into 0.2 — real risk up to ~1.3% against a planned 1%.
  Now floored; the floor at 0.1 oz remains. Consequence on the bundled
  data: +$7.74 becomes **+$2.53** (17 trades, 9W/8L, PF 1.18, max DD 2.7%).
  The old number was flattered by oversizing.
- **Manual trades count towards the 10/day cap** (only auto entries did).

### Server

- `GET /health` — `{ok, build, bars, idx, trades, backtesting, last_bar}`;
  the restart script probes this instead of the heavy `/api/state`.
- `GET /changelog` (alias `/api/changelog`) serves this file.
- **Autorun** (default on; `--no-autorun` to disable): the server runs the
  full backtest by itself right after start-up, so a restarted bot shows
  the complete record within seconds — nobody has to press ⚡.
- Dashboard footer shows the running git commit + date and a *what's new*
  link.

### Ops (hands-off)

- `scripts/install_autosync.sh` — idempotent crontab installer:
  `*/15 * * * *` autosync + `@reboot` engine restart. `--status`,
  `--uninstall`. Before this, nothing actually scheduled the loop the
  README described.
- `scripts/restart_engine.sh` — matches `python`, `python3`, `python3.12`
  launches (it only matched `python3 -m gold_bot`, so a differently-started
  bot was never stopped and two could run on one port); honours
  `GOLD_BOT_PYTHON` and `GOLD_BOT_AUTORUN`; waits up to 10 s on `/health`.

### Tests

- 37 total (+9): partial-bar drop, reopen guard, breakeven label, floored
  sizing, manual daily cap, `/health`, `/changelog`, autorun completes.

### Assumptions re-checked and *confirmed*

- **Timestamps are UTC.** The data's daily hole is 21:55→23:00 and the
  weekend hole Fri 21:55→Sun 23:10, which is exactly the COMEX/CFD break
  (17:00–18:00 ET = 22:00–23:00 UTC in December). `SOURCE_TZ = UTC` is right
  for this file.
- **Spread 0.30** — the CSV `spread` column is all zeros, so every fill pays
  the 0.30 default. Realistic for ECN gold; change `load_bars` if yours differs.
- **Weekend flat from Fri 20:00 UTC** is a deliberate 2-hour buffer before
  the actual 22:00 close. Kept.

### Still assumed (not changed)

- Daily loss limit / trade cap use the **UTC calendar day**, while gold's
  trading day rolls at 22:00 UTC. The 22:00–24:00 window counts to the
  "wrong" day. Harmless for the limits, flagged for honesty.
- Restart = fresh ledger ($200, 0W/0L) then autorun replays the same CSV, so
  the dashboard is identical after a restart as long as the CSV is the same.
  `data/trades.json` is overwritten by each replay (it is the record of the
  current run, not an append-only journal).

## 2026-12-07 · PR #124 — Autosync restarts the engine when a pull lands bot files

- `scripts/autosync.sh` step 5: after merging incoming commits, if
  `gold_bot/`, `data/*.csv` or `scripts/restart_engine.sh` changed, run
  `scripts/restart_engine.sh`. Docs/config-only syncs leave the bot alone.
  `RESTART_ON_SYNC=0` disables.
- `scripts/restart_engine.sh` added (kill + relaunch on `GOLD_BOT_PORT`,
  logs to `out/engine.log`).

## 2026-12-07 · PR #123 — Single gold scalping bot with one dashboard

- Collapsed the multi-page desk into **one bot, one dashboard**: `$200`
  dummy, 1% risk, auto-scalp ≥ 70% confidence, one position, 2-bar cooldown,
  half off at 1.5R / breakeven / runner at 2.5R, weekend flat, −3% daily
  stop, 10 trades/day, pessimistic fills.
- W/L record per *position* (partials are legs), live stats (win rate, PF,
  expectancy, max DD), `data/trades.json`, CSV export, ⚡ full backtest.

## 2026-12-07 · PR #122 — Docs: autosync section in README

## 2026-12-07 · PR #121 — Volume-first entries, paper desk, playbook, non-MT5 feeds

- The five volume-confirmed setups (`entries.py`): value breakout / LVN
  drive, POC pullback, VWAP reclaim, volume climax reversal, value reversion.
- Session volume profiles (`levels.py`): POC / VAH / VAL / HVN / LVN,
  RTH 09:30–16:00 ET and overnight sessions, bias.
- `sources.py`: Yahoo (`GC=F`) and Stooq (`xauusd`) fetchers normalised to
  `time,open,high,low,close,tick_volume,spread`.
- `scripts/autosync.sh`: fetch → merge → commit → push, locked, every 15 min.

## 2026-12-07 · PR #120 — Fresh start: gold scalping dashboard (read-only)

- Repository reset to a standard-library-only Python 3.11+ project around
  `data/GOLD_M5.csv`. Everything before this (PRs #1–#118: the XM/MT5
  feed, reboot chain, clock evidence, learning reports) belongs to the
  previous incarnation and is not part of this codebase.

## Unreleased — consensus alert lifecycle

- Consensus WAIT states now remain visible in the dashboard but are Telegram-muted by default; `GOLD_CONSENSUS_SEND_WAIT=1` opts in.
- Soft majority/side/1H failures require consecutive closed bars (default 2); hard closed-bar stop breaches remain immediate.
- Increased default per-side cooldown to 5 bars; stale feed pauses alert evaluation without dropping active consensus tracking, while reset/overflow/error paths remain fail-closed.
- Added setup expiry (default 24 closed M5 bars) and configurable `GOLD_CONSENSUS_SOFT_FAILURE_BARS` / `GOLD_CONSENSUS_MAX_SETUP_BARS`.
