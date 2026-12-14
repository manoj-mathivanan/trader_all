# Current paper strategies

The three timed Open Volatile variants are archived. The active `open-volatile-fixed`
profile has a 0.7% target and a 0.25% fixed stop from the actual entry price.
There is no timed exit. Buys stop below entry and target above; sells stop above
entry and target below. Both exit on fresh observed quotes, so actual fills can
cross the configured threshold. Historical tests use stop-first OHLC handling
and adverse opening-gap fills; they do not guarantee threshold execution.

Selection remains Top 2 gap-up / Top 2 gap-down by Gap % only, from 09:14,
with immediate entries from 09:15. Total capital remains INR 200,000 split into
four INR 50,000 slots before 5x sizing, with compounding off. The ORB profile is
unchanged. Archived sessions keep their original timer rules and trade records.

The former four-profile configuration below is retained as historical context.

# Four independent paper variants

Preparation runs once per minute from 09:00 through 09:13 IST on weekdays:
the worker checks the shared market-data token and quote API and preloads all
selected stocks' frozen prior-session history. Preparation status is shown on
the paper page. It creates no session, basket or order. Selection remains at
09:14 and immediate entries at 09:15; quote freshness checks still apply.

The user-confirmed profiles replace the previous active reference schedules:

| Tab / storage ID | Entry | Target | Adverse-price exit | Capital |
| --- | --- | --- | --- | --- |
| Open Volatile 10s / `fifo-gap-10s` | Immediate gap entry at 09:15 | 1% | 10 seconds | INR 200,000 total |
| Open Volatile 20s / `fifo-gap-20s` | Immediate gap entry at 09:15 | 1% | 20 seconds | INR 200,000 total |
| Open Volatile 30s / `fifo-gap-30s` | Immediate gap entry at 09:15 | 1% | 30 seconds | INR 200,000 total |
| ORB / `orb-gap-top2` | ORB + VWAP + Supertrend 7/2 confirmation, then next open | 0.8% | Supertrend flip + protective stop | INR 200,000 total |

The three immediate-entry tabs are named “Open Volatile”. Their existing
`fifo-gap-*` storage IDs are retained to preserve links and trade history. They
do not use the retired first-five-ORB-signals scanner. All four select two positive
and two negative Gap % stocks with no volume filter. Immediate variants lock
from 09:14; ORB uses the opening gap. Supertrend retains version 4 Wilder ATR
and ORB initializes indicators each session.

Each variant has its own account-private schedule, session, order book, quote
evidence, timers, counts, P&L and history. Each session starts with INR 200,000;
compounding is off. Four fixed slots receive INR 50,000 each before 5x sizing.
Unused slots remain unallocated. The total of the four independent virtual
budgets is INR 800,000, with up to INR 4,000,000 combined modeled notional.
Whole-share sizing rounds down; it never forces a share beyond an equal-slot
budget. Legacy per-stock schedules retain their original sizing when replayed.

The three immediate variants share the same quote snapshot and observation
timestamp within a polling cycle when they request the same instruments. This
keeps entries comparable while each variant independently tracks its timer and
exits. Missing or stale prices and observation gaps still interrupt the timer.

Previous schedules are disabled for new entries, and their documents and
recorded sessions remain accessible under Archived history. Current positions,
if any, continue to receive exit monitoring. New profiles use new storage IDs;
no historical strategy or capital is relabeled.

Backtests of the seconds-based rules still use the reference candle-close
approximation. A minute candle cannot distinguish continuous 10-, 20-, and
30-second adversity. Real differences between these timers must be assessed
from quote-observed paper sessions or finer historical observations.
