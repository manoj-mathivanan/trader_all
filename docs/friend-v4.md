# Friend dashboard version 4

These reference profiles are now archived. The current four user-configured
paper variants are documented in `paper-variants.md`.

New Intraday2 profiles track the supplied combined dashboard (4). They use
Supertrend period 9 / multiplier 2, Wilder-style ATR smoothing seeded with the
running mean, and an ORB stop selector: Supertrend flip plus protective stop,
or fixed percentage (default 0.7%). Fixed mode disables flip exits. A causal
next-open entry anchors its stop to the actual fill. Explicit legacy fill modes
remain available for historical reference comparisons.

Open Volatile now starts basket selection at 09:14:00, with entry still at
09:15. The quote scheduler's idle interval is 250 milliseconds; actual sampling
depends on provider, database and calculation latency. It is not a promise of
sub-second fills. Feed freshness checks remain in force.

Version 4 intentionally preserves the source's sizing discrepancy: historical
top-one/top-two/top-five gap tests split capital across 2/4/10 slots, while gap
paper schedules use the full configured capital per selected stock. FIFO splits
across its configured slot count in both paths. Historical sizing uses the
day-opening capital, including when compounding is enabled. The UI discloses
these separate budgets. Existing version 3 results are not rewritten.

## Quote-observed ORB/FIFO exits

`paperQuoteExits` moves exits off the candle replay path. The independent quote
worker checks observed LTP against the recorded stop and target even when no
new candle exists. It evaluates Supertrend flips from completed provider minute
candles plus sampled prices in the forming candle; completed candles take
precedence over sampled bars. It does not replace exchange candles with another
provider's historical data. Existing opening-candle continuity checks still
reject missing 09:15 data rather than inventing a range.

Every quote exit records its timestamp and quote and survives subsequent candle
replays and concurrent refreshes. The candle worker remains responsible for
confirmed signals and causal next-open entries; it cannot invent OHLC exits in
quote-observed sessions. Targets/stops are sampled, so fills can cross thresholds
and differ from a historical threshold fill. Quote freshness requirements and
provider differences still prevent a guarantee of identical live executions.

Schedules migrate for the next session. Existing sessions keep their frozen
settings. Missing new fields retain legacy behavior in the engine (rolling ATR,
old exit path, old sizing). Open Volatile sessions without `openScanStart` retain
09:14:30. Saved historical results, candle prices, credentials and enabled flags
are preserved.

## Validation

`scripts/check_friend_v4.cjs` runs the reference JavaScript calculations on the
shared December 4 and December 8 archived candles, testing FIFO and gap ORB with
both stop modes. It compares all Supertrend observations as well as all trade
fields. To isolate calculation parity, both tools use carry history and explicit
legacy OCL3 fills; our candle-start labels are explicitly converted to source
completion labels. This does not assert production next-open fills equal the
reference's synthetic historical fills.

`scripts/check_open_volatile.cjs` supports versions 3 and 4 and independently
invokes our production runner on December 8 with five scanner modes and two
timeframes. Its candle-close reversal approximation cannot validate a continuous
30-second adverse-price interval or the historical pre-open basket.
