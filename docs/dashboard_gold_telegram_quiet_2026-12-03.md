# Gold Telegram cards are quiet: diagnosis (2026-12-03)

Follow-up to `docs/dashboard_gold_consensus_2026-12-01.md` § Telegram
notification and `docs/dashboard_btc_consensus_telegram_2026-12-03.md`. The
report was "no Telegram cards are arriving for Gold". This note records the
box diagnostics, what they do and do not show, and the two small repo changes
that came out of it: `--status` and both consensus pages now say **why** the
sender is quiet, and a by-hand candle read now says which interpreter it needs.

Everything here is a descriptive read of closed candles. A card is not a
signal, not a strategy gate, never an order.

## Box diagnostics (pasted 2026-12-03 ~06:28 UTC, `/root/scalper`)

| Check | Result | Reading |
|---|---|---|
| `python3 tools/gold_consensus_telegram.py --status` | `configured: true`, `source: file`, `env_file: /root/scalper/.env`, chat `•••••4505`, bot `8706787487…5QE`, `counts: {sent: 17, failed: 0, skipped: 2063}`, `last_kind: stand_down`, `last_side: BUY`, `last_anchor: 2026-12-02 15:05`, `last_sent_at: 2026-12-02T15:05:16Z`, `last_ok: true`, `last_error: null`, `repeat: false`, `timezone: Asia/Kuala_Lumpur`, `state_path: /root/scalper/logs/telegram_setup_state.json` | Configured, delivered, **never failed** |
| `python3 tools/gold_consensus_telegram.py --test` | `ok: true`, `HTTP 200`, `message_id: 10119`, `bot_username: Systematic_trade_bot`, `parse_mode: HTML`, `attempts: 1` | Bot token and chat id are good **right now** |
| `systemctl list-timers` | `scalper-gold-telegram.timer`: last `06:27:15 UTC`, next `06:28:15 UTC`, one timer | Installed and firing every minute at `:15s` |
| `journalctl -u scalper-gold-telegram` | start / finish / `Deactivated successfully` every minute at `:15` | The oneshot runs cleanly; a quiet journal is the normal output when nothing is sent |
| `python3 tools/gold_consensus_telegram.py --dry-run` | `{"action": "error", "error": "ModuleNotFoundError: No module named 'fastapi'"}` | **Not** a notifier fault — see below |

## What the numbers say

* **Transport is healthy.** 17 sent, 0 failed, `last_ok: true`, `last_error:
  null`, and `--test` delivered message 10119 to the chat from
  `Systematic_trade_bot`. There is no delivery problem to fix.
* **The sender is alive and evaluating.** 2063 skips at one per minute is
  ~34 h of quiet evaluations, not a dead timer (the timer list and the journal
  agree).
* **The silence is the rules, not the wire.** The last card was a `stand_down
  BUY` at `2026-12-02T15:05:16Z`. Gold only sends on a transition: a READY
  card, a STALKING heads-up, or a stand-down after one of those. With no
  READY/STALKING transition since 15:05 UTC there is nothing to send. Gold's
  session gate is **07:00–20:00 UTC Mon–Fri** (15:00–04:00 MYT); the check ran
  at 06:28 UTC, i.e. 32 minutes before the gate opened for the day, so the
  overnight gap is expected. Inside the session, a card is re-sent only after
  the sent card's 30-minute validity expires (or on a side flip, or every 5m
  close with `TELEGRAM_SETUP_REPEAT=1`).
* **`--dry-run` failing is an interpreter mismatch.** `--status` and `--test`
  are stdlib-only and run with any `python3`. A run that actually reads candles
  (`--dry-run`, or a plain run) calls `build_context()`, which imports
  `dashboard` — and that needs FastAPI, i.e. the project's venv interpreter,
  the same one `scalper-gold-telegram.service` uses. The system `python3` does
  not have it. Nothing was wrong with the notifier.

## What changed in the repo

| Path | Change |
|---|---|
| `telegram_notify.py` | `status_snapshot()` now reports `last_check` — the notifier's most recent evaluation (`at`, `status_code`, `side`, `anchor`, `action`, `kind`, `reason`), `None` when it has never run. New stdlib helper `by_hand_hint()` |
| `tools/gold_consensus_telegram.py`, `tools/btc_consensus_telegram.py` | When a run dies on an import, the JSON error carries a `hint` naming the interpreter to use |
| `templates/gold_consensus.html`, `templates/_gold_consensus_alerts.js.html`, `templates/btc_consensus.html`, `templates/_btc_consensus_alerts.js.html` | A read-only second line under the Telegram status: `Last check <at>: <status_code> — <reason>` (or `sent <kind> <side>`). Still masked, still server-side data only; the browser never sends anything |
| `tools/check_gold_consensus_alerts.js`, `tools/check_btc_consensus_alerts.js` | The checkers now exercise the Telegram line itself (armed, last card, last check + reason, sent, never-evaluated, failed attempt, not configured / off for Bitcoin, nothing leaked) by lifting the shipped functions out of the page JS |
| `tests/test_telegram_notify.py`, `tests/test_btc_consensus_telegram.py`, `tests/test_gold_consensus_route.py` | Pin `last_check` in the snapshot (and its absence), the last-check line on the rendered page, and the wrong-interpreter hint |
| `RUNBOOK.md` | Candle-reading by-hand runs use `mt5env/bin/python`; "no card for hours" is answered by `last_check` |

The notifier already wrote `last_check` into its state file on every
evaluation; it was simply not surfaced. So on the box
`cat logs/telegram_setup_state.json` already shows the current reason even
before this change is deployed.

## Box steps (by hand)

```bash
cd /root/scalper
# 1. What the sender sees right now, and why it is quiet (no feed read, no HTTP):
python3 tools/gold_consensus_telegram.py --status | grep -A8 last_check
# 2. The card that WOULD be sent now — must use the venv interpreter:
mt5env/bin/python tools/gold_consensus_telegram.py --dry-run --verbose
# 3. Confirm the interpreter the unit runs (should match step 2):
systemctl cat scalper-gold-telegram | grep ExecStart
systemctl cat scalper-dashboard | grep ExecStart
```

If `ExecStart` names a different interpreter, use that one in step 2 — the
requirement is simply "an interpreter with FastAPI", which is the one the
timer already uses.

## Verification (hermetic; no live feed, no box access)

* `tests/test_telegram_notify.py` 186/186, `tests/test_btc_consensus_telegram.py`
  176/176, `tests/test_gold_consensus_route.py` 9/9,
  `tests/test_btc_consensus_route.py` 6/6.
* `node tools/check_gold_consensus_alerts.js` and
  `node tools/check_btc_consensus_alerts.js` pass, including the new
  Telegram-line cases.
* `tests/test_deploy_services.sh` 68/68, `tests/test_autosync.sh` 115/115,
  `tools/execution_plan.py --validate` OK, `git diff --check` clean.

## Deploy impact

`telegram_notify.py`, `dashboard.py` and `templates/*` are viewer inputs in
`deploy.sh` / `tools/autosync.sh`: **both dashboards restart, neither trading
book**. `tools/*`, `tests/*`, `docs/*` and `*.md` are inert for every unit. No
service unit was added or changed, no `.env.example` edit, no strategy
parameter, no `TRADING_MODE`, no order and no MT5 call-set change; both books
stay `FORWARD_TEST`. The only network write remains Telegram's `sendMessage`.

LIVE remains **NO-GO**.
