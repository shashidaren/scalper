# Why no Telegram message arrived — checklist

Telegram is **off by default** and every alert has to pass several gates, so
"no message" is the normal state until all of them are true. Work down this
list in order; each step says what to run and what "good" looks like.

Run everything **on the machine that runs the bot**, in the same shell or
service environment, and as the same user. The sandbox / this checkout is not
that machine.

## 1. Is an alert supposed to be possible at all?

```bash
python3 -m gold_bot.selfcheck --no-tests
```

Look for the Telegram lines:

- `telegram credentials` — PASS needs both `TELEGRAM_BOT_TOKEN` and
  `TELEGRAM_CHAT_ID` (environment, or `.env` at the repo root since
  2026-12-10; `.env` values are loaded before the opt-in is read).
- `telegram alerts opted in` — PASS needs `GOLD_LIVE_ALERTS=1`.
- `liquidity telegram alerts opted in` — PASS needs the separate
  `GOLD_LIQUIDITY_ALERTS=1` (liquidity-state pushes stay off even when the
  other alerts are on).
  **Defaults to off even with valid credentials.** Put the flag in the
  server's environment (e.g. the same file `scripts/restart_engine.sh` sources,
  `/etc/gold-scalper/mt5-bridge.env`) and restart the engine.

A WARN here is not a broken install — it means "this box will never send".

### Where to put the flag so it survives restarts

The engine is restarted by cron — `scripts/autosync.sh` every 15 minutes
whenever bot code changes, and `@reboot`. Anything you `export` in an
interactive shell is therefore lost. Put the flag somewhere the launcher
reads:

```bash
# the file scripts/restart_engine.sh sources before starting the engine
echo 'GOLD_LIVE_ALERTS=1' | sudo tee -a /etc/gold-scalper/mt5-bridge.env
sudo grep -q . /etc/gold-scalper/mt5-bridge.env && sudo bash scripts/restart_engine.sh
```

...or, with the 2026-12-10 change, in `.env` at the repo root (gitignored),
which is now read *before* the opt-in. `scripts/install_autosync.sh` does not
bake `GOLD_LIVE_ALERTS` into the cron line, so exporting it there does nothing.

### Second instance in another checkout

`scripts/restart_engine.sh` matches every `python* -m gold_bot` process, kills
all of them, then starts **one** engine in the checkout it was run from. So a
second instance started from another directory (a shadow/side checkout on
another port) is stopped by any autosync restart, and the survivor is whatever
checkout you ran the script in. Check with
`python3 -m gold_bot.selfcheck --no-tests` → `engine instances`: it lists every
running engine with its port and working directory. Opting in Telegram in one
checkout does not opt in the other, and the dashboard you are looking at may
be served by the one you did not configure.

Confirm it took effect — the flag is read **at process start**:

```bash
curl -s localhost:8080/api/live-alerts | python3 -c \
  'import json,sys; d=json.load(sys.stdin); print(d["telegram_opt_in"], d["telegram_enabled"], d.get("telegram"))'
```

`True True {...}` means the next zone event will be delivered.

## 2. Can Telegram itself deliver?

```bash
python3 -m gold_bot.notify --test
```

- `sent` → credentials and network are fine; the problem is a gate below.
- `Telegram not configured: ...` → step 1.
- `FAILED: HTTP 401` → bad token.
- `FAILED: HTTP 400 ... chat not found` → wrong chat id, or you never pressed
  **Start** on the bot. Open the bot in Telegram, press Start, retry.
- `FAILED: <urlopen error ...>` → the host cannot reach api.telegram.org
  (firewall/proxy). Alerts will fail silently in the feed as "not sent".

## 3. What does the running server think?

```bash
curl -s localhost:8080/api/live-alerts | python3 -m json.tool
```

| field | meaning |
| --- | --- |
| `telegram_opt_in` | `GOLD_LIVE_ALERTS=1` was seen **at process start** — a change needs a restart |
| `telegram_enabled` | opt-in **and** credentials present |
| `telegram.token_set` / `chat_id_set` / `last_error` | the actual send state, including the last HTTP error |
| `feed_fresh` | the MT5 feed is delivering bars interesting enough to evaluate |
| `zone_telegram_events` | zone events pushed to Telegram (default `TRIGGER,STOP,TARGET,INVALID`; dashboard feed keeps all events) |
| `consensus` | 7-vote consensus alert monitor state (`enabled`, `min_votes`, `send_wait`, `cooldown_bars`, `active`, `cooldown`, `feed`) |
| `choch` | CHoCH-reversal state machine (`enabled`, `send_enabled`, `events`, `min_r`, `displacement_atr`, `state`, `dashboard`, `feed`) — the `dashboard` block is what the card shows even with pushes off |
| `liquidity` | Liquidity-proxy state machine (`enabled`, `send_enabled`, `events`, `state`, `dashboard`, `feed`) — `dashboard` is the last bar-close proxy model (level/flags/metrics) plus its switches, shown even with pushes off; levels are `ok`/`watch`/`high`/`withheld` |
| `last_processed` | last closed M5 bar the monitor evaluated; `null` means it never got a usable bar |
| `warning` | why tracking was reset or paused: stale feed, gap, queue overflow, or zone-guide reason |
| `feed` | recent alerts (combined consensus + zone feed) with `sent: true/false` |

### Alert knobs (optional, read at process start)

| env var | default | effect |
| --- | --- | --- |
| `GOLD_CONSENSUS_ALERTS` | `1` | Enable 7-vote consensus alerts when `GOLD_LIVE_ALERTS=1` (`0` disables) |
| `GOLD_CONSENSUS_MIN_VOTES` | `5` | Minimum majority (`5` = `STRONG`, `6–7` = `VERY STRONG`; clamped `4..7`) |
| `GOLD_CONSENSUS_SEND_WAIT` | `1` | Send silent `WAIT FOR PULLBACK` / `WAIT FOR CONFIRMATION` updates (`0` disables) |
| `GOLD_CONSENSUS_COOLDOWN_BARS` | `3` | M5 bars to suppress a side after invalidation (default 15 min; `0..24`) |
| `GOLD_ZONE_CALL_ALERTS` | `1` | `/zones` BUY NOW / SELL NOW pushes when `GOLD_LIVE_ALERTS=1` (`0` disables) |
| `GOLD_ZONE_TELEGRAM_EVENTS` | `TRIGGER,STOP,TARGET,INVALID` | Zone events sent to Telegram (`ALL` restores `ORDER_BLOCK`, `MODE`, `STALK`, `CANCEL`; `NONE` mutes zone pushes) |
| `GOLD_CHOCH_ALERTS` | `0` | CHoCH-reversal pushes (`1` enables **after** `GOLD_LIVE_ALERTS=1`; the card is shown either way) |
| `GOLD_CHOCH_MIN_R` | `1.2` | First-target reward gate; a setup under it is shown but never pushed (clamped `0.5..5.0`) |
| `GOLD_CHOCH_DISPLACEMENT_ATR` | `1.2` | CHoCH body force required, in ATR (clamped `1.0..2.0`) |
| `GOLD_CHOCH_TELEGRAM_EVENTS` | `CHOCH_CONFIRMED,CHOCH_RETEST,CHOCH_INVALID` | Which CHoCH events push (`ALL` adds `POI_TOUCHED`/`SWEPT`; `NONE` mutes) |
| `GOLD_LIQUIDITY_ALERTS` | `0` | Liquidity-state pushes (`1` enables **after** `GOLD_LIVE_ALERTS=1`; the state is shown either way) |
| `GOLD_LIQUIDITY_TELEGRAM_EVENTS` | `LIQUIDITY_WATCH,LIQUIDITY_HIGH,LIQUIDITY_SWEEP` | Which liquidity events push (`ALL` adds the silent `LIQUIDITY_OK` recovery; `NONE` mutes) |

Consensus alerts run **independently** of `zone_guide` so an incomplete prior RTH
session pauses only prior-value zone alerts, never fresh 7-vote consensus alerts.
`INVALID` / `CANCEL` for a stalked zone are pushed only if that zone's `STALK`
alert was sent to Telegram.

The dashboard card "Live zone alerts" shows the same state in one line.

Also check the upstream feed:

```bash
curl -s localhost:8080/api/mt5/status | python3 -m json.tool      # active, connected
curl -s localhost:8080/api/consensus | python3 -c 'import json,sys; print(json.load(sys.stdin)["zone_guide"]["reason"])'
```

If `zone_guide` is not `ok:true`, prior-value zone alerts stand aside (consensus
alerts still run whenever live bars and quote are fresh). Zone alerts require the
MT5 EA to be `active` + `connected`, a fresh quote, non-stale market data, a closed
latest bar, **two complete prior RTH sessions** (09:30–17:00 New York, all 90
regular bars contiguous with volume), an uninterrupted current session, and a
session range under 5000. A fresh install or an EA restart stands aside for zone
alerts until that history exists — usually the next full session.

## 4. What actually triggers a Telegram message?

**Consensus alerts (Option A, default on):**
- **CONSENSUS_WAIT (silent)** — `>= 5/7` same side, but `WAIT — EXTENDED`
  (>1.5 ATR from VWAP) or waiting for a confirming closed M5 candle.
- **CONSENSUS_READY (buzz)** — `>= 5/7` (`STRONG`) or `6–7/7` (`VERY STRONG`)
  and all technical timing checks pass (1H not opposing, spread ≤ 0.25 ATR, not
  extended, confirming M5 close). Includes 7-vote breakdown, Entry/SL/TP1–TP3,
  15M/1H trend, spread vs ATR, VWAP distance, and zone confluence when present.
- **CONSENSUS_INVALID (buzz if previously READY, silent if WAIT)** — drops below
  4/7 majority, flips side, 1H turns opposing, or a closed M5 breaks the ref SL.

Consensus Telegram footers show both the send/dispatch time and the opening time
of the M5 bar used for that alert, in `TELEGRAM_TIMEZONE`. The M5 open time is
not the notification send time; closed-bar checks are evaluated only after the
bar completes.

**Prior-value zone alerts (high-signal defaults):**
- **STALK** — recorded in the dashboard feed; muted on Telegram by default.
- **TRIGGER (buzz)** — a previously stalked zone met the guide's closed-bar
  rejection and safety gates.
- **TARGET / STOP (buzz)** — only after a TRIGGER was recorded, and only while
  the process kept tracking.
- **INVALID** — sent only if the zone was already announced to Telegram.
- **ORDER_BLOCK / MODE / CANCEL** — dashboard feed only by default; re-enable
  via `GOLD_ZONE_TELEGRAM_EVENTS=ALL`.

**CHoCH-reversal alerts (off by default):**
- **CHOCH_CONFIRMED (buzz)** — a sweep at a higher-timeframe POI was followed by
  a body close through the external swing, with displacement. Only sent when TP1
  clears `GOLD_CHOCH_MIN_R`; a poor-R setup stays on the card instead.
- **CHOCH_RETEST (buzz)** — price came back and held inside the entry zone.
- **CHOCH_INVALID** — sent only if that setup's confirmation was announced.
- **POI_TOUCHED / SWEPT** — dashboard feed only by default (silent if enabled);
  re-enable via `GOLD_CHOCH_TELEGRAM_EVENTS=ALL`.
- The event time is the closed bar's time, not the send time, and the machine
  always evaluates the bar *after* it closed — so a message can never describe a
  still-forming candle.

**Liquidity-state alerts (off by default):**
- **LIQUIDITY_WATCH (buzz)** — the proxies entered WATCH (spread nearing its
  ATR limit or widening vs median, tick-volume watch, near a confirmed swing,
  a recent sweep, or a session-clock transition window). WATCH/HIGH/OK carry
  no direction at all — the message says `Direction: NONE`. Near a swing
  *low* does not mean sell, and near a swing *high* does not mean buy; it only
  marks where stops may cluster.
- **LIQUIDITY_HIGH (buzz)** — escalated to HIGH (spread gate blocked, spread
  ≥2× median, or tick-volume spike).
- **LIQUIDITY_SWEEP (buzz)** — a new closed-bar liquidity sweep completed
  (raided level, wick extreme and bar time in the message). The header labels
  the side context: `BUY-SIDE` for a low sweep (low raided, closed back above —
  buyers defended it) and `SELL-SIDE` for a high sweep (high raided, closed
  back below — sellers defended it), always followed by "not a buy/sell
  signal/instruction". A high sweep is **not** an instruction to sell and a
  low sweep is **not** an instruction to buy; both are reactive context that
  still needs dashboard confirmation (consensus + timing) before it means
  anything tradable. A sweep arriving on the same bar as an escalation sends
  both messages.
- **LIQUIDITY_OK (silent, opt-in via `=ALL`)** — proxies returned to normal.
- Evaluated once per new closed M5 bar in the alert worker — never on every
  poll, never from a stale/withheld feed, and the first fresh bar after a
  restart or reconnect only baselines the state (an already-HIGH feed is
  shown on the dashboard, not pushed). Messages carry the flags, spread vs
  ATR/median, tick volume and mid, plus the usual proxies-only disclaimer:
  reactive heuristics, not a signal and never trade approval.

Nothing here knows your broker position. A real fill you took by hand will
never produce an alert — these are guide-zone alerts, not trade confirmations.
A CHoCH alert is a hypothesis that character changed; it is not an entry
instruction and no order is ever placed.

## 5. Expected "silence" that is not a bug

- The process was restarted (including by `scripts/autosync.sh` after a code
  change): the first snapshot is only a baseline, and prior zones are dropped.
- No new closed M5 bar since startup (quiet market, or outside session hours).
- A gap, stale quote (allowed quote age −60…+120 s), stale/overdue bar
  (bar end 0…360 s old), or more than 4 queued snapshots → tracking reset and
  a `warning`; the next new bar starts again.
- Weekend / market holiday: no new bars, no alerts.
- `mode` is `wait` or `pre-market`, or price sits in a POC no-fly zone.
- The CHoCH machine is `IDLE` (no POI in reach), or its `feed` shows records with
  `sent: false` and a `blocked_reason` such as `alerts disabled
  (GOLD_CHOCH_ALERTS)`, `TP1 under the R gate` or `setup was never announced`.
- Liquidity pushes are off (`GOLD_LIQUIDITY_ALERTS` unset), the level did not
  change on the new bar, the event is not selected (the recovery `LIQUIDITY_OK`
  is off by default), or the bar only re-baselined the state after a restart /
  withheld feed — check the `liquidity.feed` records' `blocked_reason`.

## If all five pass and it is still silent

The gate that blocked you is named in `warning` / `zone_guide.reason` — send
that string plus `curl -s localhost:8080/api/live-alerts` output; it identifies
the exact condition without guessing.
