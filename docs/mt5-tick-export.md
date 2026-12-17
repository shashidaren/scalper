# Read-only MT5 historical tick export

`mt5/ExportHistoricalTicks.mq5` is a standalone MQL5 **script**, not an EA. It calls `CopyTicksRange` for the selected broker symbol and writes valid Bid/Ask quote ticks (plus epoch milliseconds, Last, volume and flags) to CSV. It contains no trade/order/position calls. The output timestamp column is epoch milliseconds; it is not a formatted/local-time string.

## Run it in the connected MT5 desktop

1. In MT5 choose **File → Open Data Folder**. Open `MQL5/Scripts` and copy `ExportHistoricalTicks.mq5` there.
2. Open MetaEditor (F4), locate the script under Scripts, open it and compile (F7). Resolve any compile errors before running; keep the log available if the installed MT5 build reports an API incompatibility.
3. Return to MT5 and refresh **Navigator → Scripts**. Run `ExportHistoricalTicks` on a chart; no trading actions are performed.
4. In the inputs, set `InpSymbol` to the exact XM symbol used by the chart (for example `GOLD`, only if that is the exact symbol), and set the requested UTC start/end. Set a distinctive `.csv` output filename. The default four-month dates are examples and should be changed as needed.
5. The script writes to MT5's shared `Common\Files` folder. It prints the full path, exported-row count, date range and any failure/cap warning in the **Experts** tab. If it stops at `InpMaxTicks`, raise the cap and rerun with a new filename; a capped or failed file is incomplete and must not be analyzed as complete.
6. Check that the file has rows spanning the requested interval. Broker history availability varies by symbol/server; zero rows or a shorter range means XM did not provide that requested history to this terminal. Preserve the original CSV unchanged when transferring it to the research host.

The input date values must be entered as UTC. Check XM's server/history timezone and compare exported epoch timestamps with known MT5 chart times before combining files. The exporter requests quote-information ticks in hourly chunks to limit memory use; it does not guarantee uninterrupted broker history. Gaps, empty periods, invalid quotes, and any incomplete export must be audited before research. The raw tick CSV is **not** directly accepted by `consensus_eval`; a separate validated conversion/replay step is needed. Do not substitute estimated spreads for missing Bid/Ask data.

## Export M5 bars to diagnose alert timestamps

`mt5/ExportM5Bars.mq5` exports the most recent closed M5 bars from the same MT5 terminal. It writes both the raw broker/server bar time and the UTC-normalized time, plus OHLC, tick volume, spread points, symbol point size, and the offset used. The conversion uses the same current `TimeTradeServer() - TimeGMT()` calculation as `GoldReadOnlyBridge`; it does not infer historical offsets, so use it for recent bars that do not cross a broker DST change.

Copy the script into the terminal's active `MQL5/Scripts` folder, compile it in MetaEditor, then run it on the exact broker GOLD symbol. The default exports the latest 200 **closed** M5 bars to `gold_m5_diag.csv` in MT5's shared `Common\\Files` folder. The Experts log prints the first/last server and UTC timestamps, offset, row count, and file path. `bar_utc_time` is the candle's open time; its M5 close is five minutes later.
