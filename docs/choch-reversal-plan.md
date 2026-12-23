# CHoCH reversal setup — audit and read-only implementation plan

Status: **built, wired as decision support, and screened — dashboard card on,
Telegram alerts default-off, no order path, no evidence yet.**
The screen exists (`python3 -m gold_bot.choch_eval`) but cannot pass on anything
in this repository: the bundled M5 fixture has no observed spread and spans 15
days, and the gates need 20 holdout days and 30 retests. Import a real broker
export and predeclare the holdout date before the results are allowed to mean
anything.
`/api/consensus` carries a `choch` block, the dashboard has a CHoCH-reversal card,
and five `CHOCH_*` Telegram events exist behind `GOLD_CHOCH_ALERTS=0`. The state
machine (`gold_bot/choch.py`) reads confirmed closed M5 bars only, so nothing on
the card can repaint. PR G (evidence) and PR H (H4 POIs) remain open — see
"Implementation status". This document answers "do we already detect an SMC
Change-of-Character reversal?" against the code as it stands, then specifies the
non-repainting state machine it now runs, without touching
`mt5/GoldReadOnlyBridge.mq5`'s read-only contract.

Short verdict: **we have four of the five building blocks, but not the setup.**
`gold_bot/structure.py` labels swings, close-confirmed BOS/CHoCH, sweeps, FVGs
and order-block candidates *independently, per read, on M5*. What does not
exist is the thing the rule actually needs: a **per-POI lifecycle** that ties
*one* HTF point of interest → *one* liquidity sweep → *one* displacement CHoCH
→ *one* retest zone, with the four "all must pass" checks evaluated in
sequence. Today's CHoCH is a label on a 240-bar window, not an armed setup.

---

## 0. Decisions (locked 2026-12-17)

The open questions this plan started with are answered here so the code is not
built on a guess.

| # | Question | Decision | Why |
|---|---|---|---|
| 1 | Which LTF? | **M5** runs the state machine; **M15/H1** supply POIs; M1 stays chart context only | matches the 5-minute live-alert cadence; 3 h of M1 cannot host a lifecycle |
| 2 | Which "New York"? | **09:30–17:00 America/New_York**, identical to `levels.RTH_OPEN/RTH_CLOSE` | two different "New York" definitions in one dashboard is a trap. London/NY overlap bars count toward **both** sessions (implemented and tested) |
| 3 | One POI or many? | **One armed POI per direction** (`poi.best`) | five simultaneous POIs is how a detector becomes noise |
| 4 | Retest trigger | **A held close back inside the zone**, not the first touch | fewer, better alerts; a wick in that immediately closes out is not a retest |
| 5 | Block on an opposing 1H trend? | **No — report it, never gate on it** | a reversal setup is *supposed* to oppose the higher-timeframe trend; gating on it deletes the population the rule is looking for |
| 6 | Displacement threshold | **1.2× ATR**, or 0.8× ATR when the break leaves a fresh FVG | bottom of the requested 1.2–1.5 band; the FVG alternative rewards the structure the rule actually cares about |
| 7 | Alertable gate | **TP1 must clear 1.2R** | TP1 is the nearest opposing liquidity; if that pays under 1.2R the setup is shown but not pushed |
| 8 | Timing windows | sweep ≤ **20** bars after arming; CHoCH ≤ **8** bars after the sweep | "immediately after" on M5 |
| 9 | H4 POIs? | **Out of scope for v1** | 1,200 M5 bars → ~26 H4 bars; that is not a structure read |
| 10 | Restart | **Reset, no catch-up** | matches `live_alerts`; an unobserved sweep cannot be honestly replayed |

### Implementation status

- [x] **PR A** — `gold_bot/sessions.py`: Asian/London/NY windows, completed
  session + prior-day extremes, DST-correct via `zoneinfo`. 9 tests.
- [x] **PR B** — `structure.external_swings()`, `structure.swing_origin()`,
  `structure.is_external()`, public `structure.events()`. Additive; no existing
  behaviour or test changed. 2 tests.
- [x] **PR C** — `gold_bot/poi.py`: per-timeframe POIs (FVG, order block,
  session, prior day) with mitigation, priority and distance; one-armed-POI
  selection; `consensus.aggregate_closed()` public alias. 8 tests.
- [x] **PR D** — `gold_bot/choch.py`: pure `evaluate()`, stateful
  `ChochObserver`, all four checks reported individually, invalid/expiry/burn
  handling, dashboard-shaped `status()`. 20 tests.
- [x] **PR E** — `live_alerts` owns a `ChochObserver`; `/api/consensus` and
  `/api/live-alerts` carry a `choch` block (`state`, `checks`, `missing`,
  `targets`, `alertable`, `alerts`); the dashboard has a
  *CHoCH reversal · read-only state machine* card with the five-step lifecycle,
  the four checks, the plan and what is missing. Read-only: a request may read
  the snapshot but never advances it, and the block is excluded from the 7-vote
  majority and the entry-timing gate.
- [x] **PR F** — `gold_bot/choch_alerts.py`: five `CHOCH_*` Telegram events,
  state-change only, behind `GOLD_CHOCH_ALERTS=0`. POI/SWEPT are silent by
  default; `CHOCH_CONFIRMED`/`CHOCH_RETEST` are withheld when TP1 is under the
  1.2R gate; `CHOCH_INVALID` only withdraws a setup that was actually announced.
  16 tests.
- [x] **PR G** — `gold_bot/choch_eval.py`: replays the *live* loop bar by bar
  (same 1,500-bar window, same gap reset, same `choch.evaluate`) and screens the
  retests on a predeclared holdout with next-open fills, half-spread + slippage,
  stop-first resolution, one position at a time, a 2× cost stress run and the
  same CI / split-sample / bootstrap machinery as `consensus_eval`. Exit code 0
  only if the gates pass. 15 tests.
- [ ] **PR H** *(optional)* — additive `htf_bars` in the EA for H4 POIs.

Run the parts that need no data now:

```bash
python3 -m pytest tests/test_sessions.py tests/test_poi.py tests/test_choch.py \
                 tests/test_choch_alerts.py tests/test_choch_eval.py \
                 tests/test_live_alerts.py -q
node --test tests/js/zone_visuals.test.js
python3 -c "from gold_bot import choch; print(choch.HINT)"
```

Run the evidence screen when a real export exists (the holdout date is declared
*before* the run; the CLI exits 1 on FAIL):

```bash
python3 -m gold_bot.mt5_research_import <MT5 export> \
    --timezone Europe/Athens --holdout-start 2026-06-01
python3 -m gold_bot.choch_eval --csv data/GOLD_M5_real.csv \
    --provenance "IC Markets MT5 export, 2025-01-01..2026-06-30, downloaded 2026-12-17" \
    --holdout-start 2026-06-01
```

A deployed EA may have no bar export at all — only tick files written to the
terminal's `Common/Files` folder. `gold_bot/tick_import.py` builds the canonical
M5 bars from those (bid OHLC, tick-count volume, median ask−bid per bucket),
handles the three column layouts this EA has written, and de-duplicates overlaps:

```bash
python3 -m gold_bot.tick_import <Common/Files/*.csv> \
    --server-offset-minutes 120 --output data/GOLD_M5_TICKS.csv
```

The EA's tick files are rolling buffers — the only record of observed spreads —
so `scripts/archive_ticks.sh` copies them daily into
`data/research_capture/ticks/<UTC date>/` with a sha256 manifest, skipping bytes
already archived. Losing them means losing the only evidence source; rerunning
the script is free.

`--explore` on the evaluator describes what the detector printed on whatever
range exists, under a "not evidence" banner, and always exits 1. It also reports
*why* each dead lifecycle died — which of location / right level / body close /
displacement ever passed — because "0 confirmations" is otherwise
indistinguishable from a detector that is mis-tuned. It also prints a
`SAMPLE BUDGET`: lifecycles per day, the funnel, and the implied retests per day,
so the predeclared 30-retest gate can be checked for reachability before months
are spent waiting for it:

```bash
python3 -m gold_bot.choch_eval --csv data/GOLD_M5_TICKS.csv --provenance "..." --explore
```

`--cross-check gold_m5_diag.csv` compares the tick-derived bars with the
terminal's own bars on their overlap (median/worst delta per field, plus spread)
and prints PASS or DIFFERS. The dashboard trades MT5 bars; the screen trades
tick-derived ones. If those two sources disagree, every research number is about
a market the card never showed.

`mt5_research_import` is the gate in front of the screen: it converts the MT5
export to canonical form and refuses it when the spread is missing or all zeros
(the parser would otherwise substitute the engine's $0.30 default and hand the
evaluator a fabricated cost), when the file is not M5, when it is under 500 bars,
or when the holdout date leaves less than 20 days of warm-up or of holdout.

`gold_bot/selfcheck.py` gained a `mt5 EA is read-only` line that greps the EA
for every `OrderSend` / `CTrade` / `OnTradeTransaction` symbol, and the new
modules are in its required-files and imports lists.

---

## 1. Building-block audit

| # | Rule component | Status | Where | Gap to the stated rule |
|---|---|---|---|---|
| 1 | Swing high/low detection, confirmed only, no lookahead | **Implemented** | `gold_bot/structure.py:64` `swings()`, `DEFAULT_STRENGTH = 3` (`:50`), `confirmed_at = index + strength` | Strength is fixed at 3 M5 bars, single timeframe, and only the *last* pivot of each kind is used downstream. No "external vs internal" swing distinction, which is exactly what the "right level" check needs. |
| 2 | Body-close structure break (wick-only does not count) | **Implemented** | `structure.py:163` `_breaks()` — compares `b["close"]` to the pivot, `i > pivot.index` | Correct in principle. No minimum *penetration* buffer (a close 1 tick beyond the level counts) and no requirement that the break bar closes with a directional body. |
| 3 | ATR displacement filter | **Implemented, wrong threshold** | `structure.py:51` `DISPLACEMENT_ATR = 0.25`; per-bar ATR in `_breaks` (`:196`), exposed as `displacement_atr` on blocks (`:325`) | The rule asks for **1.2×–1.5× ATR** body expansion and/or a fresh FVG. 0.25× marks "not a doji"; it is not displacement. Also displacement is never tied to whether the break left an FVG behind. |
| 4 | FVG (3-candle imbalance, unfilled) | **Implemented** | `structure.py:220` `fvgs()`, `MIN_GAP_ATR = 0.05`, `MIN_GAP_ABS = 0.02` | Display-oriented: max 4 gaps, 60-bar scan, and the filled test is a *full* traversal of the gap (`low <= gap.lo` bullish), so partial mitigation survives (good) but is never reported. No per-timeframe gaps, no link from a gap to the break that created it, no age/priority ranking. |
| 5 | Order blocks (last opposite candle before an impulsive break) | **Implemented as "candidates"** | `structure.py:254` `order_blocks()`, `OB_LOOKBACK = 8` | Candidate-only: M5, 8-bar search, requires 0.25×ATR, invalidated/re-tested status computed but not consumed anywhere as a POI. |
| 6 | **Session highs/lows: Asian / London / NY** | **Not implemented** | `gold_bot/levels.py:31` `session_of()` returns only `("RTH", date)` / `("ON", date)` in New York time (09:30–17:00 ET vs 18:00–09:30 ET) | The repo has *volume-profile sessions*, not session extremes, and no Asian/London/NY split at all. There is a **developing** session high/low (`gold_bot/server.py:755`) but no prior-session or per-session-level tracking. `levels.session_of` must not be relabelled — the risk/RTH logic depends on it; a new module is required. |
| 7 | **HTF POI layer (H4 / H1 / M15 swings, gaps, blocks, session extremes)** | **Not implemented** | Only an EMA trend read per timeframe: `gold_bot/consensus.py:66` `_aggregate()`, `:94` `_timeframe_trend()` | `_aggregate` is the right primitive (it refuses incomplete buckets) but it is used for 15m/60m EMA context only. No POI registry, no mitigation state, no per-TF swing/gap detection. |
| 8 | **Location gate ("at/after the sweep, at the POI")** | **Not implemented** | `structure.read()` (`:335`) returns the last event in a 240-bar window (`STRUCT_LOOKBACK`) with `bars_ago` | Nothing requires a CHoCH to follow a sweep, to be near a POI, or to be recent. `read()`'s `state` string labels a CHoCH from up to 240 bars ago (it appends "(older)" after 6 bars) — descriptive, not armed. |
| 9 | **Right level: break the swing that produced the most recent high/low** | **Not implemented** | `_breaks()` breaks `_last(known, "low")` / `_last(known, "high")` | It breaks the most recent confirmed pivot of that kind, which may be an internal micro-dip. No check that this pivot is the origin of the most recent opposing swing, no minimum pivot strength for the "structural" level, no external-vs-internal test. |
| 10 | **Sweep against a chosen level (HTF/session extreme)** | **Partially implemented** | `structure.py:122` `_sweep()` — wick beyond + close back inside, `SWEEP_MAX_BARS = 3` | Only ever called with the *single* last swing high and last swing low (`read()`, `:391`). Cannot ask "was the prior London low swept?" so it cannot serve a POI-anchored setup. Also requires the level to be intact before the raid window (correct, keep it). |
| 11 | **Retest zone / invalidation / opposing-liquidity target per setup** | **Not implemented** | `consensus._structure_plan()` (`:113`) anchors SL/TP to swing structure for the 7-vote consensus | That is a *different* feature: it recomputes a plan from the current consensus side on every poll, has no per-setup identity, and does not track whether its entry zone was retested. No "zone = new FVG or the broken CHoCH level", no "stop beyond the sweep extreme", no "target = nearest opposing liquidity". |
| 12 | Telegram state-change alerts | **Infrastructure implemented, no CHoCH events** | `gold_bot/alerts.py:120` (persisted zone state machine), `gold_bot/consensus_alerts.py:320` (in-memory transitions + cooldown), `gold_bot/live_alerts.py:21` (bar-ordered worker) | The *pattern* exists three times over. `alerts.ALL_ZONE_EVENTS` (`:39`) has no CHoCH/POI events, `live_alerts._MemoryAlerter` deliberately disables persistence, and no module emits a CHoCH transition. |
| 13 | Dashboard surface | **Partial** | `server.py:726` adds `structure` to `/api/consensus`; card at `static/consensus.html:106-125`; overlays in `static/trade_chart_helpers.js:787-1020`; SMC gauge `static/zone_visuals.js:75-330` | Shows events/sweeps/FVGs/OBs and a 4-stage readiness gauge. No state chip, no POI/sweep/CHoCH/entry-zone block, no setup invalidation or expiry. |

### What this means in one sentence

`structure.py` answers *"what did the closed bars just do?"*. The rule in the
request asks *"is there currently an armed reversal setup, and how far through
its lifecycle is it?"*. The second question needs memory, sequencing and
priority that today's stateless read deliberately does not have.

---

## 2. Data availability — the hard constraint nobody notices

> Update 2026-12-23: the bridge now sends 4,000 bars by default (cap 5,000),
> for the Manual Guide's H4 check only. CHoCH still reads the last 1,200
> (`consensus.SIGNAL_BARS`), so the numbers below still hold for it.

The bridge sends **M5 only** (plus optional M1) and the server enforces it:

* `mt5/GoldReadOnlyBridge.mq5:104` `CopyRates(InpSymbol, PERIOD_M5, 1, count, …)`,
  `InpBarsToSend = 1200` (input capped at 1500, `:65`),
  optional M1 at `:155` (`InpM1BarsToSend = 180`, max 500).
* `gold_bot/server.py:582` and `:601` reject any `timeframe != "M5"` and cap the payload at 1500 bars.

Gold trades ~23 h/day ≈ 276 M5 bars/day, so the payload is a **rolling ~4.3
days** (5.4 days at the 1500 cap):

| Timeframe | Bars derivable from 1200 M5 | Enough for `swings(strength=3)` + POIs? |
|---|---|---|
| M15 | ~417 | Yes |
| H1 | ~104 | Yes, but shallow (≈4 days of hourly structure) |
| H4 | **~26** (≈32 at the 1500 cap) | **No.** `structure.read` needs `6 + 2×strength + 1 = 13` bars just to start, and a usable external-swing/FVG/OB read wants 40+. |

Consequences, decided now rather than discovered later:

1. **M15 and H1 POIs are buildable today** by aggregating M5 with
   `consensus._aggregate` (which refuses incomplete buckets — reuse it, do not
   re-implement bucketing).
2. **H4 POIs are not available from the current payload.** Do not fake them by
   stretching 26 bars. Either (a) scope v1 to M15/H1 and say so, or (b) ship the
   optional additive bridge change in §7. Recommend (a) first.
3. M1 is **3 hours** of history — usable only to *confirm* an M5 sweep/CHoCH, not
   to host a lifecycle. Recommend running the state machine on M5, with M15/H1
   as the POI timeframes ("LTF" = M5, matching the existing live-alert cadence).
4. Everything stays derived from the authenticated snapshot; no CSV/replay
   fallback is introduced (matches README's live-only rule).

---

## 3. Proposed module

New, additive, pure-Python, standard library only:

```
gold_bot/sessions.py   # Asian / London / NY windows + prior-session extremes
gold_bot/poi.py        # HTF POI registry: swings, FVGs, OBs, session extremes
gold_bot/choch.py       # the state machine (pure evaluate + stateful observer)
tests/test_sessions.py, tests/test_poi.py, tests/test_choch.py
```

`structure.py` is **not modified** except for one additive helper
(`external_swings()` / `swing_origin()`); the existing descriptive card, the
0.25×ATR displacement flag, and every current test stay exactly as they are.
That keeps the 4-of-7 majority, the entry-timing gate, `structure_eval`'s
measured FAIL result, and the dashboard semantics untouched.

### 3.1 `sessions.py`

```python
SESSIONS = {
    "asia":    ("Asia/Tokyo",     9 * 60, 18 * 60),   # 00:00–09:00 UTC
    "london":  ("Europe/London",  8 * 60, 17 * 60),   # 07:00/08:00–16:00/17:00 UTC
    "ny":      ("America/New_York", 8 * 60, 17 * 60), # 13:30–22:00 UTC
}

def session_of(ts) -> tuple[str, date] | None      # 'asia'|'london'|'ny', local date
def extremes(bars, upto_index) -> dict             # completed sessions only
```

Rules:

* America/New_York via `zoneinfo`, matching `levels.py`'s DST-safe approach —
  never a fixed UTC offset.
* Overlaps (London/NY 13:30–16:00 UTC) are **shared**: each session's high/low
  is computed over its own window, so an overlap bar contributes to both. Say so
  in the docstring; the alternative (first-match-wins) silently hides the NY high.
* Only **completed** sessions produce a level. A live session's running extreme
  is exposed separately as `developing` and is never used as an arming POI.
* Output: `{"asia": {"high":…, "low":…, "date":…, "bars":…}, "london": …, "ny": …,
  "prior_day": {"high":…, "low":…}, "developing": …}`.
* `levels.session_of` stays untouched — RTH/ON volume profile is a different
  question and its history (CHANGELOG 2026-12-08) is a warning against merging them.

### 3.2 `poi.py`

```python
def build(bars_m5, index, *, timeframes=("M15", "H1"), atr_pad=0.0) -> dict
```

For each timeframe: aggregate **complete** M5 buckets (`consensus._aggregate`),
then run the existing primitives on that series:

* `structure.swings(tf_bars, strength=3)` → HTF swing highs/lows (nearest
  unswept ones only; a swing closed through is not a POI).
* `structure.fvgs(tf_bars, len-1, atr_tf, lookback=80)` → unmitigated gaps,
  each with `side`, `lo`, `hi`, `created_at`, `age_bars`.
* `structure.order_blocks(tf_bars, events_tf, len-1)` → active OBs.
* `sessions.extremes(...)` → prior Asian/London/NY high/low, prior day H/L.

Normalize every POI to one shape (this is what the state machine consumes):

```json
{"id": "H1|fvg|4062.10|4066.40", "tf": "H1", "kind": "fvg",
 "side": "bullish", "lo": 4062.10, "hi": 4066.40,
 "created_at": "2026-12-17T09:00:00", "age_bars": 11,
 "mitigation": "intact|touched", "distance_atr": 0.4, "priority": 3}
```

* `mitigation` = `touched` once any closed bar traded into the zone, `intact`
  before that; a **closed** bar beyond the far edge deletes the POI (it is
  consumed, not a POI any more).
* `priority` ranks FVG > OB > session extreme > prior-day extreme, then by
  proximity in ATR. Only the best **one** POI per direction is ever armed — this
  is what prevents "price is near something, so the detector is always armed".
* `poi.py` gets `atr_h1`/`atr_m15` from `entries._atr` on the aggregated series
  (never the M5 ATR scaled by √time).

### 3.3 `choch.py` — the state machine

```python
def evaluate(bars_m5, index, *, poi_snapshot=None, ref=None) -> dict
class ChochObserver:                     # holds the live lifecycle
    def observe(self, bars, index, *, status) -> tuple[dict, list[dict]]
    def reset(self, reason: str) -> None
```

`evaluate()` is **pure**: same `(bars[:index+1], index)` → same output, forever.
`ChochObserver` holds the one active setup, the burned-POI set, and
`last_index`; it emits transitions at most once per closed bar.

#### States

```
IDLE ──POI touched near price──▶ POI_TOUCHED ──wick raid + close back inside──▶ SWEPT
     ▲                                    │                                        │
     │                                    │ sweep extreme closed through           │ body close beyond
     │                                    ▼                                        │ external swing + displacement
     └──────────── INVALIDATED ◀───────────┴───────────────────────────────────────▶ CHOCH_CONFIRMED
                                                                                        │
                                                              price returns into zone   │
                                                                                        ▼
                                                                                   RETEST_ZONE ──▶ (terminal: ALERTED / EXPIRED)
```

`IDLE` is also the home of everything not armed. Terminal outcomes are reported
on the transition bar only, then the setup key is burned for that POI (one shot
per level per session, mirroring `alerts.py`'s burned-zone discipline).

#### Transition rules (each rule is one testable predicate)

**→ `POI_TOUCHED`** (arming)

* Best POI per direction from `poi.py`, `mitigation != "consumed"`.
* Latest **closed** M5 bar's `[low, high]` intersects the POI, *or* comes within
  `POI_NEAR_ATR = 0.25 × atr_m5` of it.
* Direction: bullish POI → long setup (demand, expect a low sweep then up-CHoCH);
  bearish POI → short setup. Never both.
* Record and freeze: `poi_id`, zone, `armed_at`, `atr_m5`.
* If price closes beyond the POI's far edge → back to `IDLE` (POI consumed).

**→ `SWEPT`**

* Needs a raid of a level on the *setup side* of the POI: for a long setup, a
  wick below (a) the most recent external swing low, (b) the prior session low,
  or (c) the POI's own low — whichever is nearest and unswept; mirrored for short.
* `bar.low < level` **and** `bar.close > level` (strict close-back-inside).
  Wick-only, no close back inside → not a sweep.
* The level must have been intact before this bar (reuse `_sweep`'s
  `start → first` intactness loop, but against a *chosen level list*, not just
  the last pivot).
* Freeze `sweep.extreme` (the wick) — this becomes the invalidation and never
  moves afterwards.
* Bounded window: the raid must be within `POI_SWEEP_MAX_BARS = 20` of arming.

**→ `CHOCH_CONFIRMED`** — all four checks must pass on the same closed bar;
`checks` is emitted so the dashboard can show *why* it did not fire.

1. **Location** — `0 ≤ choch_index − sweep_index ≤ CHOCH_MAX_BARS (8)` and the
   POI is still un-consumed. Also require that no *opposing* CHoCH printed in
   between (that would mean the sweep was just a continuation).
2. **Right level** — the broken level is the confirmed swing **low that produced
   the most recent confirmed swing high** (long case):
   `low_p = last pivot with kind="low" and index < last_high_pivot.index`,
   `low_p.confirmed_at ≤ choch_index`, and `low_p` must be an *external* low:
   `low_p.price == min(b.low for b in window around low_p ± EXTERNAL_SPAN (6))`.
   Internal micro-dips (which `strength=3` happily labels) fail this check.
3. **Body close** — `close > low_p.price + CLOSE_BUFFER` (long), where
   `CLOSE_BUFFER = max(0.02, 0.05 × atr_m5)`; the bar must close with a
   directional body (`close > open`). Wick-only breaks already fail by
   construction; the buffer stops 1-tick "breaks" from arming.
4. **Displacement** — `body ≥ DISPLACEMENT_STRONG × atr_m5` with
   `DISPLACEMENT_STRONG = 1.2` (configurable 1.2–1.5), **or**
   `body ≥ 0.8 × atr_m5` *and* the three-bar sequence ending on the break bar
   forms an FVG in the breakout direction (`structure.fvgs` on the last 3 bars
   with the break bar as `j`, `min_gap = max(0.05 × atr_m5, MIN_GAP_ABS)`).
   Record `body_atr`, `has_fvg`, and the FVG zone.

Record and freeze: `choch.level`, `choch.close`, `entry_zone` (see below),
`invalidation = sweep.extreme ∓ STOP_BUFFER_ATR (0.15) × atr_m5`.

**→ `RETEST_ZONE`**

* `entry_zone` = the fresh FVG from the CHoCH leg if one exists (preferred), else
  `[choch.level − RETEST_TOL, choch.level + RETEST_TOL]` with
  `RETEST_TOL = 0.10 × atr_m5`.
* Trigger: a closed bar enters the zone and does not close beyond its far edge
  (long: `low ≤ zone.hi` and `close ≥ zone.lo`). One alert per setup.
* Emit the full read-only plan: `zone`, `entry = (lo+hi)/2` **as a reference,
  not a fill**, `stop = invalidation`, `tp1 = nearest opposing liquidity`
  (nearest unswept opposing swing high / prior session high above the zone),
  `r_multiple`, and `tp_fallback = 1.5R/2.5R` when no liquidity level is close.
* Suppress the alert when `r_multiple < MIN_R (1.2)` or when the live spread
  exceeds `0.25 × atr_m5` — same honesty gates the consensus alert uses.

**Invalidation / expiry (from any non-terminal state)**

| Trigger | Reason string |
|---|---|
| Closed beyond the frozen sweep extreme | `closed through the sweep extreme` |
| Opposite external CHoCH before confirmation | `opposite change of character` |
| POI consumed (closed beyond far edge) | `POI consumed` |
| `bars_since_armed > SETUP_MAX_BARS (60)` | `setup expired (5 h)` |
| Feed gap / stale snapshot / restart | `tracking reset; bars unobserved` |
| Newer external CHoCH in the same direction elsewhere | `superseded by a newer setup` |

Mirror everything for the short side; no asymmetric special cases.

#### Constants (single source of truth, all overridable)

| Constant | Default | Why this default |
|---|---|---|
| `POI_TIMEFRAMES` | `("M15","H1")` | H4 is not derivable from the current payload (§2) |
| `POI_NEAR_ATR` | 0.25 | "enter or sit near" without arming a zone a whole ATR away |
| `SWEEP_MAX_BARS` | 3 | reuse `structure.SWEEP_MAX_BARS`; matches the existing sweep card |
| `POI_SWEEP_MAX_BARS` | 20 | a raid 2 h after arming is a different story |
| `CHOCH_MAX_BARS` | 8 | "immediately after" ≈ 40 min on M5 |
| `DISPLACEMENT_STRONG` | 1.2 | bottom of the requested 1.2–1.5 band |
| `EXTERNAL_SPAN` | 6 | 30 min each side for the external-swing test |
| `CLOSE_BUFFER` | `max(0.02, 0.05×ATR)` | one-tick breaks are not character changes |
| `STOP_BUFFER_ATR` | 0.15 | beyond the wick, not on it |
| `RETEST_TOL` | 0.10 × ATR | zone must be touchable, not a hairline |
| `MIN_R` | 1.2 | below this the setup is not worth a notification |
| `SETUP_MAX_BARS` | 60 | 5 h; older than that the POI story is stale |
| `SPREAD_MAX_ATR` | 0.25 | identical to `consensus.entry_timing` |

---

## 4. Non-repainting contract

The rule "confirmed closed bars only, no lookahead" is already the house style;
this module must be *provably* the same. Commit to these, and test each:

1. **Closed bars only.** `server.consensus()` passes `self.live_bars` (bridge
   starts at shift 1, `GoldReadOnlyBridge.mq5:104`). Never read `shift 0`.
2. **Anchored reads.** `evaluate()` takes an explicit `index` and touches
   nothing after it. Test: mutate every bar after `index` to absurd values and
   assert the output is byte-identical — the same test that guards
   `structure.read` (`tests/test_structure.py:50`).
3. **Pivots exist only after `confirmed_at`,** `_breaks`-style. Any new
   `external_swings()` must return `confirmed_at` and callers must compare
   against the evaluation index, never "the last element".
4. **Completed HTF buckets only.** Reuse `consensus._aggregate`; a forming H1
   candle must never become a POI (the function already refuses mismatched
   constituent timestamps).
5. **Frozen history.** Once a state is entered, its levels (`sweep.extreme`,
   `choch.level`, `entry_zone`) are copied, not recomputed from a wider window.
   Recompute-with-more-history is the classic repaint.
6. **One evaluation per bar index.** `ChochObserver.last_index` guard plus the
   server's existing monotonic check (`server.py:655`, older snapshots rejected)
   means polling `/api/consensus` ten times a minute cannot emit ten alerts.
7. **No "current price" in the decision.** The quote may only discount/annotate
   (`distance_atr`, R multiple, spread gate); state transitions read bar closes.
   (A live-tick version of this setup is intraday repainting by definition.)
8. **Restart = reset.** Like `live_alerts._MemoryAlerter`, no catch-up: an
   unobserved sweep cannot be replayed. Report that in the UI instead of guessing.

---

## 5. Dashboard contract

Additive block on `/api/consensus` (nothing existing changes shape):

```json
"choch": {
  "ready": true,
  "state": "SWEPT",
  "direction": "bullish",
  "side": "long",
  "poi": {"id":"H1|fvg|4062.10|4066.40","tf":"H1","kind":"fvg","side":"bullish",
          "lo":4062.10,"hi":4066.40,"mitigation":"touched","age_bars":11,
          "distance_atr":0.31},
  "sweep": {"level":4058.20,"extreme":4056.90,"source":"prior_london_low",
            "bar_time":"2026-12-17T10:05:00","bars_ago":2},
  "choch": {"level":4064.80,"close":4066.10,"body_atr":1.42,"has_fvg":true,
            "bars_after_sweep":3,"confirmed_at":"2026-12-17T10:25:00"},
  "entry_zone": {"kind":"fvg","lo":4064.80,"hi":4066.40,"mid":4065.60,
                 "retest":"waiting|inside|held"},
  "invalidation": {"price":4056.75,"basis":"sweep extreme − 0.15×ATR"},
  "targets": [{"price":4072.30,"basis":"opposing swing high","r":1.8}],
  "checks": {"location":true,"right_level":true,"body_close":true,"displacement":true},
  "missing": ["waiting for a closed M5 retest into 4064.80–4066.40"],
  "atr_m5":2.10,"atr_h1":6.80,
  "hint":"Read-only: a confirmed CHoCH is a hypothesis that character changed, not an order.",
  "time":"2026-12-17T10:30:00","index":1234
}
```

Unavailable/not-ready (cold start, stale feed, thin HTF history) returns
`{"ready": false, "state": "IDLE", "reason": "…"}` — the card says so and goes
grey; never a silent blank and never a fallback to CSV.

UI (new card beside the existing structure card, `static/consensus.html` +
`consensus.js`; reuse `.struct-*` classes and `ui_helpers.js`):

* 5-step state chip: `IDLE → POI → SWEPT → CHoCH → RETEST`, current step
  highlighted, completed steps ticked — visually consistent with the existing
  SMC gauge (`zone_visuals.js:263`), which stays as-is.
* Lines: POI (tf · kind · zone · age), Sweep (level · extreme · source),
  CHoCH (level · close · body×ATR · FVG yes/no), Entry zone, Invalidation,
  Target(s) with R, and a four-tick `checks` row so a near-miss is explainable.
* Fixed footer, not a tooltip: *"Read-only state machine on closed M5 bars.
  Not a signal, not trade approval, no order is placed. Excluded from the 4-of-7
  majority and from the entry-timing gate."*
* Chart (`trade_chart_helpers.js`): POI rectangle (dashed, low opacity), sweep
  marker with the raided level, CHoCH level line, entry zone fill, SL/TP dashed
  lines with price labels — all inside the existing `show.structure` layer toggle
  so users can hide the group.

---

## 6. Telegram alerts

Reuse `alerts.Alerter` + `notify.Telegram` (HTML, `tg.stamp`, redaction, silent
flag). Do **not** put CHoCH into the 7-vote consensus alerter — different
lifecycle, different cooldown, different message.

New events, appended to `alerts.ALL_ZONE_EVENTS` so
`GOLD_ZONE_TELEGRAM_EVENTS` can select them without a parser change:

| Event | Default push? | Noise |
|---|---|---|
| `CHOCH_POI_TOUCHED` | no (dashboard only) | high frequency by design |
| `CHOCH_SWEPT` | silent push (opt-in) | 1 per setup |
| `CHOCH_CONFIRMED` | **buzz** | 1 per setup |
| `CHOCH_RETEST` | **buzz** | 1 per setup |
| `CHOCH_INVALID` | buzz only if `CONFIRMED`/`RETEST` had been sent | 1 per setup |

Flags: `GOLD_CHOCH_ALERTS=1` (master, off by default like
`GOLD_LIVE_ALERTS`), `GOLD_CHOCH_MIN_R=1.2`,
`GOLD_CHOCH_DISPLACEMENT_ATR=1.2`, and the existing
`GOLD_ZONE_TELEGRAM_EVENTS` for per-event selection.

Example `CHOCH_CONFIRMED` (illustrative numbers, not live data):

```
🚨 CHoCH CONFIRMED · 🟢 BUY · XAU/USD
POI   H1 bullish FVG 4062.10–4066.40 (touched, 11 bars old)
Sweep prior London low 4058.20 → wick 4056.90, closed back inside
CHoCH closed above 4064.80 (swing low that made the last high)
Body 1.42× ATR · fresh bullish FVG 4064.80–4066.40
Entry zone 4064.80–4066.40 · invalid < 4056.75 (sweep extreme − 0.15×ATR)
Target 4072.30 (opposing swing high, 1.8R) · ATR(M5) 2.10 · spread 0.22
Location ✓  Right level ✓  Body close ✓  Displacement ✓
Read-only. Not trade approval; no order placed or modified. Verify risk yourself.
Sent 17 Dec 18:31 MYT · M5 bar opened 17 Dec 18:25 MYT
```

Anti-spam, inherited rather than invented: one message per state per setup,
setup key burned after a terminal state for that session, `CHOCH_CONFIRMED`
suppressed when the previous message was the same setup, and every push passes
the same `send_enabled and tg.enabled` gate as zone alerts.

---

## 7. Read-only / bridge guarantees

* **No EA change is required.** M15/H1 POIs come from M5 aggregation. The EA
  stays at `1.02` and keeps posting closed M5 (+ optional M1) bars.
* **If H4 POIs are ever wanted**, the only acceptable change is additive and
  still read-only: three `CopyRates(..., PERIOD_H4/H1/M15, 1, n, …)` arrays
  serialized into a new `htf_bars` object next to `m1_bars`, same schema, same
  shift-1 rule, same bearer token, same server-side validation, no new
  `WebRequest` target. Explicitly **no** `OrderSend`, `OrderModify`,
  `OrderClose`, `PositionOpen`, `CTrade`, `#include <Trade\Trade.mqh>`, or
  `OnTrade*` handlers — the file must remain grep-clean for those symbols, and
  `selfcheck` should assert it.
* Alternatively raise `InpBarsToSend` to 3000 — rejected: the server caps at
  1500 and the payload grows ~2.5×, for 3000/276 ≈ 10.8 days ≈ 65 H4 bars. That
  is a data-contract change worth its own PR, not a side effect of this feature.
* The state machine itself never touches MT5: it consumes the same in-memory
  snapshot and returns data. No new POST endpoint, no writable path, no account
  values in the new block.

---

## 8. Evidence before it is trusted

The honest harness already exists and already said **no** to plain structure:

> 66 trades, expectancy **+0.06R**, 95% CI **[-0.24, +0.37]**, bootstrap
> P(profitable) 61% → `FAIL: not enough evidence to justify risking money`.
> (`structure_eval` on `data/GOLD_1H.csv`, README "Market structure".)

So this feature ships **default-off, labelled observational**, and gets its own
evaluation before anyone is told it improves signals:

* `gold_bot/choch_eval.py` reusing `engine.Broker` + `validate.edge_report`
  (spread, slippage, split sample, bootstrap), with a **predeclared** UTC
  holdout and `--provenance`, exactly like `structure_eval`.
* Fixtures: `data/GOLD_1H.csv` (11,312 bars ≈ 2 years) is the only honest
  candidate — but the rule is M5-shaped, so the H1 run is a proxy. The bundled
  `data/GOLD_M5.csv` (2,927 bars, **zero spread**) remains rejected as evidence
  by design; the real test needs the prospective capture
  (`data/research_capture/`, ≥120 days) or a broker M5 export with observed
  spread.
* Acceptance is not "positive backtest". It is: sample ≥ 30 holdout trades,
  CI lower bound > 0, both chronological halves the same sign, and 2× cost
  stress still positive. Anything less = keep it as context.

---

## 9. Phased plan (small PRs, each independently testable)

| PR | Scope | Tests / acceptance |
|---|---|---|
| **A** | `sessions.py`: Asian/London/NY windows, prior-session + prior-day extremes, completed-session-only rule | DST boundary (US/EU switch), overlap bars counted in both, running session never returned as a level, weekend/halt buckets skipped |
| **B** | `structure.external_swings()` + `swing_origin()` (additive; no behaviour change) | internal micro-dip is *not* external; origin-of-last-high is selected; anchoring test |
| **C** | `poi.py`: per-TF aggregation, FVG/OB/session/prior-day POIs, mitigation + priority | no POI from an incomplete bucket; consumed POI disappears; only one armed POI per direction |
| **D** | `choch.py`: pure `evaluate()` + `ChochObserver`, all 13 constants | 4 unit tests, one per failing check; full happy path in ≤ 8 bars; wick-only break rejected; body 0.9×ATR without FVG rejected; invalidation/expiry; anchoring test; observer emits once per index |
| **E** | Server + dashboard: `choch` block in `/api/consensus`, card, chart overlays, `zone_visuals` stepper | `test_server` payload shape, JS node tests, card shows `ready:false` reason on a cold feed |
| **F** | Telegram: 5 events, env flags, formatting, burned-set cooldown | message snapshot tests, silent-vs-buzz matrix, no send when `GOLD_CHOCH_ALERTS` unset |
| **G** | `choch_eval.py` + docs + predeclared holdout | harness refuses missing spread / short sample; prints FAIL honestly |
| **H** *(optional)* | bridge `1.03` additive `htf_bars` (H4 POIs) | MetaEditor 0 errors, no trade symbols, live ingest rejects malformed arrays without touching M5 |

Order matters: A–D are pure functions with no UI, so the risky part (the state
machine) is proven before anything can be mistaken for a signal.

---

## 10. Residual questions (after wiring)

1. **Where did the card land?** Its own card directly below the structure card,
   reusing `.struct-*` classes; the SMC gauge and its vote are untouched.
2. **Does `CHOCH_CONFIRMED` also need the prior-value zone overlap note?**
   `consensus_alerts._zone_confluence()` already does this for the 7-vote path;
   reusing it is a one-line call if you want it in the CHoCH message. Not wired —
   the CHoCH message stands on its own numbers.
3. **Alert volume.** `GOLD_CHOCH_ALERTS` ships at `0`. Turn it on only after a
   week of comparing dashboard states with what actually printed. If it is too
   chatty, raise `MIN_R` before widening the POI list.
4. **Does the card need chart overlays?** Deliberately not in v1: the entry zone,
   invalidation and TP1 are on the card and in the alert text, so the chart stays
   the 7-vote picture. Adding `chochChartLevels()` is a small change if the
   drawing helps more than it clutters.
5. **Does the CHoCH block affect any decision?** No. It is excluded from the
   vote count, the risk gate and the entry timing, exactly like `structure`. The
   EA never sees it.
