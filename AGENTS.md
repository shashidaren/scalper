# For AI assistants working in this repository

**Read `docs/research-notes.md` first.** You do not remember earlier sessions;
that file is the memory. Add results, mistakes and decisions to it, with dates.

- The owner turned buy/sell signals and the paper-trading bot **on, for
  reference** (2026-12-23, in `scripts/restart_engine.sh`). Nothing tested so
  far beats random. Leave them as set unless the owner asks, do not present
  them as working, and do not add a new signal unless it passes the bar in the
  notes and the owner asks.
- Before building or fixing anything about a signal, test whether the idea
  beats random (`python3 -m gold_bot.level_eval` for levels,
  `python3 -m gold_bot.rule_eval` for entry rules).
- The repository is **public**: never commit server addresses, credentials,
  account or trade details, or other people's signal messages.
- The app is read-only. It never places orders.
- **Merging to `main` deploys to the live server.** Autosync runs there from
  cron every 15 minutes: it pulls, restarts the engine when code changes, and
  pushes edits to tracked files back. No manual pull is needed. Status:
  `cd ~/scalper-app && bash scripts/install_autosync.sh --status`
- The owner runs any server command themselves: give one to copy and paste.
- Checks: `python -m pytest -q`, `python -m gold_bot.selftest`, and the
  `node --test` line in `.github/workflows/ci.yml`.
- Log every PR in `CHANGELOG.md`.
