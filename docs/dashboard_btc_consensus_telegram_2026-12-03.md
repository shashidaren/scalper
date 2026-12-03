# Bitcoin Consensus → Telegram card sender (2026-12-03)

Companion to `docs/dashboard_gold_consensus_2026-12-01.md` § Telegram
notification and `docs/dashboard_btc_consensus_2026-12-03.md`. It closes that
document's only open follow-up: **the Bitcoin Consensus tab had no server-side
Telegram sender**, so no Bitcoin card could ever reach a phone — only the
browser's 3-beep alert existed. This note records what was added, what was
deliberately *not* changed, and the box steps that are still the user's.

Everything here is a descriptive read of closed candles. A card is not a
signal, not a strategy gate, never an order.

## What was added

| Path | Role |
|---|---|
| `tools/btc_consensus_telegram.py` | One-shot notifier (the Bitcoin twin of `tools/gold_consensus_telegram.py`): `dashboard.btc_consensus_context()` → `telegram_notify.decide(profile=BTC_PROFILE)` → `telegram_notify.send_message()` |
| `services/scalper-btc-telegram.{service,timer}` | Repo-side unit templates: `Type=oneshot`, every five minutes at `:45s` on the 5m grid, `Persistent=false`, no `[Install]` on the service (the timer is the only trigger) |
| `telegram_notify.py` | Gained a small **profile** (`GOLD_PROFILE` / `BTC_PROFILE`) and optional `profile=` arguments. Gold's default behaviour, wording, state file and 183 pinned checks are unchanged |
| `dashboard.py` | `btc_consensus_context()` and `/api/btc/consensus` now carry the masked notifier status, like the Gold tab |
| `templates/btc_consensus.html`, `templates/_btc_consensus_alerts.js.html` | A read-only `Telegram: armed / off for Bitcoin / not configured` line, plus a `Last check … — reason` line (see `docs/dashboard_gold_telegram_quiet_2026-12-03.md`). The browser still never sends anything |
| `tests/test_btc_consensus_telegram.py` | New hermetic suite (176 checks) — stdlib only, fake Bot API, pinned clock |

## What is shared with Gold and what is Bitcoin's own

Shared, unchanged: the bot token and chat (`TELEGRAM_BOT_TOKEN` /
`TELEGRAM_CHAT_ID` in `.env`), the transport (stdlib `urllib`, HTML parse mode
with one plain-text retry, 4096 cap, token redacted from every description),
the card toggles `TELEGRAM_NOTIFY_READY` / `_STALKING` / `_STAND_DOWN` /
`TELEGRAM_SETUP_REPEAT`, and the transition rules themselves.

Bitcoin's own, carried by the profile:

| | Gold | Bitcoin |
|---|---|---|
| Card label / symbol | `Gold (GOLD)` | `Bitcoin (BTC-USD)` |
| Anchor timeframe | 5m close | **15m close** |
| Validity window | 6 × 5m = 30 min | **6 × 15m = 90 min** |
| READY re-sent | after the sent card's 30 min, or every 5m close with repeat | after the sent card's 90 min, or every 15m close with repeat |
| STALKING re-arms | 30 min per side | **90 min per side** (one validity window) |
| Session wording | `session.name` (London/NY) | `market.name` (24/7 — never a block) |
| Next-close key | `validity.next_5m_reeval_at` | `validity.next_close_reeval_at` |
| Disclaimer | "closed MT5 candles" | "closed BTC-USD candles" |
| Dedup state / lock | `logs/telegram_setup_state.json` | **`logs/telegram_btc_setup_state.json`** |
| Timer | `scalper-gold-telegram.timer` (every minute, `:15s`) | `scalper-btc-telegram.timer` (every 5 min, `:45s`) |
| Switch | always on once configured | `TELEGRAM_BTC_ENABLED` (default on) |

The two state files are separate on purpose: a Gold card can never suppress a
Bitcoin card or vice versa, and a test pins that a Gold record is invisible to
the Bitcoin notifier.

## Boundaries (same as the page it mirrors)

* Read-only, viewer-only: no order, no account or position read, no MT5
  lifecycle call, no strategy gate, no `TRADING_MODE` input, no `config` or
  engine import in the transport module (AST-pinned).
* Bitcoin candles come from the page's own path only —
  `btc_view.build(include_bars=True)` (local `data/btc_view/` fixtures or the
  public BTC-USD feeds, shared 60 s cache) → `btc_consensus.build()`. No Gold
  candle, no MT5 bridge, no other symbol, no invented price. A dead feed sends
  nothing and **never** a false stand-down; a failed POST keeps the previous
  record so the next tick retries (and the unit shows failed).
* The only network write is Telegram's `sendMessage`. The browser never posts.
* `telegram_notify.py` stays stdlib-only; the runner imports `dashboard`
  lazily inside `build_context()` and nothing else from the repo.

## Deploy policy

* `telegram_notify.py` and `dashboard.py` are already viewer inputs in
  `deploy.sh` / `tools/autosync.sh`: both dashboards restart, **neither trading
  book**. `tools/*`, `services/*`, `tests/*`, `docs/*` and `*.md` are inert for
  every unit, so the new notifier and its unit templates restart nothing.
* The unit files are repo-side templates. Neither deploy nor autosync installs
  them; the `/etc/systemd/system` copies are applied by hand (RUNBOOK).
* **`.env.example` was deliberately not edited.** Neither classifier lists it,
  so a change there is an unrecognised path that fails safe and restarts *both
  books* (the 2026-12-01 lesson: an inert-list entry cannot protect the merge
  that introduces it). `TELEGRAM_BTC_ENABLED` is documented in `RUNBOOK.md`
  instead; adding it to `.env.example` is a separate two-step change
  (classifier first, file second) if wanted.
* No strategy parameter, `MAX_SPREAD_POINTS`, `TRADING_MODE`, order, or MT5
  call-set change. Both books stay `FORWARD_TEST`.

## Verification (hermetic; no live feed, no box access)

* `tests/test_btc_consensus_telegram.py` — 176/176: profiles (Gold defaults
  untouched), the `TELEGRAM_BTC_ENABLED` switch, the Bitcoin card's wording /
  escaping / 4096 cap, the 90-minute dedup and re-arm rules, per-book state
  isolation, a **real** `btc_consensus.from_bars()` READY payload pushed through
  `decide()` (so the fixture cannot drift from the builder), the runner
  (`--dry-run` sends and writes nothing, a failed send keeps state, `--status`
  needs no feed, lock, context error → exit 1), the AST boundaries and the
  deploy artifacts.
* `tests/test_telegram_notify.py` — 186/186 (Gold's cards and decisions are
  unchanged: output was diffed byte-for-byte against the pre-change module for
  every card type and decision; the three new checks are the `last_check`
  snapshot fields and the wrong-interpreter hint).
* `tests/test_gold_consensus_route.py` 9/9 and
  `tests/test_btc_consensus_route.py` 6/6 (TestClient, mocked feeds) — the
  Gold status line still honours an overridden `telegram_notify.STATE_PATH`;
  Bitcoin's snapshot never follows it.
* `tests/test_deploy_services.sh` 68/68 (new: the Bitcoin tool, its units and
  its docs restart nothing; `.env.example` still restarts both books, which is
  why it is not touched), `node tools/check_{btc,gold}_consensus_alerts.js`
  pass (the browser-transport pins stay; the checkers now also render the
  Telegram line itself), `tools/smoke_test.py` green for every suite that can
  run in this environment.

## Box steps (one-time, by hand — RUNBOOK → "Telegram alerts for the Bitcoin A+ setup card")

```bash
cd /root/scalper
python3 tools/btc_consensus_telegram.py --status
python3 tools/btc_consensus_telegram.py --test
cp services/scalper-btc-telegram.service services/scalper-btc-telegram.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now scalper-btc-telegram.timer
systemctl list-timers scalper-btc-telegram.timer
```

No live feed read and no Telegram send was made from the sandbox. LIVE remains
**NO-GO**.
