# Open Volatile

The original `open-volatile` profile is archived. Current immediate-entry
variants use independent total budgets; see `paper-variants.md`. The reference
profile behavior below is retained for interpreting its historical results.

The `open-volatile` Intraday2 preset implements Strategy 5 from the supplied
combined dashboard (4). Existing ORB/FIFO schedules are unchanged.

Current version 4 behavior is detailed in `friend-v4.md`.

Default selection is top two positive and top two negative quote gaps, with the
volume gate off. The gap basket locks from 09:14:00; entry begins at 09:15.
Direction is frozen at basket selection. Each stock receives the full INR
100,000 configured budget with 5x MIS sizing, matching the generated reference
paper bot. Default target is 1%, adverse-price duration 30 seconds, maximum one
trade per stock/day, entry end 13:00, square-off 15:15 IST. These defaults are
explicit settings, not recovered historical settings of the friend's old run.

## Paper execution

An independent quote loop observes Upstox prices with a 250-millisecond idle interval,
subject to request latency. Entries and exits use observed LTP, not candle
averages or reconstructed ticks. Targets have priority over reversal exits;
square-off takes priority at 15:15. A reversal timer starts below entry for a
buy, or above entry for a sell, and clears on recovery. State, basket, daily
counts, timers, quote evidence and fills persist in account-private PostgreSQL
documents. New days get new state. No broker orders are submitted.

The reference paper bot and HTML historical model differ. The historical model
enters at a candle open, checks the target first, and substitutes an adverse
candle close when the requested reversal duration fits inside one candle. It
does not measure 30 continuous seconds. This behavior is retained for reference
backtest parity and disclosed in the dashboard. It must not be used to claim
the same real-time exits.

Feed adaptation: Upstox replaces INDstocks. Quotes older than 10 seconds are
rejected during regular trading; pre-open trade age may be up to 60 seconds.
Missing quotes or observation gaps over five seconds clear the reversal timer
rather than claiming continuous unseen adversity. Quotes must cover the whole
selected universe before locking a basket. The reference does not enforce these
freshness checks. Polling, provider prices and pre-open snapshots can therefore
produce different paper fills despite matching strategy rules. No guarantee of
millisecond-exact opening execution is made.

All five scanner options are retained for backtests. Live RVOL uses the
reference seven-session full-day volume baseline and elapsed-session fraction;
HTML historical RVOL uses prior candles through the scan bucket. These are
separate source behaviors, not interchangeable volume definitions.

## Independent December 8 comparison

Run `node scripts/check_open_volatile.cjs <reference.html> <candles.json>`.
The input is the archived candle bundle with `days` and `configs` fields.
The checker executes only named reference JavaScript calculation functions in
an isolated VM, and independently invokes our production runner on the same
minute candles. Original execution CSVs are not inputs. It checks five volume
filters on both 15-minute and one-minute bars, preserving reference time labels,
prices, quantity, stops, exit reasons and P&L with numeric tolerance 1e-7.

Minute candles cannot establish the actual 09:14:00 basket or the 30-second
paper exit path. Historical parity establishes calculation parity only.
