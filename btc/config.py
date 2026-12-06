"""BTC instance config — the ONLY thing that makes the shared engine a bitcoin bot.

How this file is used
---------------------
The engine modules at the repo root (`run.py`, `strategy.py`, `paper.py`,
`mt5_bridge.py`, `logger.py`, ...) all do a plain `import config`. The BTC entry
points (`btc/run.py`, `btc/dashboard.py`, `btc/tool.py`) pre-load THIS file into
`sys.modules["config"]` before anything else imports it, so the whole engine
runs as a BTC instance with no fork of the engine code. The gold bot keeps
importing the root `config.py` and is untouched.

**Everything marked PLACEHOLDER below is a starting hypothesis, not a tuned
value.** Gold's adopted parameters (RSI 40/60, session 07-20, BE 1.5R, the
2.0/5.0xATR geometry, MAX_SPREAD_POINTS=80, the $ risk gates) were fitted to
100 days of gold M5 data and transfer to BTC with zero evidence behind them.
Derive each one from BTC data first: `btc/HANDOFF.md` §5 (Phase 0 recon →
Phase 1 train-select/cold-OOS sweep). Until then:
`TRADING_MODE` stays `"FORWARD_TEST"`.

Nothing here has been validated against a live BTCUSD feed yet — see
`btc/HANDOFF.md` §3 for the broker specs still to confirm with `btc/recon.py`.
"""
import os
from pathlib import Path

# --- connection (hybrid 2026-10-04) ---
# ACCOUNT_MODE=shared (default): one MT5 terminal / bridge :18812 for both bots
# ACCOUNT_MODE=isolated: two terminals — gold :18812, btc :18813 (MT5_BTC_PORT)
# Host/port here are defaults; mt5_bridge also re-reads env at connect time.
HOST = "localhost"
PORT = 18812  # default; overridden below after ACCOUNT_MODE is known (18813 when isolated)

# --- instrument ---
SYMBOL = os.getenv("BTC_SYMBOL", "BTCUSD")          # PLACEHOLDER: confirm the exact broker name (btc/recon.py)
TIMEFRAME = os.getenv("BTC_TIMEFRAME", os.getenv("TIMEFRAME", "M5"))  # M15/H1 for Phase-1c hypothesis A

# Must differ from gold's 999111: positions/deals/ledger are magic-matched, so a
# shared magic would let the two books see each other's fills in LIVE mode.
MAGIC_NUMBER = 999112

# Separate log dir per instance — trades.jsonl, daily_stats.json,
# paper_account.json and KILL_SWITCH all hang off this. Without it both bots
# would append to the same gold book.
LOG_DIR = Path(__file__).resolve().parent / "logs"

DASHBOARD_TITLE = "Bitcoin Scalper Dashboard"
DASHBOARD_PORT = 8089
ORDER_COMMENT = "BTC Scalper v1"   # shown in the MT5 terminal / broker history

# --- trading mode ---
# Non-negotiable until BTC has its own paper track record: no real orders.
TRADING_MODE = "FORWARD_TEST"

# Paper account (FORWARD_TEST only). Same $300 start as gold for comparability
# (bumped 2026-10-04: $200 → $300), but note the per-trade $ are ~10x smaller
# at 0.01 lots (see CONTRACT_SIZE), so this book will look quieter and its %%
# returns are not comparable to gold.
SIM_START_BALANCE = 300.0

# --- instrument economics ---
# XM BTCUSD: 1.00 lot = 1 BTC, 2 decimals (digits/point come from symbol_info at
# runtime for live orders; these keys drive the backtester/paper P&L maths).
# 0.01 lot = 0.01 BTC, i.e. $0.01 of P&L per $1 of price movement.
CONTRACT_SIZE = 1.0
PRICE_DIGITS = 2           # PLACEHOLDER: confirm symbol_info.digits
LOT_SIZE = 0.01            # broker minimum, same as gold

# --- strategy: entry filters ---
# 24/7 market. Gold's session filter exists partly to dodge the 21:00-22:00 UTC
# gold rollover break, which does not apply to BTC — and gold's end value (20)
# was fitted to gold data, so it is not inherited. Start with NO session filter
# and let Phase 1 earn one back (crypto liquidity still varies by hour/weekend,
# and weekend spreads are usually wider).
SESSION_FILTER_ENABLED = False
SESSION_START_HOUR_UTC = 7     # inert while the filter is off; documents intent
SESSION_END_HOUR_UTC = 20

# Weekend flat: **OFF** for BTC. DECIDED 2026-10-24 (user) — a 24/7 instrument
# trades 24/7. This is the ONLY assignment of this key in this file; do not add
# a second one.
#
# History, because it cost a day of confusion: the key was absent before
# 2026-10-23, and `risk_guard.weekend_flat_enabled()` defaults to True when a
# config omits it — so BTC silently flattened Friday 20:00 -> Monday 00:00 UTC
# even though nothing had ever decided that. 2026-10-23 made it explicit as
# True; STATUS.md meanwhile recorded it as off, and two assignments then
# disagreed inside this one file (fixed 2026-10-24).
#
# What the evidence actually supports: `research/risk_measure.py` measured the
# rule on `data/GOLD_M5.csv` only (+$5.46 over 255 trades, 9 holds, 6 losses
# avoided, against gap risk up to 12.2xATR that the backtest cannot model).
# Gold closes daily, which hides part of that gap risk; BTC does not close, so
# the transfer is even weaker than for gold. It is a risk judgement, not a
# measured BTC result — the user's judgement is to leave it off.
WEEKEND_FLAT_ENABLED = False

# --- entry blackout windows (24/7 instrument; gold has none) ---
# Gold's market closes daily, which hides two costs that BTC does not hide:
#   * swap/financing is charged at the broker's daily rollover (XM server time
#     23:59 = 21:59 UTC in winter / 20:59 UTC in summer, server runs GMT+2/+3),
#     with crypto's TRIPLE swap on the Friday->Saturday rollover;
#   * XM suspends crypto for ~30 min of Saturday maintenance
#     (10:05-10:35 GMT+2 = 08:05-08:35 UTC winter / 07:05-07:35 UTC summer).
# Sources + what still has to be confirmed on the terminal: see
# docs/btc_market_reference_2026-10-03.md and btc/recon.py (server-time offset,
# actual swap values from symbol_info).
#
# The engine does NOT model swap P&L; this filter only stops it from OPENING a
# scalp into a rollover/maintenance minute. Both windows are UTC
# ({"name", "start": "HH:MM", "minutes": N, "days": [Mon=0..Sun=6]}), the
# filter is shared code (strategy.py + the replay engine, parity-tested), and
# it stays OFF until recon confirms the server's UTC offset — a wrong offset
# would blank out the wrong hour.
ENTRY_BLACKOUTS_ENABLED = False      # PLACEHOLDER: flip on after recon confirms the offset
ENTRY_BLACKOUT_WINDOWS = [
    # winter (server GMT+2): rollover 21:59 UTC; summer shifts to 20:59 UTC
    {"name": "swap_rollover", "start": "21:45", "minutes": 30},
    # Saturday crypto maintenance (winter offset)
    {"name": "xm_maintenance", "start": "08:00", "minutes": 45, "days": [5]},
]

# --- strategy family selection (2026-10-06, Phase-1c plumbing) ---
# "scalp"      = the shipped EMA200+RSI pullback shape (strategy.ScalpStrategy),
#                FAIL on BTC M5 (Phase 1b) - kept as the default so NOTHING
#                changes until a pre-registered successor passes its gate.
# "donchian"   = hypothesis C: H1 Donchian breakout (btc/strategy_btc.py),
#                pre-registered 2026-10-04/10-06. Flipping this is a
#                DEPLOYMENT decision and requires ALL of:
#                  1. btc/train_select.py --family donchian PASS on untouched
#                     XM H1 bars (net>0, PF>=1.2, n>=60 cold OOS, g > c);
#                  2. MAX_SPREAD_POINTS re-derived from that file's TRAIN
#                     spread p90 (1.25x rule, btc/derive_params.py);
#                  3. BTC_TIMEFRAME=H1 where the shape was validated;
#                  4. explicit user authorisation (Phase 2).
#                Until then it stays "scalp"; run.py refuses donchian+LIVE.
BTC_STRATEGY = os.getenv("BTC_STRATEGY", "scalp")

# --- hypothesis C geometry (active only when BTC_STRATEGY="donchian") ---
# Pre-registered values from docs/btc_phase1c_hypotheses_2026-10-04.md and the
# 2026-10-06 amendment (don100/exit50/EMA200, SL grid 2.0-2.5 in
# btc/train_select.py --family donchian). PLACEHOLDERS until that gate passes
# on untouched H1 data - they came from proxy (Binance) screens, which are
# explicitly non-evidence for XM BTCUSD.
DONCHIAN_ENTRY_BARS = 100      # breakout lookback (prior-bar channel)
DONCHIAN_EXIT_BARS = 50        # opposite-channel exit lookback (bar close)
DONCHIAN_TREND_EMA = 200       # trend filter span; 0 = off
DONCHIAN_TIME_STOP_BARS = 0    # 0 = off; pre-registered robustness variant: 100

# PLACEHOLDER: gold's adopted levels, unvalidated on BTC. Sweep 36/64…44/56 and
# the 30/70 baseline before adopting anything.
RSI_BUY_LEVEL = 40
RSI_SELL_LEVEL = 60

# --- strategy: indicators & ATR geometry ---
EMA_PERIOD = 200
RSI_PERIOD = 14
ATR_PERIOD = 14              # PLACEHOLDER: BTC is 24/7 and noisier than gold M5

# Gold's adopted 0.50 floor never binds on gold data (ATR min ~1.22). On BTC the
# ATR is ~$50-150 in price units, so 0.50 would be pure decoration: this MUST be
# derived from the recon ATR distribution (e.g. a 10-20th percentile) or left at
# 0.0 to disable the filter honestly rather than pretend it does something.
ATR_MIN = 0.0                # PLACEHOLDER: derive from btc/recon.py ATR quantiles

SL_ATR_MULT = 2.0            # PLACEHOLDER: gold's geometry, untested on BTC
TP_ATR_MULT = 5.0            # PLACEHOLDER: same; 2.0/5.0 = 1:2.5 RR

# Move SL to breakeven once +X R. Gold measured 0.75R as actively harmful and
# 1.5R as the conservative end of a monotone plateau — on gold data. On BTC this
# is unmeasured; sweep before trusting it.
BE_TRIGGER_R = 1.5           # PLACEHOLDER

# --- preregistered BTC weekend-entry experiment (2026-12-06) ---
# The weekend evidence in the paper ledger motivates a cold-OOS hypothesis,
# not a proven edge. The engine and replay support this entry-only veto, but it
# remains OFF until a fresh, untouched BTC window passes the protocol in
# docs/btc_weekend_entry_prereg_2026-12-06.md. No config activation, paper-book
# intervention or LIVE promotion is approved by this registration.
WEEKEND_ENTRY_VETO_ENABLED = False
WEEKEND_ENTRY_VETO_DAYS = (5, 6)   # frozen rule: Sat/Sun UTC

# Time stop: 0 = off. Explicit here because paper.py is shared with gold; a
# non-zero value would silently change the BTC book by closing open positions
# on a wall-clock rule that no BTC document has pre-registered.
MAX_HOLD_MINUTES = 0

# Weekend flat: see the strategy-filters section above. ONE assignment lives
# there (OFF, decided 2026-10-24); this note exists only so a reader who greps
# for the key here is not left wondering whether it was dropped by mistake.
# (It was assigned twice until 2026-10-24, and the second copy was what the
# running process actually honoured.)

# %-risk sizing is LIVE-only and off by default. btc/run.py currently refuses
# LIVE (HANDOFF gates it), so this stays 0 until a separate account exists.
RISK_PCT = 0.0

# --- spread protection ---
# Gold uses 80 points (~$0.80). XM BTCUSD does not: the 2026-10-03 TRAIN pull
# measured spread p90 at 5,000 points, and the live board quotes ~4,000
# (2026-10-07 screenshot: 84128.35/84168.35, spread 4000). The old 1,500
# placeholder vetoed 100% of quotes, so the paper book never saw a signal.
# 6,250 is the pre-registered derive rule (1.25 x TRAIN p90), which vetoed
# 0% of that TRAIN sample. This lets FORWARD_TEST observe. It is not a
# strategy pass: Phase 1 cold OOS was still negative (PF 0.75) after this gate.
MAX_SPREAD_POINTS = 6250

# Fallback round-trip spread in price units when the CSV has no `spread` column
# (the MT5 pull does include it, so this rarely applies).
SPREAD_COST_PRICE = 5.0      # PLACEHOLDER

# --- risk gates ---
# CROSS-CHECK THESE AGAINST MEASURED BTC P&L BEFORE PAPER COUNTS FOR ANYTHING.
# At 0.01 lots a 2xATR stop on BTC risks roughly $1-3 (vs ~$6 median on gold),
# so gold's -$30 daily loss would need ~10-15 straight stop-outs and would be
# effectively dead next to MAX_TRADES_PER_DAY. These are deliberately scaled
# down; re-derive both from the Phase 1 trade distribution.
MAX_DAILY_LOSS = 8.0         # PLACEHOLDER: ~3-4 BTC stop-outs at 0.01 lots
MAX_TRADES_PER_DAY = 15      # PLACEHOLDER: 24/7 market may justify more/less
MAX_CONSECUTIVE_LOSSES = 4   # unused on gold too - measured as harmful there

# --- loop timing (same as gold; proven on the shared bridge) ---
CHECK_INTERVAL_SECONDS = 15
POSITION_CHECK_INTERVAL_SECONDS = 1
RETRY_SLEEP_SECONDS = 10

# --- MT5 / RPyC robustness ---
CONNECT_TIMEOUT_SECONDS = 10
RPC_TIMEOUT_SECONDS = 30
RECONNECT_MAX_DELAY_SECONDS = 60
# Crypto is 24/7 so "market closed" staleness is rarer than gold's daily break,
# but the broker does have crypto maintenance windows; keep the same watchdogs.
STALE_TICK_WARN_CYCLES = 20
STALE_TICK_RECONNECT_CYCLES = 120

# --- signal evaluation ---
SIGNAL_ON_CLOSED_BAR = True

# Same window everywhere (strategy guard, bridge fetch, backtester). 1000 bars
# converges the EMA200 seed weight to ~5e-5 on gold and is symbol-agnostic.
INDICATOR_WINDOW_BARS = 1000
INDICATOR_FETCH_MARGIN = 50

# --- Portfolio / hybrid mode (2026-10-04) ---
# Must match gold's portfolio defaults when ACCOUNT_MODE=shared (one equity pool).
ACCOUNT_MODE = os.getenv("ACCOUNT_MODE", "shared").strip().lower() or "shared"
if ACCOUNT_MODE not in ("shared", "isolated"):
    ACCOUNT_MODE = "shared"
PORTFOLIO_MAX_DAILY_LOSS = float(os.getenv("PORTFOLIO_MAX_DAILY_LOSS", "38.0"))
PORTFOLIO_MAX_TRADES_PER_DAY = int(os.getenv("PORTFOLIO_MAX_TRADES_PER_DAY", "25"))
SHARED_BRIDGE = (ACCOUNT_MODE == "shared")

# Hybrid port: isolated BTC uses 18813 (MT5_BTC_PORT), shared uses 18812
if ACCOUNT_MODE == "isolated":
    try:
        PORT = int(os.getenv("MT5_BTC_PORT", "18813"))
    except Exception:
        PORT = 18813
else:
    PORT = 18812
# HOST can also be overridden (rare)
HOST = os.getenv("MT5_HOST", HOST)

