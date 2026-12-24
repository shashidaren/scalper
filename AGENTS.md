# For AI assistants working in this repository

- The app is **read-only**. It never places, modifies, or closes orders. Do not
  import or call any order-sending function of the MetaTrader5 package.
- Signals use **closed bars only** (`start_pos=1`). Live bars (`start_pos=0`) are
  for the micro context display only.
- No broker symbol or credentials in code. Read them from `.env` or the
  environment (`GOLD_MT5_SYMBOL` is required). Never commit `.env`.
- Keep timestamps timezone-aware UTC internally; display Malaysia time (MYT).
- Every indicator parameter belongs in `gold_bot/config.py`.
- Keep `gold_bot/signals.py` free of MT5 imports so it can be tested and backtested.
- Checks: `python -m pytest -q`.
- Log every merged PR in `CHANGELOG.md`.
