'use strict';

// Mirrors the supplied HTML's historical Open Volatile model. Its candle-close
// reversal approximation is deliberately separate from quote-observed paper.
function backtest(symbol, bars, allowed, config) {
  const trades = [];
  if (!bars || bars.length < 3) return trades;
  let day = '', taken = 0, pos = null;
  const fixed = config.s5SlMode === 'fixed_pct';
  const clock = minute => `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;
  for (let i = 1; i < bars.length; i++) {
    const b = bars[i];
    if (b.date !== day) { day = b.date; taken = 0; pos = null; }
    if (b.date < config.fromDate || b.date > config.toDate) continue;
    let entered = false;
    if (!pos) {
      if (taken >= config.maxTradesPerDay || b.mins < config.entryStartMins || b.mins > config.entryEndMins) continue;
      const pick = allowed?.[day]?.[symbol];
      if (allowed && (!pick || b.mins < pick.mins)) continue;
      let side = pick?.side;
      if (!side) {
        let previous = 0;
        for (let k = i - 1; k >= 0; k--) if (bars[k].date !== day) { previous = bars[k].close; break; }
        if (previous > 0 && previous !== b.open) side = b.open > previous ? 'BUY' : 'SELL';
      }
      if (!side) continue;
      const direction = side === 'BUY' ? 1 : -1;
      pos = {side, entryTime: `${day} ${b.time}`,
        entryPrice: b.open * (1 + direction * config.slippagePct / 100),
        sl: side === 'BUY' ? 0 : Infinity,
        target: b.open * (1 + direction * config.s5TargetPct / 100)};
      if (fixed) {
        pos.sl = pos.entryPrice * (1 - direction * config.s5SlPct / 100);
        pos.target = pos.entryPrice * (1 + direction * config.s5TargetPct / 100);
      }
      taken++;
      entered = true;
    }
    const long = pos.side === 'BUY', strict = config.exitMode === 'strict_close';
    const targetHit = long ? (strict ? b.close >= pos.target : b.high >= pos.target)
      : (strict ? b.close <= pos.target : b.low <= pos.target);
    const reverse = (long ? b.close < pos.entryPrice : b.close > pos.entryPrice)
      && config.s5ReverseSecs <= config.timeframeMins * 60;
    let price = null, reason = '';
    const stopHit = fixed && (long ? (strict ? b.close <= pos.sl : b.low <= pos.sl) : (strict ? b.close >= pos.sl : b.high >= pos.sl));
    if (fixed && b.mins >= 915) { price = b.open; reason = 'EOD Auto Square-Off (15:15)'; }
    else if (stopHit) { price = strict ? b.close : long ? Math.min(b.open,pos.sl) : Math.max(b.open,pos.sl); reason = 'Stop Loss Hit'; }
    else if (targetHit) { price = strict ? b.close : pos.target; reason = 'Target Achieved'; }
    else if (!fixed && reverse) { price = b.close; reason = `Reverse ${long ? 'Below' : 'Above'} Entry (${config.s5ReverseSecs}s SL)`; }
    if (!entered && !price && b.mins >= 915) { price = b.close; reason = 'EOD Auto Square-Off (15:15)'; }
    if (price !== null) {
      trades.push({symbol, date: day, side: pos.side, entryTime: pos.entryTime,
        exitTime: `${day} ${clock(Math.min(930, b.mins + config.timeframeMins))}`,
        entryPrice: pos.entryPrice, exitPrice: price * (1 + (long ? -1 : 1) * config.slippagePct / 100),
        slPrice: fixed ? pos.sl : entered ? pos.entryPrice : pos.sl, exitReason: reason});
      pos = null;
    }
  }
  return trades;
}
module.exports = {backtest};
