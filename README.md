# Gold (XAUUSD) scalping dashboard

Fresh start. Previous code is in git history only (commit `e194aca` and earlier).

Step 1 (this): a read-only dashboard that shows gold M5 candles with volume
profile levels for recent sessions (POC, VAH, VAL, HVN, LVN) and a simple
bias line. No orders are placed anywhere.

Step 2 (later): MT5 prices from Wine on the box. Step 3 (much later): trading.

## Run

Needs Python 3.11+ only (standard library, nothing to install for the dashboard).

```bash
python3 -m scalp_dash --host 0.0.0.0 --port 8080 --csv data/GOLD_M5.csv
```

Open `http://<box>:8080/`. The page refreshes every 15 s; `/api/bars?n=200`
returns the JSON it uses.

Tests (optional): `pip install -r requirements-dev.txt && python -m pytest -q`

## Layout

- `scalp_dash/feed.py` — reads the price CSV. The MT5/Wine feed will write the same format.
- `scalp_dash/levels.py` — sessions (RTH 09:30–16:00 ET, overnight 18:00–09:30 ET), profiles, bias.
- `scalp_dash/server.py` — HTTP server and `/api/bars`.
- `scalp_dash/static/` — the page (plain HTML, canvas chart, no CDN).
- `data/GOLD_M5.csv`, `data/GOLD_M1.csv` — MT5 exports (tick volume).

## Assumptions to confirm on the box

- **Timezone:** CSV timestamps are treated as **Europe/Athens** clock time
  (`SOURCE_TZ` in `levels.py`): UTC+2 in winter, UTC+3 in summer. This is inferred from
  the data (the 16:30 volume peak = 09:30 New York in summer). Confirm the broker clock
  in MT5 before trusting the level times.
- **Volume:** tick volume is the proxy. Price bin is 0.50 USD.
- **Bias** compares overnight value with prior RTH value (bull / bear / balance).

## Not yet

- MT5 under Wine as a live feed (next step).
- Any order placement. Live trading is later, by explicit decision.
