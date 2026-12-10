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

Look for the two Telegram lines:

- `telegram credentials` — PASS needs both `TELEGRAM_BOT_TOKEN` and
  `TELEGRAM_CHAT_ID` (environment, or `.env` at the repo root since
  2026-12-10; `.env` values are loaded before the opt-in is read).
- `telegram alerts opted in` — PASS needs `GOLD_LIVE_ALERTS=1`.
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
| `last_processed` | last closed M5 bar the monitor evaluated; `null` means it never got a usable bar |
| `warning` | why tracking was reset: stale feed, gap, queue overflow, or the zone-guide reason |
| `feed` | recent alerts with `sent: true/false` |

The dashboard card "Live zone alerts" shows the same state in one line.

Also check the upstream feed:

```bash
curl -s localhost:8080/api/mt5/status | python3 -m json.tool      # active, connected
curl -s localhost:8080/api/consensus | python3 -c 'import json,sys; print(json.load(sys.stdin)["zone_guide"]["reason"])'
```

If `zone_guide` is not `ok:true`, no alert is possible. It requires the MT5 EA
to be `active` + `connected`, a fresh quote, non-stale market data, a closed
latest bar, **two complete prior RTH sessions** (09:30–17:00 New York, all 90
regular bars contiguous with volume), an uninterrupted current session, and a
session range under 5000. A fresh install or an EA restart stands aside until
that history exists — usually the next full session.

## 4. Did a *zone* condition ever occur?

Zones are prior-value levels, and alerts only fire for them:

- **STALK** — a tradeable zone armed and price came within 4×ATR of it.
- **TRIGGER** — that same zone was previously stalked **and** a closed 5m bar
  touched the zone, wicked through the level, and closed back across it,
  with no block (stopped out, too far, stretched, no-fly, mode wait).
- **TARGET / STOP** — only after a TRIGGER was recorded, and only while the
  process kept tracking.

Nothing here knows your broker position. A real fill you took by hand will
never produce an alert — these are guide-zone alerts, not trade confirmations.

## 5. Expected "silence" that is not a bug

- The process was restarted (including by `scripts/autosync.sh` after a code
  change): the first snapshot is only a baseline, and prior zones are dropped.
- No new closed M5 bar since startup (quiet market, or outside session hours).
- A gap, stale quote (allowed quote age −60…+120 s), stale/overdue bar
  (bar end 0…360 s old), or more than 4 queued snapshots → tracking reset and
  a `warning`; the next new bar starts again.
- Weekend / market holiday: no new bars, no alerts.
- `mode` is `wait` or `pre-market`, or price sits in a POC no-fly zone.

## If all five pass and it is still silent

The gate that blocked you is named in `warning` / `zone_guide.reason` — send
that string plus `curl -s localhost:8080/api/live-alerts` output; it identifies
the exact condition without guessing.
