# FIFO and ORB friend compatibility

Only ORB/VWAP/Supertrend FIFO and gap-only ORB are compared. Open Volatile,
Opt B and Opt C2 are outside this comparison.

## Local profiles

| Rule | FIFO | Gap-only ORB |
| --- | --- | --- |
| Selection | First five distinct qualifying stocks | Two positive and two negative opening gaps |
| Indicator history | Initialize each session | Initialize each session |
| Simultaneous signals | Configured universe order | Configured universe order |
| Budget | Capital split into five slots | Full configured budget per stock, as in the reference bot |

Both use 15-minute candles, a 15-minute opening range, Supertrend 8/2,
ORB/VWAP/Supertrend confirmation and next-open entries. The source-default
0.7% target is a declared assumption, not a recovered historical setting.
December 8 target exits suggest a lower runtime target; fills alone cannot
establish its exact value.

New backtests default to `entryFillMode=next_open`: a completed signal
queues an entry at the following candle's opening price, with stop and target
anchored to that fill and cutoff exits at the 15:15 open. Signal-candle OCL3,
HLC3 and close fills remain explicit legacy options for reproducing the HTML
simulator; they are not post-confirmation execution prices. Existing saved
configs retain their recorded mode. This backtest correction preserves the
existing next-open execution behavior of the production paper runner.

Session initialization matches all 132 exported indicator observations within
rounding precision. It is now an explicit strategy setting; raw prior-session
candles remain available for gap ranking. Older saved configurations without
new settings retain carry-history, alphabetical ties and equal-slot defaults.
The alternate modes remain selectable in the dashboard.

The reference gap budget is per stock, not a combined open-position account cap.
Default configured capital remains INR 100,000. The audit-only
--reference-budget option reconstructs equivalent effective budgets (FIFO
500,000 split five ways; gap ORB 100,000 per stock) explaining observed quantities.
These are scenario assumptions, not verified original account settings.

## Replay and original-ledger comparison

Run from the project environment:

```powershell
.venv/Scripts/python.exe -m scripts.check_intraday2_alignment --evidence artifacts/live-trading/two-day-production-evidence.json --reference 'C:/Users/maman/Downloads/intraday_stock_backtest_trade_simulator_all combined latest (3).html' --friend-audit artifacts/live-trading/friend-two-day-audit.json --reference-budget --output outputs/intraday2-friend-compatibility/saved-universe.json
```

Repeat with --universe-order fallback and a different output path for the HTML's
fallback list. Only stocks with our candles are included; missing fallback
symbols are listed. Neither candidate order is asserted as the unavailable
original dynamic basket. Orders are never fitted to winning trades.

The private evidence is not committed. The checker rejects conflicting
revisions, invalid OHLCV, incomplete regular sessions and unequal calendars.
Identical duplicates are removed. Inputs/config/code are hashed. Actual reference
indicator, scanner and evaluator functions execute independently with mocked
clock, quotes and orders; no HTTP server, broker calls or account writes run.

Every report separates:

1. Engine agreement: symbol, direction, entry time, price, quantity, stop and
   target under identical inputs. Numeric tolerance is 1e-7.
2. Original-ledger reproduction: common stocks/directions, missing/extra stocks,
   and exact timestamp/price/quantity matches. CSV price tolerance is 0.011;
   minute timestamp differences are never normalized away.

The observed-window comparison ends at the last recorded friend exit. It is a
coverage comparison, not evidence that the bot actually stopped then. Manual
exits and tick executions are not reconstructible from minute candles.

Render both result files:

```powershell
.venv/Scripts/python.exe -m scripts.report_intraday2_alignment --report outputs/intraday2-friend-compatibility/saved-universe.json --report outputs/intraday2-friend-compatibility/fallback-universe.json --output outputs/intraday2-friend-compatibility/comparison.html
```

## Remaining limits

The user confirmed the original Python scripts and state manifests are
unavailable. The dynamic universe/order, confirmation toggle, clock offset,
actual target, scan instant and bot stop time therefore remain unknown. The
current HTML is not proof of the historical runtime. A historical mismatch
must remain a mismatch; it cannot be fixed by altering candle prices or choosing
an order to fit the ledger.

All edits are local. Production and saved schedules are unchanged. Enabled
schedules retain saved settings; deployment would need a next-session migration
that preserves historical configs/results.
