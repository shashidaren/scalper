# Prospective MT5 market-data capture

Because XM's connected terminal returned no ticks for the tested August weekday, this capture starts **from deployment onward**; it cannot reconstruct past spreads. The existing read-only `GoldReadOnlyBridge` POSTs a current Bid/Ask quote and closed M5 bars every polling interval. The server now appends fresh quote samples and newly closed M5 OHLCV bars to local JSONL files under `data/research_capture/`. It stores market data only—no account snapshot, IDs, bearer token, orders, or position data. Storage is gitignored.

The capture starts at the five-minute bucket containing its first fresh quote. Stale quotes (>120 seconds), zero-spread quotes, repeated quote snapshots, and bars older than the capture start are not used. On restart it resumes from its local state; bars with no matching valid quote sample remain missing rather than having guessed spreads filled in. `/api/mt5/status` includes the local capture path, start time, latest bar, and any capture error.

After capture, export a canonical M5 CSV with:

```bash
python3 -m gold_bot.research_capture
```

This writes `data/GOLD_M5_CAPTURED.csv`, using the median of fresh sampled Bid/Ask spreads in each M5 bucket. Bars without a valid spread sample are omitted, never imputed. The source records are preserved. This is **30-second sampled quote data, not a complete tick tape**; it cannot resolve intrabar price path or exact fills. Treat the resulting evaluation as a cost-aware approximation and review the coverage/gap audit before interpreting it.

The existing evaluator requires at least 60 calendar days before the predeclared holdout, 60 holdout days, and 30 holdout trades. In practice, leave at least 120 days of stable capture before expecting a meaningful screen. Keep MT5 connected, the read-only bridge running, and the server's `data/` volume persistent/backed up. Any gaps, bridge downtime, broker DST transitions, or server restarts must be checked before using a CSV.
