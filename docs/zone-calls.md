# Buy/sell zone calls — the two-step lifecycle tab

> **Signals are off by default** (since 2026-12-22): the tab shows zones for
> reference only. Everything below describes `GOLD_SIGNALS=1`, which
> `scripts/restart_engine.sh` sets since 2026-12-23 (owner's request). Why they
> were off: [research-notes.md](research-notes.md).

`/zones` turns the dashboard's existing zone machinery into the cadence a
premium-channel trader (the example in the feature request was a CallistoFx
"Looking for SELLS pay attention … Wait for the SELL NOW text" call) uses:

1. **PAY ATTENTION** — a zone range is armed and price has not tapped it yet.
   The tab shows the range and says, in so many words, *do not act yet*.
2. **IN ZONE — WAIT FOR CONFIRMATION** — a closed M5 bar tapped the zone.
   The tap alone is never a call.
3. **BUY NOW / SELL NOW** — a *later* closed M5 bar rejected the zone
   (wicked through its level, closed strongly back across it) **and** live
   price is still inside the tightened entry range, with the spread
   acceptable. Only then does the banner light up, with the entry range,
   SL and TP1/TP2/TP3 — the second message of the two-step call.
4. **No new entry** — once price has run more than 0.5 × ATR past the entry
   range (**MISSED — DO NOT CHASE**) or has traded TP1 (**TP1 ALREADY
   TRADED**), the call is closed to new entries, even if price comes back
   into the range. It is over once the stop trades or the feed gaps, and it
   expires with the 12-bar action window. The tab says so instead of letting
   you chase a run entry at worse prices.

**Buy and sell pointing at each other.** A BUY is not called if a SELL zone
above it has confirmed too, and a SELL is not called if a BUY zone below it
has. The other call counts if it confirmed within the hour (12 bars) before,
or at any time after, whether or not it ever showed NOW. It does not count if
it was already stopped, broken or timed out when this one confirmed. The page
says **NO BUY — SELL ALSO CONFIRMED**, and that call stays closed. A NOW
already on screen is withdrawn the same way; this does not close a trade you
have taken. Each zone used to be judged alone: on 22 Dec a sell zone confirmed
too late to enter, the page then called a buy below it, and the buy stopped
out. On the bundled 2–16 December bars the rule removes only 2 calls, both
losers, which is too few to show it helps.

**Two zones waiting.** With a buy zone and a sell zone both waiting (neither
confirmed), the banner shows both, higher first, under **WAIT — NO CALL YET**
and takes no side; the chart shades both. The headline zone is the one price is
in or nearest, so showing only that one made the message flip between BUY and
SELL as price moved between them. The confluence checks cover one zone and say
which.

There is no validated edge behind this any more than behind the dashboard's
other rules. It is a *presentation and discipline* layer over levels the
bot already computes: it exists so the sequence "zone first, confirmation
second, chase never" is the thing you look at, instead of entry/stop/target
numbers scattered across three cards.

## Rules (the whole definition, in `gold_bot/zone_calls.py`)

Zones (closed M5 bars only, frozen at formation; when two sources describe
the same ground it is listed once, and a dead or spent zone never hides a
live one):

| Priority | Source | What it is |
|---|---|---|
| 3 | prior-value guide | Previous VAL/VAH ± 0.25 ATR, LVN dip/rip zones, acceptance retests — with the guide's own stop/targets as of the confirming bar |
| 2 | M5 order blocks | Last opposing candle before a displaced BOS/CHoCH (`structure.order_blocks`) |
| 1 | M5 FVGs | Three-bar imbalances (`structure.gap_at`), size floor from the ATR of the bar that completed them |

A prior-value zone keeps the edges it had when the guide first offered it that
session: it arms once for the overnight session and again for the New York
day, instead of changing width with every new ATR. If the guide stops offering
a zone, the zone is dropped; a call already confirmed on it stays visible as
**stand aside** and cannot be entered while withdrawn.

Lifecycle per zone:

- **Tap** — first closed bar after formation overlapping the zone without
  closing through its far edge.
- **Confirmation** — a later bar that still touches the zone, wicks through
  the zone level, and closes back across it: close on the trade side of
  open, in the upper (buy) / lower (sell) 40% of its range. The tap bar
  itself can never confirm.
- **Invalidation** — any closed bar closing through the far edge, before or
  after confirmation; after confirmation also the stop trading (closed bar,
  or the live bid for a buy / ask for a sell).
- **FVG fill** — a gap filled before confirmation ends the zone, unless the
  bar that filled it is also the rejection close.
- **No new entry** — after confirmation, TP1 trading or price running more
  than 0.5 × ATR past the entry range, on a closed bar or the live quote. A
  live touch counts even if the bar closes back; it is remembered until the
  server restarts.
- **Opposed** — no new entry once a call the other way, toward this one, has
  also confirmed (see above).
- **Expiry** — no tap within 72 bars (6 h); no confirmation within 12 bars
  (1 h) of the tap; confirmation older than 12 bars.
- **Gap reset** — any non-5-minute M5 spacing while the zone or call is live.

Plan, frozen at the confirmation close (nothing moves afterwards; the server
keeps it in memory, so an old swing leaving the bridge's bar window cannot move
a target. A restart rebuilds it from the bars it then has):

- **Entry range** — inner 60% of the zone (20% trimmed per edge), the
  equivalent of Callisto's tighter "SELL RANGE". Reference entry is the
  zone midpoint; a real fill would be at the live bid/ask plus spread and
  slippage, which the dashboard cannot know.
- **Stop** — guide stop when the zone came from the guide, else beyond the
  far edge by `max($0.10, 0.15 × ATR)`. Plans whose risk is under
  0.5 × ATR (noise) or over 3.5 × ATR (undisciplined) are rejected with
  reasons shown, never silently widened.
- **TP1/TP2/TP3** — nearest guide levels / opposing confirmed swings that
  pay ≥ 0.8R / 1.3R / 2.0R, else labelled 1.0R / 1.5R / 2.0R projections.
  Projections are arithmetic, not observed levels, and are labelled as such.

Confluence shown beside every call (not gates that silence the call, but
shown so a fade against the higher timeframe is impossible to miss):
H1 bias (`trend_1h` from complete ×60 buckets), M15/M5 structure vote,
the 4-of-7 consensus majority, spread ≤ 0.25 × ATR, confirmation, and
live price inside the entry range. Account-risk verification is **always**
false — the bridge cannot verify equity, exposure or contract rules — so a
NOW headline means "zone confirmed, price in range", never "approved".

## Compare with another trader's zones

Open **Compare zones** (`/compare`). Enter when he posted it (Malaysia time), buy
or sell, and the low and high. The chart draws his zone in yellow over the zones
this page had at that moment. Faded candles came after his message. It reaches as
far back as the candles the EA sends: about two weeks with 4,000 bars.

Below it, your list counts the overlaps and how many luck alone would give. The
list stays in that browser; the server saves nothing. Add every zone he posts,
not only the good ones. An overlap means the two agree, not that the zone works.

For older times, run this on the server with one quoted note per zone:

```bash
python3 -m gold_bot.zone_compare "2026-12-23 14:30 buy 3598-3600.5"
```

It prints the same comparison from the recorded prices, if they were being
recorded at that time.

## Which timeframes, and why

- **H1/M15 — bias.** Complete, gap-free aggregated buckets (the same
  `consensus._timeframe_trend` read the guide uses; H1 needs 50 buckets).
  H4 is not used: the calls read the last 1,200 M5 bars, too few for a stable
  H4 read. (The Manual Guide tab reads a longer window for its H4 check.)
- **Prior day + M5 — location.** Where value was accepted/traded before.
- **M5 closed bar — trigger.** The only trigger timeframe. The forming
  candle and intrabar ticks never confirm (that wait is the point).
- **M1 — context only**, if the bridge sends it. It never arms, taps, or
  confirms a zone call, matching the rest of the dashboard.

## Surface

- Backend: `gold_bot/zone_calls.py` — pure `evaluate()`/`walk_candidate()`/
  `build_plan()`, fail-closed `disabled_status()`, kill switch
  `GOLD_ZONE_CALLS=0` (environment or `.env`; it stops the tab and the
  journal). The server keeps one `CallMemory` for both, so they agree on
  which calls are still enterable.
- Payload: additive `zone_calls` block in `/api/consensus` (withheld —
  `state: STALE` — when the feed is stale; `ready: false` with no live
  feed). Errors fall back without touching other blocks.
- Tab: `/zones` (`zone_calls.html` + `zone_calls.js`, view model
  `zoneCallModel` in `zone_visuals.js`): pulsing NOW banner (respecting
  `prefers-reduced-motion`), the 3-step strip, a copyable Callisto-style
  call text block, the frozen plan, live progress in R (distance to TP1
  and SL from the live mid, targets-touched flags, "past SL" warning),
  confluence checks, the running chart (below), and the existing shared beep (one confirmation ping on the fresh
  transition into NOW, 60 s cooldown, never on page load; after a reload the
  first click on the page arms the sound). If the server does not answer
  within 8 s, or returns an error, the page withdraws the banner and plan and
  shows **DASHBOARD UNAVAILABLE** until it gets a fresh answer.
- Price age: the banner shows how long ago MT5 sent the price. A NOW becomes
  **WAIT · PRICE IS OLD** when that is over 45 s, or when the page has not
  heard from the server for 10 s (a background tab or locked phone). The page
  asks again as soon as it is visible.

### The running chart

At the top of `/zones` (`zone_chart.js`): 5-minute candles, about 18 hours on a
wide screen and about 6 on a phone, in Malaysia time. It draws every zone still in
play, up to six, buy green and sell red. Dashed is waiting, solid has been touched
or confirmed, grey is closed to new entries. Each label gives the distance from the
middle of bid and ask. A zone too far to draw is named at the edge with an arrow.
The list below has the same zones with their type, when they formed and whether
they go with the 1-hour trend. Stop and targets show only while a call is open.

The last candle is `forming` in `/api/consensus`: the bids MT5 has sent since it
opened, plus any closed M1 candles inside it. It is for drawing only; zones and
calls read closed candles. Without M1 candles its high and low can miss a spike
between two prices. When the price is old the zones are hidden and the candles
stay.

### Telegram alert

With `GOLD_LIVE_ALERTS=1` and Telegram credentials, the server reads every
MT5 snapshot (not only new bars) and sends **one message per call** the first
time it shows BUY NOW or SELL NOW: range, SL, TPs, bid/ask and the zone type.
It is the same read the tab shows, so it works with the browser closed.
Calls already sent are saved in `data/zone_call_alerts.json`, so a restart
does not send one twice; a failed send is retried while the call is still NOW.
`GOLD_ZONE_CALL_ALERTS=0` turns it off; `GOLD_ZONE_CALLS=0` turns off
everything zone-call. `zone_call_alerts` in `/api/live-alerts` shows whether it
is on, how many were sent and the last error.

The price can leave the range between the push and your click, so check MT5
first: the message is a prompt to look, not an order.

### "Can I just click BUY/SELL on NOW?"

Yes — that is the intended execution, with three conditions. The dashboard
is read-only and has no trade buttons (and never will); the click happens in
MT5. On a NOW banner, don't obsess over the exact entry tick: NOW only
displays while live price is inside the entry range, and a market fill
anywhere inside that range is the trade (the printed reference entry is
the zone midpoint, a yardstick for R — not a price you must hit). The
exact tick matters far less than zone + confirmation + stop. But:

1. **Still in range at the click.** Gold can leave the range between the
   page's 3 s poll and your fill. If your fill lands outside the entry
   range, treat the trade as missed — do not chase it further in and do
   not average down to "improve" the entry.
2. **SL/TPs on immediately.** Set the printed stop (beyond the far edge)
   and targets in MT5 right after filling; a naked position while you go
   back to the dashboard to read numbers is unprotected risk.
3. **Size from the stop distance, every time.** Ounces ≈
   risk-$ ÷ (entry − stop distance). The same $ risk with a wider stop is
   a smaller position — that arithmetic, not the entry tick, is what
   keeps one bad zone from becoming a bad day. The dashboard never
   verifies this for your account.

Conversely, before NOW (PAY ATTENTION / IN ZONE) the answer is simply:
do not click. The zone watch exists to stop early entries, and the
MISSED state exists to stop late ones.

### TP / partial-close / breakeven ladder

The plan card carries a management ladder generated from the frozen plan
(`tpLadderModel` in `zone_visuals.js`), parameterised by the trader's own
broker inputs — volume (default **0.08** lot), lot step (0.01), contract
size (100 oz/lot), and an optional max-risk-$ budget, remembered on the
device. The default split of the position is TP1 37.5% / TP2 25% / TP3
25% (step-rounded: 0.03 / 0.02 / 0.02 at 0.08) with the remainder as a
trailing runner. Stop progression: printed SL at entry → **BE + buffer**
after TP1 → **TP1 level** after TP2 → **TP2 level** after TP3 → runner
trails behind the last confirmed swing, never looser than the lock. The
BE buffer is `max(live spread, 5% × M5 ATR, $0.10)` around the reference
entry — in MT5 it must be applied around the trader's *actual fill*.
Estimated P/L per partial is shown at the reference entry (before
swaps/fees), with touched stages ticked from the server's target-touch
tracking and the next stage highlighted. If the full-position stop risk
at the chosen volume (`distance × volume × oz/lot`) exceeds the entered
risk budget, the ladder warns and suggests the largest step-rounded
volume that fits — or says to skip the setup when even one step is too
much. On a netting account the same ladder is executed as partial closes
on the single merged position. This is display arithmetic only: no order,
SL modification, or partial close is ever sent by the dashboard.

### Journal recording (review later)

When journaling is enabled (`GOLD_JOURNAL=1`, the same opt-in as every
other signal), the live-alert worker records the **first BUY/SELL NOW of
each zone candidate exactly once** per server run (source `ZONE_CALL`) in
`data/journal.jsonl` — entry, stop, TP1–TP3, risk, zone kind,
votes and confluence count — and the existing outcome tracker closes it
on later closed bars as TP1 hit / stop hit / 12-bar timeout / unknown
across a feed gap. A SELL is checked at the ask (the bar price plus the
bar's spread). Entries appear on the **Today** tab and in
`python -m gold_bot.journal_report` under `by_source: ZONE_CALL`
(`zone_calls_journal` counts are exposed in `/api/live-alerts`). It
records the *hypothetical* call at the live ask (BUY) or bid (SELL) when NOW
lights, not your MT5 fills; the zone's middle is kept as `plan_entry`. Restarts do not replay unobserved NOWs.

With journaling and Telegram both on, the journal also sends its own
open/close messages for these entries, after the NOW message above.

Still **not** wired: no paper-simulator entries, no votes, no entry-timing
changes, no orders of any kind. If this presentation earns its keep, the honest next step is
a `zone_calls_eval`-style replay screen (like `london_zone_eval`) that
replays exactly the detector above with costs, plus the journal's
forward record — until then, treat every call as an unvalidated hypothesis.
