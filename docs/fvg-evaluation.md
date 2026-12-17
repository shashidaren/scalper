# FVG confluence research tag

`python -m gold_bot.consensus_eval` now prints an additional **FVG CONTEXT** breakdown for the baseline holdout. It does not change the consensus, entry timing, trade selection, stop, target, risk, or fills.

A signal is tagged only when, at its decision-bar close, the shared structure detector finds an **unfilled bullish FVG touched by the signal candle for a long**, or an **unfilled bearish FVG touched by the signal candle for a short**. The detector uses only bars through that decision index and its existing minimum-gap rules. The breakdown compares outcomes for the same baseline trades with and without this tag, reporting coverage, sample count, expectancy in R with a 95% confidence interval, and win rate.

This is an observational slice—not a backtest of an FVG filter and not causal evidence. FVG-tagged signals may differ systematically from untagged ones, and the tag may overlap with other price-action rules. Treat small subgroup samples and wide confidence intervals as inconclusive. Do not use this output to alter live signals or justify real-money trading. Any later candidate rule needs a separately predeclared filter, costs, adequate sample sizes, fresh chronological holdout, and paper forward-testing.
