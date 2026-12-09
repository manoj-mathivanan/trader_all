'use strict';

// Compatibility rules adapted from the supplied combined simulator.
// Legacy same-bar fill modes remain available for reference comparisons.
// next_open and forward paper fills use prices after completed confirmation.
const MARKET_OPEN = 555;

function minsToTimeStr(mins) {
  return [Math.floor(mins / 60), mins % 60].map(value => String(value).padStart(2, '0')).join(':');
}

function resampleBars(rawBars, tfMins) {
  if (!rawBars || !rawBars.length) return [];
  if (tfMins <= 1) return rawBars;

  const out = [];
  let cur = null;
  let curKey = '';

  for (const b of rawBars) {
    const offsetFromOpen = Math.max(0, b.mins - MARKET_OPEN);
    const bucketStart = MARKET_OPEN + Math.floor(offsetFromOpen / tfMins) * tfMins;
    const key = `${b.date}_${bucketStart}`;

    if (!cur || key !== curKey) {
      if (cur) out.push(cur);
      curKey = key;
      cur = {
        date: b.date,
        mins: bucketStart,
        time: minsToTimeStr(bucketStart),
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
        volume: b.volume
      };
    } else {
      cur.high = Math.max(cur.high, b.high);
      cur.low = Math.min(cur.low, b.low);
      cur.close = b.close;
      cur.volume += b.volume;
    }
  }
  if (cur) out.push(cur);
  return out;
}

function enrichBarsWithIndicators(bars, config) {
  const n = bars.length;
  if (!n) return [];
  if (config.indicatorHistory === 'session') {
    const sessions = [];
    for (const bar of bars) {
      if (!sessions.length || sessions.at(-1)[0].date !== bar.date) sessions.push([]);
      sessions.at(-1).push(bar);
    }
    return sessions.flatMap(session => enrichBarsWithIndicators(session, {...config, indicatorHistory:'carry'}));
  }

  const fastP = config.s1FastEma;
  const slowP = config.s1SlowEma;
  const kFast = 2 / (fastP + 1);
  const kSlow = 2 / (slowP + 1);
  const stPeriod = config.stPeriod;
  const stMult = config.stMult;

  let emaFast = bars[0].close;
  let emaSlow = bars[0].close;
  let haOpen = (bars[0].open + bars[0].close) / 2;

  let avgGain = 0;
  let avgLoss = 0;
  const rsiPeriod = 14;

  let cumPV = 0;
  let cumVol = 0;
  let prevDate = '';

  const trList = [];
  let rmaAtr = 0;
  let upperBand = 0;
  let lowerBand = 0;
  let stDir = 1;
  let stLine = bars[0].close;

  let sar = bars[0].low;
  let sarDir = 1;
  let sarEp = bars[0].high;
  let sarAf = config.s3SarStep;

  for (let i = 0; i < n; i++) {
    const b = bars[i];
    if (b.date !== prevDate) {
      cumPV = 0;
      cumVol = 0;
      prevDate = b.date;
    }

    const typPrice = (b.high + b.low + b.close) / 3;
    const vol = b.volume > 0 ? b.volume : 1;
    cumPV += typPrice * vol;
    cumVol += vol;
    b.vwap = cumVol > 0 ? cumPV / cumVol : typPrice;

    if (i > 0) {
      emaFast = b.close * kFast + emaFast * (1 - kFast);
      emaSlow = b.close * kSlow + emaSlow * (1 - kSlow);
    }
    b.emaFast = emaFast;
    b.emaSlow = emaSlow;

    const haClose = (b.open + b.high + b.low + b.close) / 4;
    if (i > 0) {
      const prevHa = bars[i - 1];
      haOpen = (prevHa.haOpen + prevHa.haClose) / 2;
    }
    b.haOpen = haOpen;
    b.haClose = haClose;
    b.haBull = haClose > haOpen;
    b.haBear = haClose < haOpen;

    if (i === 0) {
      b.rsi = 50;
    } else {
      const diff = b.close - bars[i - 1].close;
      const gain = diff > 0 ? diff : 0;
      const loss = diff < 0 ? -diff : 0;
      if (i <= rsiPeriod) {
        avgGain = ((avgGain * (i - 1)) + gain) / i;
        avgLoss = ((avgLoss * (i - 1)) + loss) / i;
      } else {
        avgGain = (avgGain * (rsiPeriod - 1) + gain) / rsiPeriod;
        avgLoss = (avgLoss * (rsiPeriod - 1) + loss) / rsiPeriod;
      }
      const rs = avgLoss === 0 ? 100 : avgGain / avgLoss;
      b.rsi = 100 - (100 / (1 + rs));
    }

    const prevClose = i > 0 ? bars[i - 1].close : b.close;
    const tr = Math.max(b.high - b.low, Math.abs(b.high - prevClose), Math.abs(b.low - prevClose));
    trList.push(tr);
    if (trList.length > stPeriod) trList.shift();
    if (i === 0) rmaAtr = tr;
    else if (i < stPeriod) rmaAtr = (rmaAtr * i + tr) / (i + 1);
    else rmaAtr = (rmaAtr * (stPeriod - 1) + tr) / stPeriod;
    const atr = config.stAtrMode === 'rma' ? rmaAtr : trList.reduce((acc, v) => acc + v, 0) / trList.length;

    const hl2 = (b.high + b.low) / 2;
    const basicUpper = hl2 + stMult * atr;
    const basicLower = hl2 - stMult * atr;

    if (i === 0) {
      upperBand = basicUpper;
      lowerBand = basicLower;
      stDir = 1;
      stLine = lowerBand;
    } else {
      upperBand = (basicUpper < upperBand || prevClose > upperBand) ? basicUpper : upperBand;
      lowerBand = (basicLower > lowerBand || prevClose < lowerBand) ? basicLower : lowerBand;
      if (stDir === 1 && b.close < lowerBand) stDir = -1;
      else if (stDir === -1 && b.close > upperBand) stDir = 1;
      stLine = stDir === 1 ? lowerBand : upperBand;
    }
    b.stDir = stDir;
    b.stLine = stLine;

    if (i > 0) {
      sar = sar + sarAf * (sarEp - sar);
      if (sarDir === 1) {
        if (b.low < sar) {
          sarDir = -1;
          sar = sarEp;
          sarEp = b.low;
          sarAf = config.s3SarStep;
        } else if (b.high > sarEp) {
          sarEp = b.high;
          sarAf = Math.min(config.s3SarMax, sarAf + config.s3SarStep);
        }
      } else {
        if (b.high > sar) {
          sarDir = 1;
          sar = sarEp;
          sarEp = b.high;
          sarAf = config.s3SarStep;
        } else if (b.low < sarEp) {
          sarEp = b.low;
          sarAf = Math.min(config.s3SarMax, sarAf + config.s3SarStep);
        }
      }
    }
    b.sarDir = sarDir;
    b.sar = sar;
  }

  return bars;
}

function buildAllowedSymbolsByDate(symbolBarsMap, config) {
  const symbols = Object.keys(symbolBarsMap);
  if (config.universeFilter === 'all' || config.universeFilter === 'fifo' || symbols.length === 0) return null;

  const topN = config.universeFilter === 'top1_gap' ? 1 : (config.universeFilter === 'top2_gap' ? 2 : 5);
  const dateSet = new Set();
  const bySymDate = {};

  for (const sym of symbols) {
    bySymDate[sym] = {};
    for (const b of symbolBarsMap[sym]) {
      dateSet.add(b.date);
      if (!bySymDate[sym][b.date]) bySymDate[sym][b.date] = [];
      bySymDate[sym][b.date].push(b);
    }
  }

  const sortedDates = Array.from(dateSet).sort();
  const allowedByDate = {};

  const evalScanAtMins = (dateIdx, dateStr, checkMins) => {
    const candidates = [];
    for (const sym of symbols) {
      const dayBars = bySymDate[sym][dateStr];
      if (!dayBars || !dayBars.length) continue;

      let prevClose = 0;
      for (let back = dateIdx - 1; back >= 0; back--) {
        const pBars = bySymDate[sym][sortedDates[back]];
        if (pBars && pBars.length) {
          prevClose = pBars[pBars.length - 1].close;
          break;
        }
      }
      if (prevClose <= 0) continue;

      const curSlice = dayBars.filter(b => b.mins <= checkMins);
      if (!curSlice.length) continue;

      const refPrice = config.gapTiming === 'open_915' ? curSlice[0].open : curSlice[curSlice.length - 1].close;
      const gapPct = ((refPrice - prevClose) / prevClose) * 100;
      const todayVol = curSlice.reduce((acc, b) => acc + b.volume, 0);

      let histSum = 0;
      let histDays = 0;
      for (let back = dateIdx - 1; back >= Math.max(0, dateIdx - 10); back--) {
        const hBars = bySymDate[sym][sortedDates[back]];
        if (hBars && hBars.length) {
          const hSlice = hBars.filter(b => b.mins <= checkMins);
          histSum += hSlice.reduce((acc, b) => acc + b.volume, 0);
          histDays++;
        }
      }
      const avgHistVol = histDays > 0 ? histSum / histDays : 0;
      const rvol = avgHistVol > 0 ? todayVol / avgHistVol : 1;

      candidates.push({ sym, gapPct, rvol, todayVol });
    }

    if (!candidates.length) return {};

    let filtered = candidates;
    if (config.rvolMode === 'opt_a') {
      filtered = candidates.filter(c => c.rvol >= config.minRvol);
    } else if (config.rvolMode === 'opt_c1') {
      filtered = candidates.filter(c => c.todayVol >= config.minRvol);
    } else if (config.rvolMode === 'opt_c2') {
      const topVolSet = new Set(
        [...candidates].sort((a, b) => b.todayVol - a.todayVol).slice(0, Math.max(topN * 4, 8)).map(c => c.sym)
      );
      filtered = candidates.filter(c => topVolSet.has(c.sym));
    }

    if (!filtered.length) return {};

    let ups = [];
    let downs = [];
    if (config.rvolMode === 'opt_b') {
      ups = filtered.filter(c => c.gapPct > 0).sort((a, b) => (b.gapPct * b.rvol) - (a.gapPct * a.rvol)).slice(0, topN);
      downs = filtered.filter(c => c.gapPct < 0).sort((a, b) => (Math.abs(b.gapPct) * b.rvol) - (Math.abs(a.gapPct) * a.rvol)).slice(0, topN);
    } else {
      ups = filtered.filter(c => c.gapPct > 0).sort((a, b) => b.gapPct - a.gapPct).slice(0, topN);
      downs = filtered.filter(c => c.gapPct < 0).sort((a, b) => a.gapPct - b.gapPct).slice(0, topN);
    }

    const picked = {};
    for (const item of [...ups, ...downs]) {
      picked[item.sym] = config.strategy === 'open_volatile'
        ? {mins: checkMins, side: item.gapPct > 0 ? 'BUY' : 'SELL', gapPct: item.gapPct} : checkMins;
    }
    return picked;
  };

  for (let dIdx = 0; dIdx < sortedDates.length; dIdx++) {
    const dStr = sortedDates[dIdx];
    const initMins = config.gapTiming === 'open_915' ? MARKET_OPEN : config.entryStartMins;
    let picked = evalScanAtMins(dIdx, dStr, initMins);

    if (Object.keys(picked).length === 0 && config.rescan3m) {
      for (let m = initMins + 3; m <= config.entryEndMins; m += 3) {
        picked = evalScanAtMins(dIdx, dStr, m);
        if (Object.keys(picked).length > 0) break;
      }
    }
    allowedByDate[dStr] = picked;
  }

  return allowedByDate;
}

function computeEntryPrice(bar, config) {
  if (config.entryFillMode === 'close') return bar.close;
  if (config.entryFillMode === 'hlc3') return (bar.high + bar.low + bar.close) / 3;
  return (bar.open + bar.close + bar.low) / 3;
}

function entryLevels(signal, entryPrice) {
  const long = signal.side === 'BUY';
  const direction = long ? 1 : -1;
  const anchor = signal.stopAnchor === undefined ? entryPrice :
    long ? Math.min(signal.stopAnchor, entryPrice) : Math.max(signal.stopAnchor, entryPrice);
  return {
    sl: signal.stopPct === undefined ? signal.stopAnchor : anchor * (1 - direction * signal.stopPct / 100),
    target: entryPrice * (1 + direction * signal.targetPct / 100),
  };
}

function computeZerodhaIntradayCharges(side, qty, entryPrice, exitPrice) {
  const buyVal = side === 'BUY' ? entryPrice * qty : exitPrice * qty;
  const sellVal = side === 'BUY' ? exitPrice * qty : entryPrice * qty;
  const turnover = buyVal + sellVal;
  const brok = Math.min(20, buyVal * 0.0003) + Math.min(20, sellVal * 0.0003);
  const stt = sellVal * 0.00025;
  const exch = turnover * 0.0000325;
  const sebi = turnover * 0.000001;
  const stamp = buyVal * 0.00003;
  const gst = (brok + exch + sebi) * 0.18;
  return brok + stt + exch + sebi + stamp + gst;
}

function executeSingleSymbolBacktest(sym, bars, allowedByDate, config) {
  if (config.strategy === 'open_volatile') {
    if (config.paper) throw new Error('Open Volatile paper requires observed quotes, not historical candles.');
    return require('./open_volatile.cjs').backtest(sym, bars, allowedByDate, config);
  }
  const trades = [];
  if (!bars || bars.length < 3) return trades;
  const nextOpen = config.paper || config.entryFillMode === 'next_open';

  let curDate = '';
  let orbHigh = -Infinity;
  let orbLow = Infinity;
  let tradesToday = 0;
  let pos = null;
  let pending = null;

  for (let i = 1; i < bars.length; i++) {
    const b = bars[i];
    const prev = bars[i - 1];

    if (b.date !== curDate) {
      curDate = b.date;
      orbHigh = -Infinity;
      orbLow = Infinity;
      tradesToday = 0;
      pos = null;
      pending = null;
    }

    if (config.fromDate && b.date < config.fromDate) continue;
    if (config.toDate && b.date > config.toDate) continue;

    if (nextOpen && pending) {
      if (b.mins === pending.signalMinute + config.timeframeMins && b.mins < 915 &&
          b.mins >= config.entryStartMins && b.mins <= config.entryEndMins &&
          (!config.paper || (b.mins < config.paperStop && b.mins < config.paperCutoff &&
                            config.paperEntryMinutes.includes(b.mins)))) {
        const long = pending.side === 'BUY';
        const entryPrice = b.open * (1 + (long ? 1 : -1) * config.slippagePct / 100);
        const levels = entryLevels(pending, entryPrice);
        if (long ? entryPrice > levels.sl : entryPrice < levels.sl) {
          pos = {side: pending.side, entryTime: `${b.date} ${b.time}`, entryPrice, ...levels};
          tradesToday++;
        }
      }
      pending = null;
    }

    if (b.mins < MARKET_OPEN + config.orbMins) {
      orbHigh = Math.max(orbHigh, b.high);
      orbLow = Math.min(orbLow, b.low);
    }

    if (pos) {
      if (config.paper && config.paperQuoteExits) {
        const observed = (config.paperObservedExits || []).find(t => t.symbol === sym && t.entryTime === pos.entryTime);
        if (observed && Number(observed.exitTime.slice(11,13))*60 + Number(observed.exitTime.slice(14,16)) < b.mins + config.timeframeMins) {
          trades.push({...observed});
          pos = null;
        }
        continue;
      }
      let exitPrice = null;
      let exitReason = '';
      const strictClose = config.exitMode === 'strict_close';

      if (nextOpen && b.mins >= 915) {
        exitPrice = b.open;
        exitReason = 'EOD Auto Square-Off (15:15)';
      } else if (config.paper && b.mins + config.timeframeMins > config.paperCutoff) {
        continue;
      } else if (pos.side === 'BUY') {
        const slHit = strictClose ? (b.close <= pos.sl) : (b.low <= pos.sl);
        const tgtHit = strictClose ? (b.close >= pos.target) : (b.high >= pos.target);
        if (slHit) {
          exitPrice = strictClose ? b.close : (nextOpen ? Math.min(b.open, pos.sl) : pos.sl);
          exitReason = 'Stop Loss Hit';
        } else if (tgtHit) {
          exitPrice = strictClose ? b.close : pos.target;
          exitReason = 'Target Achieved';
        } else if (config.strategy === 'orb_supertrend' && config.s2SlMode !== 'fixed_pct' && b.stDir === -1) {
          exitPrice = b.close;
          exitReason = 'Supertrend Flip';
        } else if (config.strategy === 'ema_ha' && b.emaFast < b.emaSlow) {
          exitPrice = b.close;
          exitReason = 'EMA Bearish Cross';
        } else if (config.strategy === 'sar_rsi' && b.sarDir === -1) {
          exitPrice = b.close;
          exitReason = 'Parabolic SAR Flip';
        }
      } else {
        const slHit = strictClose ? (b.close >= pos.sl) : (b.high >= pos.sl);
        const tgtHit = strictClose ? (b.close <= pos.target) : (b.low <= pos.target);
        if (slHit) {
          exitPrice = strictClose ? b.close : (nextOpen ? Math.max(b.open, pos.sl) : pos.sl);
          exitReason = 'Stop Loss Hit';
        } else if (tgtHit) {
          exitPrice = strictClose ? b.close : pos.target;
          exitReason = 'Target Achieved';
        } else if (config.strategy === 'orb_supertrend' && config.s2SlMode !== 'fixed_pct' && b.stDir === 1) {
          exitPrice = b.close;
          exitReason = 'Supertrend Flip';
        } else if (config.strategy === 'ema_ha' && b.emaFast > b.emaSlow) {
          exitPrice = b.close;
          exitReason = 'EMA Bullish Cross';
        } else if (config.strategy === 'sar_rsi' && b.sarDir === 1) {
          exitPrice = b.close;
          exitReason = 'Parabolic SAR Flip';
        }
      }

      if (!exitPrice && b.mins >= 915) {
        exitPrice = b.close;
        exitReason = 'EOD Auto Square-Off (15:15)';
      }

      if (exitPrice !== null) {
        const slipExit = pos.side === 'BUY'
          ? exitPrice * (1 - config.slippagePct / 100)
          : exitPrice * (1 + config.slippagePct / 100);

        trades.push({
          symbol: sym,
          date: b.date,
          side: pos.side,
          entryTime: pos.entryTime,
          exitTime: `${b.date} ${b.time}`,
          entryPrice: pos.entryPrice,
          exitPrice: slipExit,
          slPrice: pos.sl,
          exitReason
        });
        pos = null;
      }
      continue;
    }

    if (config.paper && (b.mins + config.timeframeMins > config.paperCutoff ||
        b.mins + config.timeframeMins < config.paperStart || b.mins >= 915)) continue;
    if (tradesToday >= config.maxTradesPerDay) continue;
    if (b.mins < config.entryStartMins || b.mins > config.entryEndMins) continue;

    if (allowedByDate) {
      const dayMap = allowedByDate[b.date] || {};
      if (!(sym in dayMap)) continue;
      if (b.mins < dayMap[sym]) continue;
    }

    let signalSide = null;
    let stopAnchor;
    let stopPct;
    let targetPct;

    if (config.strategy === 'ema_ha') {
      stopAnchor = b.emaSlow;
      stopPct = config.s1SlPct;
      targetPct = config.s1TargetPct;
      const spreadPct = Math.abs(b.emaFast - b.emaSlow) / b.close * 100;
      if (
        b.emaFast > b.emaSlow &&
        b.haBull &&
        b.rsi >= config.s1BuyRsiMin &&
        b.rsi <= config.s1BuyRsiMax &&
        spreadPct >= config.s1EntrySpread
      ) {
        signalSide = 'BUY';
      } else if (
        b.emaFast < b.emaSlow &&
        b.haBear &&
        b.rsi >= config.s1SellRsiMin &&
        b.rsi <= config.s1SellRsiMax &&
        spreadPct >= config.s1EntrySpread
      ) {
        signalSide = 'SELL';
      }
    } else if (config.strategy === 'orb_supertrend') {
      targetPct = config.s2TargetPct;
      if (config.s2SlMode === 'fixed_pct') stopPct = config.s2SlPct;
      if (Number.isFinite(orbHigh) && Number.isFinite(orbLow)) {
        if (b.close > orbHigh && b.close > b.vwap && b.stDir === 1) {
          signalSide = 'BUY';
          stopAnchor = config.s2SlMode === 'fixed_pct' ? undefined : Math.min(orbLow, b.stLine);
        } else if (b.close < orbLow && b.close < b.vwap && b.stDir === -1) {
          signalSide = 'SELL';
          stopAnchor = config.s2SlMode === 'fixed_pct' ? undefined : Math.max(orbHigh, b.stLine);
        }
      }
    } else if (config.strategy === 'sar_rsi') {
      stopPct = config.s3SlPct;
      targetPct = config.s3TargetPct;
      if (b.sarDir === 1 && prev.sarDir === -1 && b.rsi > 52) {
        signalSide = 'BUY';
      } else if (b.sarDir === -1 && prev.sarDir === 1 && b.rsi < 48) {
        signalSide = 'SELL';
      }
    } else if (config.strategy === 'fib_zone') {
      targetPct = config.s4TargetPct;
      const lb = Math.max(5, config.s4Lookback);
      const slice = bars.slice(Math.max(0, i - lb), i);
      if (slice.length >= 5) {
        const swHigh = Math.max(...slice.map(x => x.high));
        const swLow = Math.min(...slice.map(x => x.low));
        const diff = swHigh - swLow;
        if (diff > 0) {
          const fib50 = swHigh - 0.5 * diff;
          const fib618 = swHigh - 0.618 * diff;
          if (b.low <= fib50 && b.close >= fib618 && b.close > b.vwap) {
            signalSide = 'BUY';
            stopAnchor = swLow;
          } else if (b.high >= (swLow + 0.5 * diff) && b.close <= (swLow + 0.618 * diff) && b.close < b.vwap) {
            signalSide = 'SELL';
            stopAnchor = swHigh;
          }
        }
      }
    }

    if (signalSide) {
      const signal = {side: signalSide, stopAnchor, stopPct, targetPct};
      if (nextOpen) {
        pending = {...signal, signalMinute: b.mins};
        continue;
      }
      const rawFill = computeEntryPrice(b, config);
      const slipEntry = signalSide === 'BUY'
        ? rawFill * (1 + config.slippagePct / 100)
        : rawFill * (1 - config.slippagePct / 100);
      pos = {
        side: signalSide,
        entryTime: `${b.date} ${b.time}`,
        entryPrice: slipEntry,
        ...entryLevels(signal, rawFill),
      };
      tradesToday++;
    }
  }

  if (config.paper && pos) {
    trades.push({symbol: sym, date: curDate, side: pos.side, entryTime: pos.entryTime,
      entryPrice: pos.entryPrice, slPrice: pos.sl, target: pos.target});
  }
  return trades;
}

function applyFifoDailyCap(sortedTrades, config) {
  if (config.universeFilter !== 'fifo') return sortedTrades;
  const maxStocks = Math.max(1, parseInt(config.fifoCount, 10) || 4);
  const dayTakenSyms = {};
  const filtered = [];
  for (const t of sortedTrades) {
    if (!dayTakenSyms[t.date]) dayTakenSyms[t.date] = new Set();
    const taken = dayTakenSyms[t.date];
    if (taken.has(t.symbol)) {
      filtered.push(t);
    } else if (taken.size < maxStocks) {
      taken.add(t.symbol);
      filtered.push(t);
    }
  }
  return filtered;
}

function computeTradePositionSize(baseEquity, t, config) {
  const minimum = config.strategy === 'open_volatile' || config.referenceVersion === 'v4' ? 1 : 0;
  const isFifo = config.universeFilter === 'fifo';
  const slots = isFifo ? Math.max(1, parseInt(config.fifoCount, 10) || 4) :
    config.gapCapitalMode === 'per_stock' && !(config.referenceVersion === 'v4' && !config.paper) ? 1 :
      ({top1_gap:2, top2_gap:4, top5_gap:10}[config.universeFilter] || 1);
  const slotCap = baseEquity / slots;
  if (config.sizingMode === 'mis_5x') {
    return Math.max(minimum, Math.floor((slotCap * 5) / t.entryPrice));
  } else if (config.sizingMode === 'cash_1x') {
    return Math.max(minimum, Math.floor(slotCap / t.entryPrice));
  } else {
    const riskRupees = slotCap * (config.riskPct / 100);
    const perShareRisk = Math.max(t.entryPrice * 0.002, Math.abs(t.entryPrice - t.slPrice));
    return Math.max(minimum, Math.min(Math.floor((slotCap * 5) / t.entryPrice), Math.floor(riskRupees / perShareRisk)));
  }
}

function selectPaperCandidates(candidates, config) {
  // Include both open and closed trades: a closed stock still owns its daily FIFO slot.
  const ordered = [...candidates].sort((a, b) => a.entryTime.localeCompare(b.entryTime) ||
    (config.fifoTieBreak === 'universe' ? config.stocks.indexOf(a.symbol) - config.stocks.indexOf(b.symbol) : a.symbol.localeCompare(b.symbol)));
  const affordable = ordered.filter(trade => {
    // Old saved paper sessions predate allocation modes. Replaying one must
    // preserve its recorded sizing while new explicit profiles use new rules.
    trade.qty = config.paper && config.universeFilter !== 'fifo' && config.gapCapitalMode === undefined
      ? Math.floor(config.capital / config.stocks.length * 5 / trade.entryPrice)
      : computeTradePositionSize(config.capital, trade, config);
    return trade.qty > 0;
  });
  return applyFifoDailyCap(affordable, config);
}

function scoreTrades(trades, config) {
  trades.sort((a, b) => a.entryTime.localeCompare(b.entryTime) ||
    (config.fifoTieBreak === 'universe' ? config.stocks.indexOf(a.symbol) - config.stocks.indexOf(b.symbol) : a.symbol.localeCompare(b.symbol)));
  const selected = applyFifoDailyCap(trades, config);
  let equity = config.capital;
  let day = '';
  let dayStartCapital = equity;
  for (const trade of selected) {
    if (trade.date !== day) {
      day = trade.date;
      dayStartCapital = config.compounded ? Math.max(config.strategy === 'open_volatile' || config.referenceVersion === 'v4' ? 100 : 5000, equity) : config.capital;
    }
    const capital = config.universeFilter === 'fifo' || config.strategy === 'open_volatile' || config.referenceVersion === 'v4'
      ? dayStartCapital
      : (config.compounded ? Math.max(5000, equity) : config.capital);
    trade.qty = computeTradePositionSize(capital, trade, config);
    if (!trade.qty) continue;
    const direction = trade.side === 'BUY' ? 1 : -1;
    trade.grossPnl = direction * (trade.exitPrice - trade.entryPrice) * trade.qty;
    trade.charges = computeZerodhaIntradayCharges(trade.side, trade.qty, trade.entryPrice, trade.exitPrice);
    trade.netPnl = trade.grossPnl - trade.charges;
    equity += trade.netPnl;
    trade.equity = equity;
  }
  return selected.filter(trade => trade.qty > 0);
}

function summarize(trades, capital) {
  let equity = capital;
  let peak = equity;
  let drawdown = 0;
  let drawdownAmount = 0;
  let wins = 0;
  let winningPnl = 0;
  let losingPnl = 0;
  let gross = 0;
  let charges = 0;
  let net = 0;
  for (const trade of trades) {
    gross += trade.grossPnl;
    charges += trade.charges;
    net += trade.netPnl;
    equity += trade.netPnl;
    if (trade.netPnl > 0) {
      wins++;
      winningPnl += trade.netPnl;
    } else losingPnl -= trade.netPnl;
    peak = Math.max(peak, equity);
    const decline = (peak - equity) / peak * 100;
    if (decline > drawdown) {
      drawdown = decline;
      drawdownAmount = peak - equity;
    }
  }
  return {trades: trades.length, wins, winRate: trades.length ? 100 * wins / trades.length : 0,
    gross, charges, net, returnPct: net / capital * 100, equity, drawdown, drawdownAmount,
    profitFactor: losingPnl ? winningPnl / losingPnl : (winningPnl ? 99.99 : 0),
    averageTrade: trades.length ? net / trades.length : 0};
}

module.exports = {resampleBars, enrichBarsWithIndicators, buildAllowedSymbolsByDate,
  executeSingleSymbolBacktest, selectPaperCandidates, scoreTrades, summarize, computeZerodhaIntradayCharges};

