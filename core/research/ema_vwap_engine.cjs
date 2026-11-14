/** Literal replay of the inspected friend V4 EMA/VWAP engine.
 * Preserves its documented look-ahead stop fills, target priority, same-bar
 * re-entry and unchecked entry-bar exits for comparison. Not live execution.
 * Synthetic generation and page scripts are deliberately excluded.
 */
'use strict';
const DEFAULTS = Object.freeze({timeframe:3,emaPeriod:9,targetPct:.5,
 minEmaVwapDiffPct:.1,slSpreadDiff:-1,bodyPct:60,capital:100000,leverage:5,
 sizingMode:'full_leverage',riskPerTradePct:1,signalStart:'09:29',signalEnd:'15:00',
 exitTime:'15:15',direction:'both',closeConfirmation:'either',slippageBps:0,
 brokeragePct:.03,brokerageCap:20,startDate:'2025-11-11',endDate:'2026-11-10'});
    function resampleBars(bars1m, tf) {
      if (!bars1m || bars1m.length === 0) return [];
      if (tf === 1) return bars1m;

      const resampled = [];
      let bucket = null;

      for (const b of bars1m) {
        if (!b.time || !b.time.includes(':')) continue;
        const [hStr, mStr] = b.time.split(':');
        const h = parseInt(hStr, 10);
        const m = parseInt(mStr, 10);
        if (isNaN(h) || isNaN(m)) continue;

        const mod = h * 60 + m;
        const startMod = mod - (mod % tf);
        const bh = Math.floor(startMod / 60);
        const bm = startMod % 60;
        const bTime = `${String(bh).padStart(2, '0')}:${String(bm).padStart(2, '0')}`;

        if (!bucket || bucket.date !== b.date || bucket.time !== bTime) {
          if (bucket) resampled.push(bucket);
          bucket = {
            date: b.date,
            time: bTime,
            open: b.open,
            high: b.high,
            low: b.low,
            close: b.close,
            volume: b.volume
          };
        } else {
          bucket.high = Math.max(bucket.high, b.high);
          bucket.low = Math.min(bucket.low, b.low);
          bucket.close = b.close;
          bucket.volume += b.volume;
        }
      }
      if (bucket) resampled.push(bucket);
      return resampled;
    }

    function computeIndicators(bars, emaPeriod) {
      const n = bars.length;
      if (n === 0) return [];
      const res = new Array(n);

      let prevHaOpen = bars[0].open;
      let prevHaClose = bars[0].close;

      for (let i = 0; i < n; i++) {
        const b = bars[i];
        const haClose = parseFloat(((b.open + b.high + b.low + b.close) / 4).toFixed(2));
        const haOpen = i === 0
          ? parseFloat(((b.open + b.close) / 2).toFixed(2))
          : parseFloat(((prevHaOpen + prevHaClose) / 2).toFixed(2));
        const haHigh = Math.max(b.high, haOpen, haClose);
        const haLow = Math.min(b.low, haOpen, haClose);

        res[i] = { ...b, haOpen, haHigh, haLow, haClose };
        prevHaOpen = haOpen;
        prevHaClose = haClose;
      }

      // 9 EMA on regular close (Standard TradingView EMA 9 close 0)
      const k9 = 2 / (emaPeriod + 1);
      let ema = res[0].close;
      res[0].ema9 = parseFloat(ema.toFixed(2));
      for (let i = 1; i < n; i++) {
        ema = (res[i].close * k9) + (ema * (1 - k9));
        res[i].ema9 = parseFloat(ema.toFixed(2));
      }

      // Session VWAP (Resets daily at 09:15)
      let curDate = '';
      let cumTPV = 0;
      let cumVol = 0;
      for (let i = 0; i < n; i++) {
        const b = res[i];
        if (b.date !== curDate) {
          curDate = b.date;
          cumTPV = 0;
          cumVol = 0;
        }
        const tp = (b.high + b.low + b.close) / 3;
        cumTPV += tp * b.volume;
        cumVol += b.volume;
        b.vwap = parseFloat((cumVol > 0 ? cumTPV / cumVol : b.close).toFixed(2));
      }

      return res;
    }

function indicatorBarsFor(bars, {timeframe, emaPeriod}) {
  return computeIndicators(resampleBars(bars, timeframe), emaPeriod);
}

function simulateStock(symbol,bars,config={}) {
 const STATE={...DEFAULTS,...config};
    function calculateIndianCharges(buyTurn, sellTurn) {
      const totalTurn = buyTurn + sellTurn;
      const brokerage = Math.min(20, buyTurn * 0.0003) + Math.min(20, sellTurn * 0.0003);
      const stt = sellTurn * 0.00025;
      const exchange = totalTurn * 0.0000297;
      const sebi = totalTurn * 0.000001;
      const stamp = buyTurn * 0.00003;
      const gst = (brokerage + exchange + sebi) * 0.18;
      const totalCharges = brokerage + stt + exchange + sebi + stamp + gst;
      return { brokerage, stt, exchange, sebi, stamp, gst, totalCharges };
    }

    function simulateSingleStock(symbol, bars1m) {
      const indicatorBars = indicatorBarsFor(bars1m, STATE);
      const filtered = indicatorBars.filter(
        b => (!STATE.startDate || b.date >= STATE.startDate) && (!STATE.endDate || b.date <= STATE.endDate)
      );

      if (filtered.length < 5) {
        return { trades: [], indicatorBars, filtered };
      }

      const trades = [];
      let position = 0; // 0: None, 1: BUY, -1: SELL
      let activeTrade = null;
      const effectiveBuyingPower = STATE.capital * STATE.leverage;

      for (let i = 1; i < filtered.length; i++) {
        const signalBar = filtered[i - 1];
        const currentBar = filtered[i];
        const isSessionClose = signalBar.time >= STATE.exitTime;
        const isNewSession = currentBar.date !== signalBar.date;

        if (position !== 0 && activeTrade) {
          let shouldExit = false;
          let exitPrice = currentBar.open;
          let exitReason = '';
          let exitTime = currentBar.time;

          if (position === 1) {
            const currentSpread = currentBar.ema9 - currentBar.vwap;
            if (currentBar.high >= activeTrade.targetPrice) {
              shouldExit = true;
              exitPrice = activeTrade.targetPrice;
              exitReason = 'TARGET HIT';
            } else if (currentSpread <= STATE.slSpreadDiff) {
              shouldExit = true;
              exitPrice = currentBar.open;
              exitReason = 'SPREAD SL HIT';
            } else if (currentBar.time >= STATE.exitTime || isNewSession) {
              shouldExit = true;
              exitPrice = currentBar.close;
              exitReason = STATE.exitTime + ' INTRADAY CLOSE';
            }
          } else if (position === -1) {
            const shortSpread = currentBar.vwap - currentBar.ema9;
            if (currentBar.low <= activeTrade.targetPrice) {
              shouldExit = true;
              exitPrice = activeTrade.targetPrice;
              exitReason = 'TARGET HIT';
            } else if (shortSpread <= STATE.slSpreadDiff) {
              shouldExit = true;
              exitPrice = currentBar.open;
              exitReason = 'SPREAD SL HIT';
            } else if (currentBar.time >= STATE.exitTime || isNewSession) {
              shouldExit = true;
              exitPrice = currentBar.close;
              exitReason = STATE.exitTime + ' INTRADAY CLOSE';
            }
          }

          if (shouldExit) {
            const turnoverBuy = position === 1 ? activeTrade.entryPrice * activeTrade.qty : exitPrice * activeTrade.qty;
            const turnoverSell = position === 1 ? exitPrice * activeTrade.qty : activeTrade.entryPrice * activeTrade.qty;
            const charges = calculateIndianCharges(turnoverBuy, turnoverSell);
            const points = position === 1 ? exitPrice - activeTrade.entryPrice : activeTrade.entryPrice - exitPrice;
            const grossPnl = points * activeTrade.qty;
            const netPnl = grossPnl - charges.totalCharges;

            trades.push({
              ...activeTrade,
              exitIndex: i,
              exitDate: signalBar.date,
              exitTime,
              exitPrice: parseFloat(exitPrice.toFixed(2)),
              exitReason,
              points: parseFloat(points.toFixed(2)),
              grossPnl: parseFloat(grossPnl.toFixed(2)),
              taxesAndFees: parseFloat(charges.totalCharges.toFixed(2)),
              netPnl: parseFloat(netPnl.toFixed(2))
            });

            position = 0;
            activeTrade = null;
          }
        }

        if (position === 0 && !isSessionClose && !isNewSession && signalBar.time >= STATE.signalStart && signalBar.time <= STATE.signalEnd) {
          const emaSpread = signalBar.ema9 - signalBar.vwap;
          const emaSpreadPct = (emaSpread / signalBar.vwap) * 100;

          // Candle body boundaries (using actual candle or HA candle)
          const bodyTop = Math.max(signalBar.open, signalBar.close);
          const bodyBottom = Math.min(signalBar.open, signalBar.close);
          const bodyHeight = Math.max(0.01, bodyTop - bodyBottom);

          // Calculate percentage of candle body above 9 EMA
          const aboveSpan = Math.max(0, bodyTop - Math.max(bodyBottom, signalBar.ema9));
          const pctBodyAboveEma = (aboveSpan / bodyHeight) * 100;

          // Calculate percentage of candle body below 9 EMA
          const belowSpan = Math.max(0, Math.min(bodyTop, signalBar.ema9) - bodyBottom);
          const pctBodyBelowEma = (belowSpan / bodyHeight) * 100;

          // Buy Condition c: Close above 9 EMA AND 60% of body above 9 EMA
          const candleAboveEmaOk = (signalBar.close > signalBar.ema9 || (STATE.closeConfirmation === "either" && signalBar.haClose > signalBar.ema9)) && pctBodyAboveEma >= STATE.bodyPct;

          // Sell Condition c: Close below 9 EMA AND 60% of body below 9 EMA
          const candleBelowEmaOk = (signalBar.close < signalBar.ema9 || (STATE.closeConfirmation === "either" && signalBar.haClose < signalBar.ema9)) && pctBodyBelowEma >= STATE.bodyPct;

          const buyOk = (
            signalBar.ema9 > signalBar.vwap &&
            emaSpreadPct >= STATE.minEmaVwapDiffPct &&
            candleAboveEmaOk
          );

          const sellOk = (
            signalBar.vwap > signalBar.ema9 &&
            (-emaSpreadPct) >= STATE.minEmaVwapDiffPct &&
            candleBelowEmaOk
          );

          if (buyOk && STATE.direction !== "short") {
            position = 1;
            const entryPrice = currentBar.open;
            const targetPrice = parseFloat((entryPrice * (1 + STATE.targetPct / 100)).toFixed(2));
            const maxShares = Math.floor(effectiveBuyingPower / entryPrice);

            // Sizing Mode Calculation (Option B: Toggleable full leverage vs risk-managed)
            let qty;
            if (STATE.sizingMode === 'full_leverage') {
              qty = Math.max(1, maxShares);
            } else {
              const riskAmt = (STATE.capital * (STATE.riskPerTradePct / 100));
              const nominalRiskPerShare = Math.max(1, entryPrice * 0.005);
              qty = Math.min(maxShares, Math.max(1, Math.floor(riskAmt / nominalRiskPerShare)));
            }

            activeTrade = {
              id: trades.length + 1,
              symbol,
              date: currentBar.date,
              side: 'BUY',
              entryIndex: i,
              entryTime: currentBar.time,
              entryPrice,
              targetPrice,
              qty,
              entryEma9: signalBar.ema9,
              entryVwap: signalBar.vwap,
              entrySpreadPct: parseFloat(emaSpreadPct.toFixed(2)),
              slCondition: `(9EMA - VWAP) <= ${STATE.slSpreadDiff}`
            };
          } else if (sellOk && STATE.direction !== "long") {
            position = -1;
            const entryPrice = currentBar.open;
            const targetPrice = parseFloat((entryPrice * (1 - STATE.targetPct / 100)).toFixed(2));
            const maxShares = Math.floor(effectiveBuyingPower / entryPrice);

            // Sizing Mode Calculation (Option B: Toggleable full leverage vs risk-managed)
            let qty;
            if (STATE.sizingMode === 'full_leverage') {
              qty = Math.max(1, maxShares);
            } else {
              const riskAmt = (STATE.capital * (STATE.riskPerTradePct / 100));
              const nominalRiskPerShare = Math.max(1, entryPrice * 0.005);
              qty = Math.min(maxShares, Math.max(1, Math.floor(riskAmt / nominalRiskPerShare)));
            }

            activeTrade = {
              id: trades.length + 1,
              symbol,
              date: currentBar.date,
              side: 'SELL',
              entryIndex: i,
              entryTime: currentBar.time,
              entryPrice,
              targetPrice,
              qty,
              entryEma9: signalBar.ema9,
              entryVwap: signalBar.vwap,
              entrySpreadPct: parseFloat((-emaSpreadPct).toFixed(2)),
              slCondition: `(VWAP - 9EMA) <= ${STATE.slSpreadDiff}`
            };
          }
        }
      }

      return { trades, indicatorBars, filtered };
    }


 const result=simulateSingleStock(symbol,bars);
 return result.trades.map(t=>{
  const signal=result.filtered[t.entryIndex-1],exit=result.filtered[t.exitIndex];
  return {...t,signalTime:signal.time,signalDate:signal.date,signalOpen:signal.open,
   signalHigh:signal.high,signalLow:signal.low,signalClose:signal.close,
   signalHaClose:signal.haClose,signalVolume:signal.volume,
   exitEma9:exit.ema9,exitVwap:exit.vwap,exitHigh:exit.high,exitLow:exit.low};
 });
}
module.exports={DEFAULTS,simulateStock,indicatorBarsFor};
