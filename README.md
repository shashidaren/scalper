# Gold volume-profile scalper (XAUUSD)

A fresh, gold-only project. Bitcoin code, dashboards, services and the old
MT5 bridge were removed; they remain in git history at commit `922ae95`.

## Method (volume profile, per the brief)

* **Balance vs imbalance.** Profiles measure where volume was accepted.
* **Profile metrics** (`scalper/profile.py`): POC (highest-volume price),
  Value Area (70% of volume, grown from POC to VAH/VAL), HVN (high acceptance,
  slow, chop/target zones), LVN (low acceptance, fast, unfinished auctions).
* **Sessions** (`scalper/data.py`): RTH 09:30-16:00 ET; overnight 18:00-09:30 ET.
* **Bias**: overnight VA vs prior RTH VA (higher = bull, lower = bear, overlap = balance).
* **Open location**: inside prior VA = rotation (fade edges to POC);
  outside = directional (trade pullbacks to the broken VAH/VAL or an LVN,
  with the bias, not against it).
* **Rules**: first test of each level per session only; acceptance beyond a
  level cancels it; stop beyond the swept level plus 0.5 ATR; minimum 1R target;
  targets are POC (rotation) or next HVN (directional); no entries after 15:30 ET.

Setups live in `scalper/strategy.py` (`A_rotation_edge`, `B_lvn_pullback`).

## Usage

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

python -m scalper levels                 # POC/VAH/VAL/HVN/LVN for recent sessions
python -m scalper backtest               # stats; trades -> out/trades.csv
python -m pytest -q                      # tests
```

Data: `data/GOLD_M5.csv` and `data/GOLD_M1.csv` (MT5 export, tick volume).

## Assumptions to check

* CSV timestamps are treated as **UTC** (`scalper/data.py`, `SOURCE_TZ`). Change
  it if your broker's clock differs, or sessions will be shifted.
* Tick volume is the volume proxy; POINT = 0.01 USD for XAUUSD; spread is
  charged once per trade from the bar's spread column.
* Price bins are 0.50 USD; HVN/LVN thresholds are simple multiples of median bin volume.
* The Jesse Rogers video was not transcribed; the rules follow the written
  framework in the brief, not the video's exact wording.

## Not included (on purpose, for now)

* No live order execution or broker connection. This is analysis and backtest only.
* No dashboards, alerts, services or deployment.

## Status

Rules are new and **in-sample only**. Do not treat backtest output as an edge
until it has been checked on fresh data it was not designed on.

### First in-sample result (`python -m scalper backtest`, 2026-07-15 to 2026-10-23)

39 trades, win rate 28%, avg -0.28R, profit factor 0.61, net about -78 USD/oz
(after spread). The rotation edge setup (A) was roughly flat (4 trades); the LVN pullback setup (B)
was the loser (35 trades). These rules were not tuned. The result says the
current rules do not have an edge on this sample.
