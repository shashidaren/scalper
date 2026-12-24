# For AI assistants working in this repository

- The app is **read-only**. It never places, modifies, or closes orders. Do not
  import or call any order-sending function of the MetaTrader5 package. The web
  layer stays GET-only and adds no trading endpoint.
- Signals use **closed bars only** (`start_pos=1`). Live bars (`start_pos=0`) are
  for the micro context and the forming candle on the chart; they never feed a
  signal.
- No broker symbol or credentials in code. Read them from `.env` or the
  environment (`GOLD_MT5_SYMBOL` is required). Never commit `.env`.
- Keep timestamps timezone-aware UTC internally; display Malaysia time (MYT).
- Every indicator parameter belongs in `gold_bot/config.py`.
- The browser page (`gold_bot/templates/index.html`) renders only what
  `/api/state` sends and repaints in place; never add a meta refresh, and keep
  spread / session / news / tick-age as timing labels that cannot change a
  signal.
- Keep `gold_bot/signals.py` free of MT5 imports so it can be tested and backtested.
- Checks: `python -m pytest -q`.
- Log every merged PR in `CHANGELOG.md`.
