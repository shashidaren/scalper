# Regime gate — where we are

Last updated 2026-12-09. Branch `arena/7f6339c1-scalper`, draft PR #158.
Nothing here is deployed to the live app on port 8080.

## Done and verified on live data

- Five checks evaluated fail-closed: spread, news, session, volatility, regime.
- Broker session sharing, so the normal daily break and weekend are no longer
  treated as missing history.
- Spread rule: absolute cap 75 points *and* 1.5x the 20-bar median.
- News rule: named majors only (CPI, PPI, NFP, FOMC/rate decisions, retail
  sales, Fed Chair).
- Test EA compiled 0 errors / 0 warnings, running on a separate GOLD H1 chart.
- Shadow app on port 8081: four of five checks passed on live data; only ADX
  failed (13.7 vs > 20), which is a real market condition.
- Read-only scoreboard writing samples, exposed on the dashboard, and verified
  to record only genuine conditions (startup and reconnect snapshots skipped).
- 317 Python tests and 5 JS tests pass.

## Waiting on

- [ ] A green light actually occurring on live data (needs ADX above 20 with
      aligned H1/H4 trend). No action needed; watch the dashboard.
- [ ] A few sessions of scoreboard data before judging the thresholds. The
      history was reset after the fixes, so the record starts clean; the first
      honest sample showed only `regime` failing (ADX 13.7 vs > 20).
- [ ] Decide whether the 07:00-17:00 UTC session and ADX 20 are realistic.

## Not done, deliberately

- [ ] Nothing merged into `main`; PR #158 stays a draft.
- [ ] No deployment to the live 8080 app.
- [ ] Telegram not enabled in the test copy; delivery is at-most-once anyway.
- [ ] No order execution anywhere. Sizing (0.01 lot cap, 0.5% equity) is not
      deployed and account risk remains unverified.

## Standing warnings

- GREEN means the five filters agree, not that a trade is approved.
- The two-year strategy evaluation was negative; these filters do not create an
  edge and cannot be assumed to improve results.
- Provider event names and importance labels can change without notice.
- Broker session metadata can omit holidays and exceptional closures.
