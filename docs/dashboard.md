# Browser dashboard — reference, contract and follow-up list

Everything about the read-only web view (`python3 -m gold_bot --web`): how it is
wired, what `/api/state` returns, which rules colour the screen, how the chart
refreshes without losing zoom, what is verified and what is not, and what to do
next. The terminal view (`python3 -m gold_bot`) is unchanged and shares the same
snapshot.

**Status:** the dashboard shipped 2026-12-24 in PR #247; the Wine-discovery,
server-setup and local-chart follow-ups were applied on 2026-12-24, including
the follow-up that stops `scripts/check_wine_mt5.sh` from selecting a venv
launcher template (`Lib\venv\scripts\nt\python.exe`) over the real Python.
`pytest -q` → 113 passed. Not verified in this environment: a real browser and
a real MT5 terminal (details in [Verification](#verification)). The vendored
chart is checked over HTTP, but its browser rendering still needs a server-side
smoke test.

---

## 1. Read-only guarantee

The guide reads MT5 and draws. It has no path that can place, modify or close an
order — in the terminal view or the browser view.

| Layer | Guarantee |
|---|---|
| `gold_bot/mt5_feed.py` | Only `initialize`, `symbol_select`, `symbol_info`, `symbol_info_tick`, `copy_rates_from_pos`, `shutdown` |
| `gold_bot/web.py` | `GET` only: `/`, `/index.html`, the fixed `/static/lightweight-charts.standalone.production.js` asset, `/api/state`, `/health`, `/favicon.ico`. No `do_POST`/`do_PUT`/`do_DELETE` |
| Payload | Prices, levels, labels and counters — no credentials (`MT5_PASSWORD` is never rendered); asserted by `test_state_never_exposes_credentials` |
| Tests | `test_web_layer_contains_no_order_functions` greps `gold_bot/**/*.py` and `templates/*.html` for `order_send`, `order_check`, `order_modify`, `positions_close`, `trade_request` |

Spread, session, news and tick-age are **timing labels**. They change the colour
of the banner and nothing else: the D1 bias gate, the H1 three-check filter, the
entry ladder, the HOLD % state machine and every closed-bar (`start_pos=1`) read
are exactly as before this PR.

---

## 2. Run it

### Local or development use

```bash
pip install -r requirements.txt          # pandas, numpy (no new Python dependencies)
python3 -m gold_bot --web                # http://127.0.0.1:8080/
python3 -m gold_bot --web --port 8090    # override
python3 -m gold_bot                      # terminal view, same data
```

The default bind is loopback. If you use SSH instead of the server's LAN address,
forward the port and open the corresponding loopback URL:
`ssh -L 8080:127.0.0.1:8080 <user>@<server>`.

### Actual MT5 server: Wine + systemd

This guide's server is configured as follows; these are the values to use on that
host rather than the generic localhost example above:

| Item | Server configuration |
|---|---|
| Wine prefix | `WINEPREFIX=/root/.mt5` |
| Startup wrapper | `start-guide.sh` |
| systemd unit | `gold-guide.service` |
| `.env` web bind | `GOLD_WEB_HOST=192.168.0.148` and `GOLD_WEB_PORT=8081` |
| Dashboard URL | `http://192.168.0.148:8081/` |

The service starts the guide through `start-guide.sh` under Wine. Use the
existing wrapper and unit rather than starting a duplicate server process. The
unit's `WorkingDirectory` and `ExecStart` are authoritative; inspect them with
`sudo systemctl cat gold-guide.service` if you need to confirm the checkout or
wrapper path. The `.env` file belongs to that working directory and is git-ignored.
Its web settings are:

```dotenv
GOLD_WEB_HOST=192.168.0.148
GOLD_WEB_PORT=8081
```

On the MT5 server, with MT5 open and logged in in the same Wine session, run the
read-only interpreter check and inspect/manage the service:

```bash
# Search the whole prefix for the Windows Python used by the guide, skipping
# venv launcher stubs (Lib\venv\scripts\nt\python.exe and Scripts\python.exe
# with no pyvenv.cfg) so the real install is selected.
WINEPREFIX=/root/.mt5 bash scripts/check_wine_mt5.sh

sudo systemctl status gold-guide.service
sudo journalctl -u gold-guide.service -n 100 --no-pager
sudo systemctl restart gold-guide.service   # after Python changes or a git pull
```

To debug the existing wrapper in the foreground, run `bash start-guide.sh` from
the directory containing that server-side wrapper. Do not commit `.env`, MT5
credentials, or a copy of the Wine prefix. The supplied address is a LAN bind,
not `0.0.0.0`; the dashboard has no authentication, so keep it on a trusted LAN
or VPN (or use an authenticated reverse proxy/SSH tunnel) and do not expose it to
the internet.

The HTML template is re-read when its mtime changes. Python changes and the JSON
builder require a service restart; the vendored static asset is read from disk
for each request.

Dependencies: the Python runtime dependencies are unchanged. The server uses the
standard library (`ThreadingHTTPServer`) and inline CSS. Lightweight Charts
**4.2.3** is vendored at `gold_bot/static/lightweight-charts.standalone.production.js`
and served same-origin at `/static/lightweight-charts.standalone.production.js`;
its Apache-2.0 license is beside the file. There is **no CDN script or other
external browser asset**. The canvas renderer remains only as a fallback if the
local library cannot initialize.

---

## 3. Architecture

```
MT5 terminal (already logged in)
        │  read-only calls
        ▼
gold_bot/mt5_feed.py ──► gold_bot/dashboard.py  build_snapshot()  ──►  Snapshot (frozen)
                                   │  (one reader thread: mon.poll_once(), every GOLD_POLL_SECONDS)
                                   ▼
                         gold_bot/signals.py  evaluate()  → Guide (bias, signal, plan, HOLD %, events, frame)
                                   │
                                   ▼
        request thread ──► gold_bot/web.py  GET /api/state
                                   │
                                   ├── gold_bot/timing.py       session + entry window
                                   ├── gold_bot/news_windows.py red/amber windows from the local list
                                   └── gold_bot/web_state.py    build_state(snapshot, cfg, news) → JSON
                                   ▼
                         gold_bot/templates/index.html  (fetch every 2-5s, repaint in place)
```

Why it is shaped like this: MT5 is never touched from two threads (the reader
thread owns the connection; request threads only read the last immutable
`Snapshot`), and the JSON layer holds every display decision so the page stays
throwaway HTML/CSS/JS with no build step.

| File | Role |
|---|---|
| `gold_bot/web.py` | HTTP routes, headers, template cache, background reader thread |
| `gold_bot/web_state.py` | `build_state()` — the whole `/api/state` document, plus colour/tone choices for prices and markers |
| `gold_bot/timing.py` | `session_info()`, `is_market_open()`, `entry_window()` (READY/WAIT/AVOID) |
| `gold_bot/news_windows.py` | `NewsSchedule` (JSON file or env list), severity, mtime cache |
| `gold_bot/templates/index.html` | Header, hero, chart, three cards, footer; inline CSS; vendored Lightweight Charts + canvas fallback |
| `gold_bot/static/lightweight-charts.standalone.production.js` | Local Lightweight Charts 4.2.3 browser asset; no network fetch |
| `gold_bot/static/lightweight-charts.LICENSE` | Apache-2.0 license for the vendored chart library |
| `gold_bot/config.py` | Every new knob (spread limit, entry window, chart bars, news windows) |
| `gold_bot/signals.py` | Unchanged rules; `Event.side`, `Guide.events`, `Guide.frame` added for display only |
| `gold_bot/dashboard.py` | `Snapshot.chart_frame` / `Snapshot.chart_live` (closed + forming bars on `GOLD_CHART_TF`, chart only) |
| `tests/test_web_dashboard.py` | 42 tests: payload, traffic light, sessions, news, HTTP, read-only greps |

---

## 4. `/api/state` contract

`GET /api/state` → `application/json`, `Cache-Control: no-store`. Every number is
finite (NaN/inf are dropped, asserted with `json.dumps(..., allow_nan=False)`).
Times are ISO-8601 UTC plus MYT strings; the page formats the rest.

### Top level

| Key | Type | Notes |
|---|---|---|
| `ok` | bool | `false` when MT5 is unreachable; the page shows a red banner and blanks the values |
| `error` | string \| null | Feed error text (also mirrored in `footer.error`) |
| `symbol` | string | `GOLD_MT5_SYMBOL` |
| `generated` | `{utc, myt, epoch}` | When the snapshot was read; `epoch` anchors the locally ticking clock |
| `price` | `{mid, bid, ask, digits, point, text, bid_text, ask_text}` | `text` is pre-formatted for display |
| `spread` | `{points, usd, limit_points, limit_usd, over_limit, tone, text, limit_text}` | `tone` = `red` over the limit, `amber` above 80 % of it, else `slate` |
| `feed` | `{tick_age_sec, stale_after_sec, state, label, text}` | `state` = `live` / `stale` / `down`; drives the `LIVE`/`STALE` dot |
| `clock` | `{now_utc, now_myt, now_myt_time, now_epoch, next_h1_close_utc, next_h1_close_myt, seconds_to_close, seconds_since_close, countdown, candle_progress, refresh_seconds}` | `refresh_seconds` is clamped to 2–5 |
| `session` | `{name, open, detail}` | See [sessions](#52-sessions) |
| `news` | `{state, label, detail, lock, minutes_to, event, source, count, error, upcoming[]}` | `state` = `none` / `amber` / `red`; `lock` is `state == "red"` |
| `window` | `{key, title, tone, detail, reasons[]}` | `key` = `READY` / `WAIT` / `AVOID`; `reasons` explains an AVOID |
| `action` | `{position, text, tone}` | The "What To Do Now" line |
| `style_line` | string | `Style: Short-term Swing (H1 signal / D1 bias) · Typical hold: Hours to 3 days · Check: Only at H1 close` |
| `macro` | `{bias, bias_tone, signal, signal_tone, status, metrics[], band}` | Card A |
| `plan` | object | Card B — see below |
| `london_range` | object | Pre-London / Asian range card — see below |
| `chart` | object | Chart payload — see below |
| `micro` | `{rows[], warning}` | Card C; `warning` is `micro_trend_warning(...)` or `null` |
| `footer` | `{status, note, lines[], disclaimer, updated_myt, error}` | `note` is the "older setup ignored" part, split out of `status` |

### `plan`

`active`, `side` (`LONG`/`SHORT`/`FLAT`), `hold_pct`, `tp_stage`, `entry`,
`levels[]` (E1, E2, E3, Invalidation — each `{label, share, price, text, distance,
note, tone}`), `tps[]` (`{label, price, text, distance, hit, keep_after, detail,
tone}`), `stop` (the invalidation row), `exit` (`{detail, kind, time_myt}` or
`null`), `hold_steps[]` (`{label, value, state}` with `state` = `passed` /
`current` / `todo` over 100 → 75 → 56 → 42 → 0), `empty_text`, `opened_at_myt`,
`tracked`.

`distance` is signed: `level − live mid`, so a TP above price is positive and a
long stop is negative. When the guide is FLAT, `levels` and `tps` are empty and
the page shows `No active plan — wait for H1 close`.

### `chart`

| Key | Contents |
|---|---|
| `candles[]` | Last `GOLD_CHART_BARS` **closed** bars (`start_pos=1`) on `GOLD_CHART_TF`, oldest first, `time` = UTC epoch seconds |
| `overlays` | `baseline`, `upper`, `lower` as `{time, value}` aligned to candle times. Always the **H1** signal band; when `GOLD_CHART_TF` is faster than H1 the values are step-forward-filled from the most recent closed H1 bar, so the H1 reference lines sit against faster candles |
| `live` | The forming candle on `GOLD_CHART_TF` (`start_pos=0`) when it is newer than the last closed bar, else `null` |
| `markers[]` | `{time, position, color, shape, text}`, ascending by time, from **closed-bar** replay events (H1 signal events, snapped to the covering chart candle) |
| `price_lines[]` | `{id, price, title, color, lineStyle, lineWidth, dim}` — `e1`, `e2`, `e3`, `sl`, `tp1`–`tp3`; empty when FLAT. When the Asian box is locked, `lon_high` / `lon_low` (dashed, dim) are appended |
| `count`, `last_closed_myt`, `live_myt`, `digits`, `note` | Display helpers; `note` is shown when there are no candles |
| `tf` | The timeframe actually drawn (`GOLD_CHART_TF`), e.g. `H1`, `M5`, `M1`; the page heading reads it |
| `span` | Wall-clock history the drawn candles cover, e.g. `4d 23h` or `9h 55m`, or `null` with fewer than two candles. `GOLD_CHART_BARS` counts candles, so a faster timeframe shows less history for the same setting — the heading shows it (`… · last 9h 55m`) |

`GOLD_CHART_TF` changes **the displayed candles only**. The signal still reads
closed H1 bars (`start_pos=1`), the D1 bias gate is untouched, and every other
`/api/state` section is byte-identical for any chart timeframe. With the default
`H1` the snapshot reuses the H1 frame already read for the signal, so a default
poll costs no extra MT5 round-trip.

### `london_range`

Read-only Pre-London / Asian range block, computed in
`web_state.build_london_range()` from the closed `GOLD_LONDON_BREAK_TF` bars
(`start_pos=1`) pulled for the current UTC trading day. It never touches the
H1/D1 signal math and contains no order path.

| Key | Type | Notes |
|---|---|---|
| `enabled` | bool | `GOLD_LONDON_RANGE_ENABLED` |
| `date_utc` | string | ISO date of the UTC trading day, e.g. `2026-12-25` |
| `window_utc`, `window_myt` | string | `00:00-07:00` and `08:00-15:00 MYT` (from the config) |
| `status` | string | `FORMING` → `LOCKED_WAITING` → `BREAK_UP` / `BREAK_DOWN`; `UNAVAILABLE` when disabled, feed stale/dead, or no bars |
| `range_high`, `range_low` | number \\| null | Box extremes rounded to symbol digits |
| `range_size` | number \\| null | `range_high − range_low` |
| `break_bar_epoch` | int \\| null | Epoch of the first closed break-TF bar that closed outside the box |
| `buy_ref` / `sell_ref` | object \\| null | `{entry_trigger, sl_ref, be_level, tp1, tp2, tp3, aligns_with_d1}` — SL is one `GOLD_LONDON_SL_BUFFER_PRICE` beyond the edge, BE equals the entry price, TPs are `GOLD_LONDON_TP_MULTIPLES` × range size |
| `runner_state` | string | `NONE` / `TP1_HIT` / `TP3_HIT` / `HOLD_PAST_TP3` from closed extremes after the break bar plus the live mid |
| `note` | string | Human-readable reason for the status |

The box is built from bars opened inside the window; a break needs the first
**closed** bar opened at/after the window end whose close sits outside the box
(a wick alone never breaks it). `alerts.items[]` carries the matching
`lon_*` keys (see [browser alarms](#9-browser-alarms-display-and-sound-only)).

---

## 5. The rules behind the colours

### 5.1 Entry window (traffic light)

`gold_bot/timing.py::entry_window()` — precedence is **AVOID → READY → WAIT**,
and AVOID reasons accumulate:

| State | Colour | Condition |
|---|---|---|
| `AVOID` | red | any of: market closed · spread > `GOLD_MAX_SPREAD_POINTS` · tick age > `GOLD_STALE_FEED_SECONDS` · red news window · no live data at all |
| `READY TO CHECK` | green | `seconds_since_close <= GOLD_ENTRY_WINDOW_SECONDS` (default 120) |
| `WAIT (mid-candle)` | amber | everything else, with the countdown in the detail line |

### 5.2 Sessions

Fixed UTC approximations (gold sessions are broker- and DST-dependent):

| UTC | Pill |
|---|---|
| 00:00–07:00 | `ASIAN` |
| 07:00–12:00 | `LONDON` |
| 12:00–16:00 | `LONDON-NY OVERLAP` |
| 16:00–22:00 | `NY LATE / ROLLOVER` |
| 22:00–24:00 | `ASIAN` |
| Sat all day · Fri from 21:00 · Sun before 22:00 | `MARKET CLOSED` (also forces AVOID) |

A closed market plus a frozen quote is why weekend sessions read `STALE` / `AVOID`
— that is correct behaviour, not a bug.

### 5.3 News windows

Red lock inside ±`GOLD_NEWS_RED_MINUTES` (15) of an event, amber from
`GOLD_NEWS_AMBER_BEFORE_MINUTES` (60) before down to the red edge. Nothing after
+15 min. Only the **red** state turns the entry window to AVOID.

```
news_windows.json                       GOLD_NEWS_WINDOWS_UTC=2026-12-25T13:30Z,2026-12-26T15:00Z
{ "events": [                           (wins over the file; a bare JSON list of ISO
    {"time_utc": "2026-12-25T13:30:00Z", strings also works)
     "title": "US CPI", "impact": "high"} ] }
```

Times are UTC (a missing offset is read as UTC, `+02:00` is honoured). Every
listed event is treated as a lock, so list only releases that matter for gold.
`news_windows.json` is git-ignored; `news_windows.example.json` is committed. A
malformed file sets `news.error` and adds `News windows ignored — …` to the
footer; it never stops the guide.

### 5.4 Chart markers and price lines

| Event (closed bars only) | Marker |
|---|---|
| `OPEN` long / short | teal `#2dd4bf` `arrowUp` `BUY` below the bar / red `#f87171` `arrowDown` `SELL` above it |
| `TP1`–`TP3` | yellow `#f5c542` circle, side-aware |
| `ALERT` (overheat reversion) | yellow `#f5c542` circle `TRIM` |
| `EXIT` "stop hit" | red `#ef4444` square `SL` |
| `EXIT` break-even / opposite signal | grey `#94a3b8` square `EXIT` |

Price lines when a plan is open: `E1 · 50%` solid blue-white, `E2/E3 · 25 %`
dotted muted, `SL / Invalidation` red dashed, `TP1 · Close 25% (Keep 75%)` green
dashed — dimmed and titled `TP1 [HIT]` once reached. Markers and lines vanish when
the guide is FLAT.

---

## 6. Refresh mechanics (why zoom survives)

The page never reloads. `fetch('/api/state')` runs on a `setTimeout` loop of
`clock.refresh_seconds * 1000` (clamped 2–5 s), pauses when the tab is hidden, and
resumes on visibility. Each poll patches the DOM in place (`setText`/`setHTML` skip
unchanged values, so nothing flickers).

Chart rules:

1. **First data** → `setData` + `fitContent()`.
2. **Same closed bars** (the usual case) → `series.update(liveCandle)` only.
   Price lines are updated with `applyOptions` on the existing handles (added or
   removed only when the plan changes), markers only when their JSON changes.
3. **A bar closed / the window slid** → save `timeScale().getVisibleLogicalRange()`,
   `setData(...)`, restore the range. The user's pan and zoom stay put.
4. **Local chart cannot initialize** → `CH.mode = 'canvas'`; a small canvas renderer
   draws candles, band, price lines and markers (no zoom to lose) and redraws on
   resize. The page never falls back to a CDN.

The MYT clock and the countdown tick locally every second from `generated.epoch`
and `clock.seconds_to_close`, so the display is smooth without extra requests.

---

## 7. Configuration

| Variable | Default | Effect |
|---|---|---|
| `GOLD_WEB_HOST` / `GOLD_WEB_PORT` | `127.0.0.1` / `8080` | Bind address |
| `GOLD_POLL_SECONDS` | `5` | MT5 read interval; the page clamps its own refresh to 2–5 s |
| `GOLD_STALE_FEED_SECONDS` | `60` | Tick age that turns the dot red and the window to AVOID |
| `GOLD_MAX_SPREAD_POINTS` | `60` | Spread badge red / AVOID above this; amber above 80 % |
| `GOLD_ENTRY_WINDOW_SECONDS` | `120` | How long `READY TO CHECK` lasts after an H1 close |
| `GOLD_CHART_BARS` | `120` | Closed candles drawn (40–500) |
| `GOLD_CHART_TF` | `H1` | Chart candle timeframe: `D1`, `H1`, `M15`, `M5`, `M1`. Display only — the H1 signal engine and D1 bias never change. `M5` is a good scalping chart; `M1` is the fastest |
| `GOLD_CHART_BARS` + `GOLD_CHART_TF` together | `120` × `H1` = 5 days | The bar count is in candles, so the visible history shrinks as the timeframe gets faster: 120 `H1` = 5 days, 120 `M15` = 30 hours, 120 `M5` = 10 hours, 120 `M1` = 2 hours. Raise `GOLD_CHART_BARS` (max 500) if you want more on an `M5`/`M1` chart. The heading always shows the span actually drawn |
| `GOLD_NEWS_WINDOWS_PATH` | `news_windows.json` | Local news list |
| `GOLD_NEWS_WINDOWS_UTC` | *(empty)* | Comma-separated ISO list; wins over the file |
| `GOLD_NEWS_RED_MINUTES` | `15` | Half-width of the red lock |
| `GOLD_NEWS_AMBER_BEFORE_MINUTES` | `60` | Start of the amber warning (must be ≥ red) |

Indicator parameters (`GOLD_SMA_LEN`, `GOLD_BAND_MULT`, `GOLD_TP_ATR_MULTS`, …)
are unchanged and documented in `.env.example`; two new validations were added
(`entry_window_seconds` 1–1800, `chart_bars` 40–500, `chart_tf` one of
D1/H1/M15/M5/M1, amber ≥ red).

---

## 8. Verification

| Check | Status |
|---|---|
| `pytest -q` | **113 passed** (105 before the Wine-discovery follow-up) |
| `check_wine_mt5.sh` Python discovery (real install vs venv launchers, deep nesting, defaults/errors) | unit tests against a temporary fake Wine prefix and fake `wine` executable (`tests/test_check_wine_mt5.py`); real Wine/MT5 still **not verified here** |
| `/api/state` schema, tones, FLAT/active plan, markers, overlays | unit tests, synthetic OHLC |
| Entry window, sessions, market hours, news severity/parsing/cache | unit tests |
| HTTP routes, headers, 404/204, dead-feed and warm-up payloads | unit tests against a real `ThreadingHTTPServer` |
| Read-only greps (package + template), no credentials, no `meta refresh` | unit tests |
| Vendored chart file, same-origin route, and CDN-free CSP | verified by the dashboard HTTP/template tests |
| Real server boot without MT5 (`python -m gold_bot --web`) | verified: page 200, `/api/state` `ok:false`, banner renders |
| Page behaviour in a DOM (jsdom + synthetic `/api/state`) | verified out-of-band: every section fills, canvas fallback draws, no JS errors; **not** in CI |
| Lightweight Charts path in a real browser | **not verified** (no browser in the build sandbox); re-check after deploying the local asset |
| Real MT5 under Wine | **not verified here** (needs the server) |

### How the out-of-band DOM check was done (re-run when touching the JS)

A throwaway harness (kept outside the repo) served the real `make_handler` with a
synthetic snapshot, then jsdom loaded `/` with a `fetch` shim and a canvas stub:

```bash
# 1. synthetic server (any feed shape you like)       2. jsdom check
PREVIEW_PORT=8099 python /tmp/preview_server.py       BASE=http://127.0.0.1:8099 node /tmp/domcheck.js
```

It asserted: price/spread/hero/action/band/HOLD/plan rows/micro/footer all filled,
7 plan rows for an open plan, 0 rows and the empty state when FLAT, legend count,
`hidden` states, no page errors, and identical values after a second poll.

---

## 9. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Red banner `MT5 NOT CONNECTED — …` | Terminal closed/logged out, `MetaTrader5` missing, or `GOLD_MT5_SYMBOL` not in Market Watch | Read `last_error` from `/health`; the message names the fault |
| Dot shows `NO DATA`, price `—` | No snapshot yet (first read still running) | Wait one poll; check `/health` |
| Dot `STALE`, window `AVOID (market closed)` | Weekend/holiday session | Expected — the guide refuses to act on a frozen quote |
| `AVOID (high spread 51 pts)` | Spread above the limit | Raise `GOLD_MAX_SPREAD_POINTS` only if that spread is normal for your account |
| Chart empty, note "Waiting for closed H1 bars" | Warm-up: not enough history for the indicators, or MT5 returned no bars | Pull more history in MT5; the note names `start_pos=1` |
| Candles but no band/plan lines | FLAT guide (by design), or the local chart library failed to initialize (canvas fallback) | Check that `/static/lightweight-charts.standalone.production.js` returns 200 and inspect the console |
| `NEWS LOCK` never appears | File missing, wrong path, or timestamps in the past | Footer shows the source/count, or `News windows ignored — <reason>` |
| Bar times look shifted | `MT5_SERVER_UTC_OFFSET_HOURS` wrong | Fix it in `.env`; MYT display is always UTC+8 |
| Port already in use | Another instance | `--port 8090` |

---

## 10. Follow-up list

Ordered by value; each item says where to start. Nothing here changes the signal
rules, and nothing here may add an order path.

> ⏰ **Market-open reminder:** while the market is open, the dashboard footer
> and the terminal screen show a reminder to run through this list (and the
> `Pending` section at the top of `CHANGELOG.md`) before merging. Work the
> items, delete the CHANGELOG pending section, then merge.

1. **Verify the vendored chart in a real browser.** Lightweight Charts 4.2.3 is
   now vendored locally and served same-origin; there is no CDN fallback. The
   remaining browser check is to confirm markers, price-line `applyOptions` and
   the range save/restore behavior in `templates/index.html`
   (`initChart`/`renderChart`) on the LAN deployment.
2. **Commit the DOM smoke test.** The jsdom harness proved the page works but
   lives in `/tmp`. Move it to `scripts/domcheck.mjs` plus a tiny synthetic
   snapshot fixture, and add an optional CI job (`npm i jsdom`) — or a Playwright
   job once browsers can be downloaded in CI. Guard: the fixture must be clearly
   synthetic and must never be reachable from the app.
3. **DST-aware sessions.** `timing.py` uses fixed UTC hours, so the London and
   New York blocks are one hour out for part of the year. Compute the boundaries
   from `zoneinfo` (`Europe/London`, `America/New_York`) and convert to UTC.
4. **Broker market hours.** The Friday-close/Sunday-open approximation ignores
   broker holidays and early closes. Make the weekly window configurable
   (`GOLD_MARKET_CLOSE_UTC`, `GOLD_MARKET_OPEN_UTC`) and add an optional holiday
   list next to the news file.
5. **Implement `/changelog` (or fix the preamble).** `CHANGELOG.md` says the
   server shows it at `/changelog`; that route no longer exists. A read-only
   plain-text route plus a build/commit stamp in the footer would make the
   "which build is this?" question answerable on the server.
6. **Safe non-local binds.** Today `GOLD_WEB_HOST=0.0.0.0` exposes the dashboard
   with no auth. Refuse a non-loopback bind unless an explicit opt-in is set
   (`GOLD_WEB_ALLOW_PUBLIC=1`) and document the reverse-proxy pattern.
7. **Optional calendar feed.** A maintained JSON list is honest but manual. A
   read-only, cached pull from a public calendar (TTL ≥ 1 h, graceful failure to
   "no windows") would remove the upkeep — same red/amber semantics, still no
   trading.
8. **Accessibility pass.** Add `aria-live="polite"` to the price/entry-window
   region, check the red/green pairs with a colour-blind simulator, honour
   `prefers-reduced-motion` for the pulsing dot, and verify focus rings.
9. **Phone polish.** Sticky price line while scrolling, ≥44 px tap targets,
   `env(safe-area-inset-bottom)` padding, and a chart height that adapts to
   landscape.
10. **Longer marker history.** Markers are limited to the chart window (and the
    replay window, `GOLD_H1_BARS`). If you want older `BUY/TP/SL` stamps visible
    without zooming, add a separate marker lookback so the chart window and the
    replay window can differ.

### Open questions

- **Tracked position.** `GOLD_PERSIST_POSITION` currently persists whatever the
  replay says is open. A manual "I took this trade" acknowledge would make the
  HOLD % display match reality, but it introduces user-entered trade state —
  decide whether that belongs in a read-only tool before building it.
- **News severity per event.** All listed events lock equally. Per-event
  `impact` is already parsed and sent to the page; using it to soften low-impact
  events would be a one-line change in `news_windows.NewsSchedule.status()`.

---

## 11. Resuming next session

```bash
# Local tests (no MT5 or Wine required):
python3 -m pytest -q                       # expect 113 passed

# On the MT5 server, after pulling Python/template changes:
WINEPREFIX=/root/.mt5 bash scripts/check_wine_mt5.sh
sudo systemctl restart gold-guide.service
curl -s http://192.168.0.148:8081/api/state | head -c 400
curl -s http://192.168.0.148:8081/health
curl -s http://192.168.0.148:8081/static/lightweight-charts.standalone.production.js | head -c 80
```

Read this file first, then `git log -1 --stat`. If the market is open, also
work the `Pending` section at the top of `CHANGELOG.md` (the footer/terminal
reminder) before merging anything. The pieces to know by heart:
`web_state.build_state()` produces every visible value; `timing.entry_window()`
owns the traffic light; `templates/index.html` `renderChart()` owns the chart
refresh rules; `tests/test_web_dashboard.py` is the contract.

---

## 9. Browser alarms (display and sound only)

The header carries **Mute / Test / Ack / Notify**. Alarms never change a signal,
a plan or an order; they read the replay events that `/api/state` already sends.

**Payload.** `/api/state` gains `alerts.items[]`, each with `event_key`, `kind`,
`level`, `title`, `detail`, and `time_utc` / `time_myt` / `epoch`. Keys are built
from the bar time of the replay event, so every 2–5 s poll returns the same key:

| kind | event | level | key |
|---|---|---|---|
| `sig` | `OPEN` on the closed H1 bar | ACTION (double chime + 4-step placement reminder) | `sig:BUY` or `sig:SELL`, then `:<epoch>` |
| `tp` | `TP1..TP3` reached (a manual partial trim) | ACTION (double chime) | `tp:<epoch>:TP<n>` |
| `hold` | the HOLD % after that trim | INFO | `hold:<epoch>:<n>` |
| `sl` | `EXIT` with `stop hit` only | CRITICAL (repeats until Ack) | `sl:<epoch>` |
| `exit` | `EXIT` flip (`opposite confirmed signal`) or `break-even` | INFO, **silent** (toast and summary only) | `exit:<epoch>` |
| `lon_lock` | the Asian box locked (state-based, all day) | INFO | `lon_lock:<date_utc>` |
| `lon_break` | first closed break-TF bar closes outside the box | ACTION | `lon_break:UP\|DOWN:<break_bar_epoch>` |
| `lon_tp1` | runner reached TP1 (partial + exact-entry BE reminder) | ACTION | `lon_tp1:<direction>:<date_utc>` |
| `lon_tp3` | runner reached TP3 | ACTION | `lon_tp3:<direction>:<date_utc>` |
| `lon_hold` | runner holding past TP3 (`GOLD_LONDON_RUNNER_HOLD_ENABLED`) | INFO | `lon_hold:<direction>:<date_utc>` |

Only events inside `GOLD_ALERT_WINDOW_MINUTES` (default 120) are listed. With no
live feed, `items` is empty. The `lon_*` items describe the state of *today's*
Asian box, so they are **not** aged out by the window: their keys are pure
functions of the date, direction and break bar, and every poll returns
byte-identical items for the page's `localStorage` dedupe.

**Summary pill.** `Unacked: N · Recent 120m: M` sits in the alarm bar. N counts CRITICAL alarms not yet acknowledged; M counts alerts in the window. On a first visit, a CRITICAL already in the window is listed as unacked but raises no sound, and a reload does not restart its loop until the user acknowledges it.

**Dedupe.** The page keeps raised keys in `localStorage` (`gold_guide_alarms_v1`,
the newest 300). A key already stored never re-triggers, across polls, reloads
and tabs. On a browser's first visit, the alerts on screen are marked as seen
silently, so an old setup does not ring on load.

**Sound.** Web Audio, with no audio files. Browsers lock audio until a user
gesture, so the first click or tap arms it, and the status line shows
`sound locked` until then. One sound plays per poll batch, at the highest
level. Mute silences sound (the toasts still appear). Test plays all three
patterns once and ignores Mute.

**Notifications.** Off until the user clicks **Notify**, which requests browser
permission from that click. Each notification uses `tag: event_key` and
`silent: true`, so the page's own sound is not doubled.

**Verified.** `tests/test_web_dashboard.py` covers the keys, the window, the
feed gate, the stop-only SL rule and the page hooks. A headless-Chromium run
against the real page (first visit, dedupe over polls, reload, sig/ACTION,
CRITICAL until Ack, mute, Test, notification tags, silent flip exit) passed 38/38. A second run used the real `evaluate()` on closed bars across one H1 close (a stop hit) and passed 22/22 against a
synthetic fixture served by a local harness, not a live MT5 feed.
